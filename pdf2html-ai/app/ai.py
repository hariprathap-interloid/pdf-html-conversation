"""Step 3: ask the local vision model to write HTML + CSS for one part of a page.

The model sees the part's image and the exact text lines. It writes all of the
style itself; it gets no measured values except the size of its box.
"""
from __future__ import annotations

import base64
import io
import json
import re
import time
from pathlib import Path

import httpx


class Cancelled(Exception):
    pass


def looping(text: str) -> bool:
    """True when the end of the answer repeats itself (small models can get stuck)."""
    tail = text[-1200:]
    if len(tail) < 1200:
        return False
    for size in range(40, 401, 20):
        chunk = tail[-size:]
        if tail.count(chunk) >= 3:
            return True
    return False


SYSTEM = """You are a front-end developer. You copy one strip of a printed document into HTML and CSS that looks exactly the same as the image.

Rules:
1. Answer with one <style> block, then the HTML. No explanation, no markdown fences, no <html>/<head>/<body>.
2. Your HTML goes inside a box that is {w}pt wide and {h}pt tall. Make your outer element fill it: width:100%; height:100%; box-sizing:border-box.
3. Use pt for every size. Copy from the image: colours, background colours, borders, rounded corners, font sizes, bold, alignment, spacing and empty space.
4. Use ONLY the text items given, each exactly once, unchanged. Never add, translate or fix words.
5. Pictures: use <img src="NAME"> only for the names given, each once, with the size given.
6. Build everything with <div> and <span> only (plus <img> for pictures). Never use <table>, <ul>, <p>, <h1>-<h6> or other tags.
   Lay out with CSS: display:flex or display:grid for rows and columns (a table is a grid of divs), a <div> with border/background for boxes and bars.
7. No scripts, no links to other files, no position:fixed."""


def build_messages(part: dict, note: str | None, previous_error: str | None) -> tuple[str, str]:
    system = SYSTEM.format(w=round(part["width"]), h=round(part["height"]))
    lines = "\n".join(f"{i}. {t}" for i, t in enumerate(part["lines"], 1)) or "(no text)"
    pics = "\n".join(f"- {p['name']}: {p['w']:.0f}pt x {p['h']:.0f}pt" for p in part["pictures"]) or "(none)"
    user = (
        f"The image shows a strip of a document page, {round(part['width'])}pt wide and {round(part['height'])}pt tall.\n\n"
        f"TEXT items, top to bottom:\n{lines}\n\nPICTURES:\n{pics}\n"
    )
    if previous_error:
        user += f"\nYour previous answer was rejected: {previous_error}\nFix that.\n"
    if note:
        user += f"\nInstruction from the user (follow it): {note}\n"
    user += "\nAnswer now: <style>...</style> followed by the HTML."
    return system, user


_caps: dict[str, list] = {}


def model_capabilities(host: str, model: str) -> list:
    if model not in _caps:
        try:
            _caps[model] = httpx.post(f"{host}/api/show", json={"model": model}, timeout=10).json().get("capabilities", [])
        except Exception:
            _caps[model] = []
    return _caps[model]


def image_for_model(image_path: Path, max_width: int) -> bytes:
    """Shrink the part image: on a CPU, reading the image is most of the wait."""
    from PIL import Image
    im = Image.open(image_path)
    if max_width and im.width > max_width:
        im = im.resize((max_width, max(1, round(im.height * max_width / im.width))), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def generate(host: str, model: str, image_path: Path, system: str, user: str,
             on_token, cancelled, num_predict: int = 3000, max_width: int = 0) -> dict:
    img = base64.b64encode(image_for_model(image_path, max_width)).decode()
    body = {
        "model": model,
        "stream": True,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user, "images": [img]},
        ],
        "options": {"temperature": 0.2, "num_ctx": 8192, "num_predict": num_predict, "repeat_penalty": 1.05},
        "keep_alive": "30m",
    }
    if "thinking" in model_capabilities(host, model):
        body["think"] = False   # thinking would spend minutes of CPU on hidden text
    out, stats, t0 = [], {}, time.time()
    with httpx.Client(timeout=httpx.Timeout(10.0, read=600.0)) as c:
        with c.stream("POST", f"{host}/api/chat", json=body) as r:
            if r.status_code != 200:
                r.read()
                raise RuntimeError(f"Ollama answered {r.status_code}: {r.text[:300]}")
            for line in r.iter_lines():
                if cancelled():
                    raise Cancelled()
                if not line:
                    continue
                msg = json.loads(line)
                if msg.get("error"):
                    raise RuntimeError(f"Ollama error: {msg['error']}")
                piece = msg.get("message", {}).get("content", "")
                if piece:
                    out.append(piece)
                    on_token(piece)
                    if len(out) % 20 == 0 and looping("".join(out)):
                        stats = {"done_reason": "loop"}
                        break
                if msg.get("done"):
                    stats = msg
    ev = stats.get("eval_count", 0)
    return {
        "raw": "".join(out),
        "tokens": ev,
        "seconds": round(time.time() - t0, 1),
        "read_seconds": round(stats.get("prompt_eval_duration", 0) / 1e9, 1),
        "tok_per_s": round(ev / (stats.get("eval_duration", 1) / 1e9), 2) if ev else 0,
        "truncated": stats.get("done_reason") in ("length", "loop"),
        "stopped": stats.get("done_reason", ""),
    }


def parse_answer(raw: str) -> tuple[str, str]:
    """Raw model text -> (css, html)."""
    text = re.sub(r"```[a-zA-Z]*", "", raw).replace("```", "")
    css = "\n".join(re.findall(r"<style[^>]*>(.*?)</style>", text, flags=re.S | re.I))
    html = re.sub(r"<style[^>]*>.*?</style>", "", text, flags=re.S | re.I)
    body = re.search(r"<body[^>]*>(.*?)(</body>|$)", html, flags=re.S | re.I)
    if body:
        html = body.group(1)
    html = re.sub(r"</?(html|head|body|!doctype)[^>]*>", "", html, flags=re.I)
    html = re.sub(r"<(meta|title|link)[^>]*>(.*?</title>)?", "", html, flags=re.I | re.S)
    return css.strip(), html.strip()


def scope_css(css: str, scope: str) -> str:
    """Prefix every selector with the part's scope so parts cannot style each other."""
    out, i, n = [], 0, len(css)
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    n = len(css)
    while i < n:
        j = css.find("{", i)
        if j < 0:
            break
        head = css[i:j].strip()
        depth, k = 1, j + 1
        while k < n and depth:
            depth += {"{": 1, "}": -1}.get(css[k], 0)
            k += 1
        block = css[j + 1:k - 1]
        low = head.lower()
        if low.startswith(("@media", "@supports")):
            out.append(f"{head}{{{scope_css(block, scope)}}}")
        elif low.startswith(("@font-face", "@keyframes")):
            out.append(f"{head}{{{block}}}")
        elif low.startswith("@"):
            pass  # @import, @page ... are dropped
        else:
            sels = []
            for s in head.split(","):
                s = s.strip()
                if not s:
                    continue
                s2 = re.sub(r"^(html|body|:root)\b\s*", "", s)
                sels.append(f"{scope} {s2}".strip() if s2 else scope)
            out.append(f"{', '.join(sels)}{{{block.strip()}}}")
        i = k
    return "\n".join(out)
