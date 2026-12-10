"""Phase 0 spike: ask the local model (LAN PC) to describe one client report page as JSON.

The page is condensed to text lines with boxes plus a drawing summary, kept under ~6,000 tokens
(the PC's context is 8,192), with the instructions repeated at the end. Thinking is off.
Every reply is parsed as JSON; on failure it retries once, then reports the failure.

Two transports are compared (the PC session is still confirming which works best):
  chat  native  POST /api/chat  format=json, think=false, options.num_ctx/num_predict
  v1    OpenAI  POST /v1/chat/completions  response_format=json_object, reasoning_effort="none"
        ("/no_think" in the prompt does NOT switch thinking off on Ollama 0.40.21, per the PC report)
--vision sends the page image to MODEL_VISION_NAME instead (behind a flag until the PC's vision test
reports). Nothing is sent unless --run is given: by default it prints the prompt size only.

Run:  .venv\\Scripts\\python spikes\\phase0\\model_probe.py --page 7 [--api chat|v1|both] [--vision] --run
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import logging
import os
import time
from collections import Counter, defaultdict
from pathlib import Path

import httpx
import pdfplumber
import pypdfium2 as pdfium

logging.disable(logging.WARNING)
HERE = Path(__file__).resolve().parent
OUT = HERE / "out"
CLIENT_PDF = HERE.parents[2] / "jobs" / "143802b24c9d415c8cb86825a2c6c3cf" / "original.pdf"

BASE_URL = os.environ.get("MODEL_BASE_URL", "http://192.168.1.28:11434/v1").rstrip("/")
NATIVE_URL = BASE_URL.removesuffix("/v1")
MODEL = os.environ.get("MODEL_NAME", "qwen3:8b")
VISION_MODEL = os.environ.get("MODEL_VISION_NAME", "qwen2.5vl:7b")
TIMEOUT_S = 180.0
MAX_PROMPT_TOKENS = 6000   # report: context is 8,192 (OLLAMA_CONTEXT_LENGTH); leave room for output
MAX_OUTPUT_TOKENS = 1024  # report suggests capping output; a page layout needs more than 512

COMPONENTS = "field, image, repeat-table, repeat-cards, chart, page-number, static"
INSTRUCTIONS = f"""Return ONLY a JSON object, no prose, with this shape:
{{"regions": [{{"role": "header|body|footer", "bbox": [x0, top, x1, bottom],
  "components": [{{"type": "<one of: {COMPONENTS}>", "bbox": [x0, top, x1, bottom],
    "label": "<short name>", "chart_type": "bar|line|bar+line|null", "series": ["<legend names>"]}}]}}]}}
Coordinates are PDF points, origin top-left, page {{w}}x{{h}}. Use "chart" for plots, "repeat-table" for
tables with repeating rows, "page-number" for "PAGE X / Y", "static" for logos and fixed decoration."""


def est_tokens(s: str) -> int:
    # Measured on qwen3: 5,066 chars of coordinate-heavy text = 3,242 tokens (1.56 chars/token);
    # region text 2,102 chars = 887 tokens. Use 1.5 chars/token so the estimate never runs low.
    return int(len(s) / 1.5) + 1


def condense(page_no: int) -> tuple[str, float, float]:
    """Text lines with boxes, plus a summary of filled shapes and strokes by colour and area."""
    with pdfplumber.open(CLIENT_PDF) as pdf:
        p = pdf.pages[page_no - 1]
        w, h = p.width, p.height
        words = p.extract_words()
        lines = defaultdict(list)
        for wd in words:
            lines[(round(wd["top"] / 3), round(wd["x0"] / 150))].append(wd)
        text = []
        for (_, _), ws in sorted(lines.items(), key=lambda kv: (kv[0][0], kv[0][1])):
            ws.sort(key=lambda x: x["x0"])
            s = " ".join(x["text"] for x in ws)[:90]
            text.append(f"[{ws[0]['x0']:.0f},{ws[0]['top']:.0f},{ws[-1]['x1']:.0f},{ws[-1]['bottom']:.0f}] {s}")
        shapes = Counter()
        for obj in p.rects + p.curves:
            col = obj.get("non_stroking_color") if obj.get("fill") else obj.get("stroking_color")
            band = f"y{int(obj['top'] // 100) * 100}-{int(obj['top'] // 100) * 100 + 100}"
            kind = "fill" if obj.get("fill") else "stroke"
            shapes[(kind, str(tuple(round(c, 2) for c in col)) if isinstance(col, (list, tuple)) else str(col), band)] += 1
        shape_lines = [f"{k} {c} {b}: {n}" for (k, c, b), n in shapes.most_common(25)]
    body = ("TEXT LINES [x0,top,x1,bottom] text:\n" + "\n".join(text)
            + "\n\nDRAWN SHAPES (kind colour vertical-band: count):\n" + "\n".join(shape_lines))
    return body, w, h


def build_prompt(page_no: int) -> tuple[str, float, float]:
    body, w, h = condense(page_no)
    instr = INSTRUCTIONS.replace("{w}", f"{w:.0f}").replace("{h}", f"{h:.0f}")
    head = f"You describe the layout of one page of a PDF report so it can be rebuilt as an HTML template.\n{instr}\n\nPAGE DATA:\n"
    tail = f"\n\nREMINDER: {instr}"
    budget = MAX_PROMPT_TOKENS - est_tokens(head + tail)
    if est_tokens(body) > budget:  # trim the page data, never the instructions
        body = body[: budget * 4]
    return head + body + tail, w, h


CLASSIFY_INSTRUCTIONS = f"""Each region below was found by code (its box is exact). Classify every region.
Return ONLY a JSON object keyed by region id:
{{"R1": {{"type": "<one of: {COMPONENTS}>", "chart_type": "bar|line|bar+line|null",
  "series": ["<legend names, if a chart>"], "label": "<short name>"}}, ...}}
Hints: many small strokes or curves plus axis labels like $22M / 2021 mean a chart; filled bars plus a
dashed line mean bar+line; a box with a heading and one value is a field."""


def find_regions(p) -> list[tuple[float, float, float, float]]:
    """Innermost boxed areas (cards) drawn on the page; outer shadow/container boxes are dropped."""
    boxes = []
    for o in p.rects:  # filled rects only: chart lines are unfilled curves and must not count as boxes
        if o.get("fill") and o["width"] > 80 and o["height"] > 30 and o["width"] < p.width * 0.95:
            b = (o["x0"], o["top"], o["x1"], o["bottom"])
            if not any(all(abs(a - c) < 4 for a, c in zip(b, s)) for s in boxes):
                boxes.append(b)

    def inside(a, b):  # a inside b
        return a[0] >= b[0] - 1 and a[1] >= b[1] - 1 and a[2] <= b[2] + 1 and a[3] <= b[3] + 1 and a != b

    return sorted((b for b in boxes if not any(inside(o, b) for o in boxes)), key=lambda b: (round(b[1]), b[0]))


def build_classify_prompt(page_no: int) -> tuple[str, list]:
    with pdfplumber.open(CLIENT_PDF) as pdf:
        p = pdf.pages[page_no - 1]
        regions = find_regions(p)
        words = p.extract_words()
        drawn = p.rects + p.curves + p.lines
        parts = []
        for i, (x0, t, x1, b) in enumerate(regions, 1):
            ws = [w["text"] for w in words if x0 <= w["x0"] and w["x1"] <= x1 and t <= w["top"] and w["bottom"] <= b]
            n_draw = sum(1 for o in drawn if x0 <= o["x0"] and o["x1"] <= x1 and t <= o["top"] and o["bottom"] <= b)
            parts.append(f"R{i} box=[{x0:.0f},{t:.0f},{x1:.0f},{b:.0f}] drawn_shapes={n_draw} "
                         f"text: {' '.join(ws)[:400]}")
    prompt = (f"You classify regions of one PDF report page for an HTML template.\n{CLASSIFY_INSTRUCTIONS}\n\n"
              "REGIONS:\n" + "\n".join(parts) + f"\n\nREMINDER: {CLASSIFY_INSTRUCTIONS}")
    return prompt, regions


def page_png_b64(page_no: int) -> str:
    pdf = pdfium.PdfDocument(str(CLIENT_PDF))
    img = pdf[page_no - 1].render(scale=1.0).to_pil()  # ~612x792 px keeps the image-token count small
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode()


def call(api: str, prompt: str, model: str, image_b64: str | None) -> tuple[str, dict]:
    t0 = time.perf_counter()
    if api == "chat":
        msg = {"role": "user", "content": prompt}
        if image_b64:
            msg["images"] = [image_b64]
        payload = {"model": model, "messages": [msg], "stream": False, "format": "json", "think": False,
                   "options": {"temperature": 0, "num_ctx": 8192, "num_predict": MAX_OUTPUT_TOKENS}}
        r = httpx.post(f"{NATIVE_URL}/api/chat", json=payload, timeout=TIMEOUT_S)
        r.raise_for_status()
        j = r.json()
        text = j["message"]["content"]
        stats = {"prompt_tokens": j.get("prompt_eval_count"), "output_tokens": j.get("eval_count"),
                 "load_s": round(j.get("load_duration", 0) / 1e9, 1),
                 "prompt_s": round(j.get("prompt_eval_duration", 0) / 1e9, 1),
                 "output_s": round(j.get("eval_duration", 0) / 1e9, 1)}
    else:
        content = prompt if not image_b64 else [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{image_b64}"}}]
        payload = {"model": model, "messages": [{"role": "user", "content": content}],
                   "temperature": 0, "response_format": {"type": "json_object"},
                   "reasoning_effort": "none", "max_tokens": MAX_OUTPUT_TOKENS}
        r = httpx.post(f"{BASE_URL}/chat/completions", json=payload, timeout=TIMEOUT_S)
        r.raise_for_status()
        j = r.json()
        text = j["choices"][0]["message"]["content"]
        u = j.get("usage", {})
        stats = {"prompt_tokens": u.get("prompt_tokens"), "output_tokens": u.get("completion_tokens")}
    stats["wall_s"] = round(time.perf_counter() - t0, 1)
    return text, stats


def parse(text: str):
    t = text.strip()
    if "</think>" in t:  # thinking leaked despite think=false / /no_think
        t = t.split("</think>", 1)[1].strip()
    if t.startswith("```"):
        t = t.strip("`").removeprefix("json").strip()
    return json.loads(t)


def probe(api: str, prompt: str, model: str, image_b64: str | None) -> dict:
    result = {"api": api, "model": model, "attempts": []}
    for attempt in (1, 2):  # parse every reply; retry once on failure
        try:
            text, stats = call(api, prompt, model, image_b64)
        except httpx.HTTPError as e:
            result["attempts"].append({"error": f"{type(e).__name__}: {e}"[:200]})
            continue
        entry = {"stats": stats, "raw": text[:4000]}
        try:
            data = parse(text)
            if not isinstance(data, dict):
                raise AttributeError("reply is not a JSON object")
            entry["ok"] = True
            if "regions" in data:  # layout mode
                entry["summary"] = [f"{r.get('role')}: " + ", ".join(
                    f"{c.get('type')}({c.get('label')}{'/' + str(c.get('chart_type')) if c.get('type') == 'chart' else ''})"
                    for c in r.get("components", [])) for r in data["regions"]]
            else:  # classify mode: {"R1": {...}}
                entry["summary"] = [f"{k}: {v.get('type')} {v.get('chart_type') or ''} {v.get('label')} {v.get('series') or ''}"
                                    if isinstance(v, dict) else f"{k}: {v}" for k, v in data.items()]
            result["attempts"].append(entry)
            result["ok"], result["json"] = True, data
            return result
        except (json.JSONDecodeError, AttributeError) as e:
            entry["ok"], entry["error"] = False, f"invalid JSON: {e}"
            result["attempts"].append(entry)
    result["ok"] = False
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--page", type=int, default=7)
    ap.add_argument("--api", choices=["chat", "v1", "both"], default="both")
    ap.add_argument("--vision", action="store_true", help="send the page image to the vision model")
    ap.add_argument("--run", action="store_true", help="actually call the model (default: dry run)")
    ap.add_argument("--mode", choices=["classify", "layout"], default="classify",
                    help="classify: code finds region boxes, model labels them (short output). "
                         "layout: model returns the whole layout with boxes (long output, slow)")
    args = ap.parse_args()

    if args.mode == "classify":
        prompt, regions = build_classify_prompt(args.page)
        print(f"{len(regions)} regions found by code: " + " ".join(f"R{i}={tuple(round(v) for v in r)}"
                                                              for i, r in enumerate(regions, 1)))
    else:
        prompt, _, _ = build_prompt(args.page)
    print(f"page {args.page}: prompt ≈ {est_tokens(prompt)} tokens ({len(prompt):,} chars), limit {MAX_PROMPT_TOKENS}")
    OUT.mkdir(exist_ok=True)
    (OUT / f"probe_prompt_p{args.page}.txt").write_text(prompt, encoding="utf-8")
    if not args.run:
        print("dry run: prompt saved to out/; add --run to call", NATIVE_URL)
        return

    model = VISION_MODEL if args.vision else MODEL
    image = page_png_b64(args.page) if args.vision else None
    results = []
    for api in (["chat", "v1"] if args.api == "both" else [args.api]):
        print(f"→ {api} {model} …", flush=True)
        res = probe(api, prompt, model, image)
        results.append(res)
        for a in res["attempts"]:
            print(f"   {'OK ' if a.get('ok') else 'BAD'} {a.get('stats', '')} {a.get('error', '')}")
            for line in a.get("summary", []):
                print("     ", line[:160])
    tag = f"p{args.page}_{args.mode}_{'vision' if args.vision else 'text'}"
    (OUT / f"probe_{tag}.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"saved out/probe_{tag}.json")


if __name__ == "__main__":
    main()
