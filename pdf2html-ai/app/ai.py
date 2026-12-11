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
    """True when the answer ends with the same block written 3 times in a row.

    Only exact repetition counts: table rows built from divs share their tags
    but differ in text, so they are not a loop.
    """
    n = len(text)
    for size in range(30, 801):
        if 3 * size > n:
            break
        a = text[n - size:]
        if a == text[n - 2 * size:n - size] and a == text[n - 3 * size:n - 2 * size]:
            return True
    return False


SYSTEM = """You are a front-end developer. You copy one strip of a printed document into HTML and CSS that looks exactly the same as the image.

Rules:
1. Answer with one <style> block, then the HTML. No explanation, no markdown fences, no <html>/<head>/<body>.
2. Your HTML goes inside a box that is {w}pt wide and {h}pt tall. That box ALREADY has the white page margins as padding: do not add page margins or style body/html. Your outer element fills the space inside: width:100%; height:100%.
3. Use pt for every size. Copy from the image: colours, background colours, borders, rounded corners, font sizes, bold, alignment, spacing and empty space.
4. Use ONLY the text items given, each exactly once, unchanged. Never add, translate or fix words.
5. Pictures: use <img src="NAME"> only for the names given, each once, with the size given.
6. Build everything with <div> and <span> only (plus <img> for pictures). Never use <table>, <ul>, <p>, <h1>-<h6> or other tags.
   Lay out with CSS: display:flex for rows, a <div> with border/background for boxes and bars.
   A table is built exactly like this: a heading goes OUTSIDE the table; inside the table, one <div class="tr"> per row
   (header row too), every .tr has the same display:grid;grid-template-columns (e.g. 40% 25% 20% 15%), one <div> per cell:
   <div class="title">HEADING</div><div class="tbl"><div class="tr head"><div>A</div><div>B</div></div><div class="tr"><div>1</div><div>2</div></div></div>
7. No scripts, no links to other files, no position:fixed."""


def _rows(part: dict) -> list[list[tuple[str, dict]]]:
    """Text items grouped into visual rows (same baseline), left to right."""
    items = sorted(zip(part["lines"], part["line_styles"]), key=lambda ts: (ts[1]["top"], ts[1]["x0"]))
    rows: list[list] = []
    for t, st in items:
        h = max(1.0, st["bottom"] - st["top"])
        if rows and abs(rows[-1][0][1]["top"] - st["top"]) < 0.5 * h:
            rows[-1].append((t, st))
        else:
            rows.append([(t, st)])
    for r in rows:
        r.sort(key=lambda ts: ts[1]["x0"])
    return rows


def _font(st: dict) -> str:
    return f"{st['size']:g}pt{' bold' if st['bold'] else ''}"


def _n(v: float) -> str:
    return f"{round(v * 2) / 2:g}pt"


def layout_text(part: dict) -> str:
    """The text, arranged the way CSS needs it, with ready-to-use numbers.

    The model copies numbers well but does not calculate, so code turns the
    PDF positions into widths and insets. Rows with the same number of items
    become one grid (label/value rows, tables); wrapped lines become one paragraph.
    """
    texts = part["lines"]
    styles = part.get("line_styles") or []
    if not texts:
        return "(no text)"
    if len(styles) != len(texts) or "top" not in styles[0]:
        return "\n".join(f"{i}. {t}" for i, t in enumerate(texts, 1))   # older projects
    L = part.get("margin_left", 0)
    R = part["width"] - part.get("margin_right", 0)
    rows = _rows(part)
    top = lambda r: min(st["top"] for _, st in r)
    bot = lambda r: max(st["bottom"] for _, st in r)
    # vertical: gaps between the text of consecutive blocks, measured from the top of the content area
    prev_bottom = part.get("top", 0) + part.get("margin_top", 0)

    def above(r) -> str:
        return f"space above {_n(max(0.0, top(r) - prev_bottom))}"

    out, i = [], 0
    while i < len(rows):
        row = rows[i]
        j = i
        while len(row) >= 2 and j + 1 < len(rows) and len(rows[j + 1]) == len(row):
            j += 1
        if j > i:
            # a grid block: 2+ consecutive rows with the same number of items (label/value rows, tables)
            block = rows[i:j + 1]
            ncol = len(row)
            starts = [min(r[c][1]["x0"] for r in block) for c in range(ncol)]
            inset = starts[0] - L
            widths = [starts[c + 1] - starts[c] for c in range(ncol - 1)] + [R - (starts[-1] - inset)]
            right = []
            body = block[1:] if len(block) > 2 else block   # a header row may be aligned differently
            for c in range(ncol):
                x0s = [r[c][1]["x0"] for r in body]
                x1s = [r[c][1]["x1"] for r in body]
                if len(body) > 1 and max(x1s) - min(x1s) < 1.5 and max(x0s) - min(x0s) > 3:
                    edge = (starts[c + 1] - inset) if c + 1 < ncol else R
                    right.append(f"column {c + 1} is right-aligned, text ends {_n(edge - max(x1s))} before the column's right edge")
            pitches = [top(block[k + 1]) - top(block[k]) for k in range(len(block) - 1)]
            pitch = sum(pitches) / len(pitches)
            # the text is centred in its row: the grid starts and ends half a row-gap outside the text
            off = max(0.0, (pitch - (bot(block[0]) - top(block[0]))) / 2)
            space = max(0.0, top(block[0]) - off - prev_bottom)
            if max(pitches) - min(pitches) < 1.5:
                heights = f"grid-auto-rows:{_n(sum(pitches) / len(pitches))}"
            else:
                heights = "grid-template-rows:" + " ".join(_n(p) for p in pitches) + f" {_n(pitches[-1])}"
            out.append(f"GRID of {len(block)} rows x {ncol} columns (space above {_n(space)}). Use exactly this CSS on ONE grid <div> "
                       f"that holds all {len(block) * ncol} cells: display:grid; "
                       f"grid-template-columns:{' '.join(_n(w) for w in widths)}; {heights}; align-items:center; "
                       f"and on every cell: padding-left:{_n(inset)}. Lines/backgrounds between rows go on the cells."
                       + (" " + "; ".join(right) + "." if right else ""))
            for r in block:
                out.append("  row: " + " | ".join(f'"{t}" ({_font(st)})' for t, st in r))
            prev_bottom = top(block[0]) - off + len(block) * pitch
            i = j + 1
        elif len(row) >= 2:
            # one row of items side by side
            out.append(f"ROW, items side by side (use display:flex; {above(row)}): " + " | ".join(
                f'"{t}" starts {_n(st["x0"] - L)} in from the margin ({_font(st)})' for t, st in row))
            prev_bottom = bot(row)
            i += 1
        else:
            # single item; following lines at the same x with the same font continue it (a wrapped paragraph)
            t, st = row[0]
            parts = [t]
            k = i
            while (k + 1 < len(rows) and len(rows[k + 1]) == 1
                   and abs(rows[k + 1][0][1]["x0"] - st["x0"]) < 1.5 and rows[k + 1][0][1]["size"] == st["size"]
                   and rows[k + 1][0][1]["top"] - rows[k][0][1]["bottom"] < 0.8 * st["size"]):
                k += 1
                parts.append(rows[k][0][0])
            if len(parts) > 1:
                pitch = (top(rows[k]) - top(rows[i])) / (k - i)
                kind = (f"PARAGRAPH wrapping over {len(parts)} lines (one <div>, let it wrap; "
                        f"line-height {_n(pitch)})")
            else:
                kind = "TEXT"
            out.append(f"{kind}, {above(row)}, starts {_n(st['x0'] - L)} in from the margin ({_font(st)}): " +
                       " ".join(f'"{p}"' for p in parts))
            prev_bottom = bot(rows[k])
            i = k + 1
    return "\n".join(out)


def build_messages(part: dict, note: str | None, previous_error: str | None) -> tuple[str, str]:
    system = SYSTEM.format(w=round(part["width"]), h=round(part["height"]))
    pics = "\n".join(f"- {p['name']}: {p['w']:.0f}pt x {p['h']:.0f}pt" for p in part["pictures"]) or "(none)"
    user = f"The image shows a strip of a document page, {round(part['width'])}pt wide and {round(part['height'])}pt tall.\n"
    if "margin_left" in part:
        ml, mr = part["margin_left"], part["margin_right"]
        user += (f"\nThe white page margins ({_n(part.get('margin_top', 0))} top, {_n(mr)} right, "
                 f"{_n(part.get('margin_bottom', 0))} bottom, {_n(ml)} left) are ALREADY applied to the box you write into. "
                 f"All positions below are measured from inside them.\n")
    user += (f"\nCONTENT from top to bottom, with measured sizes from the PDF (use these numbers exactly; "
             f"the image shows colours, borders, backgrounds and boxes):\n{layout_text(part)}\n\nPICTURES:\n{pics}\n")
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
    out, thinking, stats, t0 = [], [], {}, time.time()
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
                m = msg.get("message", {})
                if m.get("thinking"):
                    # some models still think with think=false: show it, keep it out of the answer
                    thinking.append(m["thinking"])
                    on_token(m["thinking"], True)
                    if len(thinking) % 20 == 0 and looping("".join(thinking)):
                        stats = {"done_reason": "loop"}
                        break
                piece = m.get("content", "")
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
        "thinking": "".join(thinking),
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
                # html/body/:root rules are dropped: our code sizes the part's box, and a model
                # that pads body AND its own outer div would shift everything twice
                if not s or re.fullmatch(r"(html|body|:root|\*)", s):
                    continue
                s2 = re.sub(r"^(html|body|:root)\b\s*", "", s)
                if s2:
                    sels.append(f"{scope} {s2}")
            if sels:
                out.append(f"{', '.join(sels)}{{{block.strip()}}}")
        i = k
    return "\n".join(out)
