"""How close is the HTML to the PDF? Objective numbers for the design step.

python tools/fidelity.py <pdf> [out-dir] [--pages 1,2]

1. code conversion (the same as the editor's "Code only")
2. the HTML printed back to PDF through the editor's export path (binder + Chrome)
3. both compared, per page:
   words        words found in both and how far they moved, by pen origin (x, baseline), in pt:
                median, 95th percentile, count over 0.5pt and over 2pt
   missing      words of the original that are not in the HTML version
   fill_diff    share of non-text pixels that differ (> 12 of 255) at 100 dpi: fills, boxes, pictures
   edges        box / rule edges matched within 6pt, and how far off they are (glyph alignment
                cannot hide a misplaced box here)
   align        how far the baseline step had to move text: big shifts point at layout bugs
   The screen view (Playwright screenshot of each sheet) gets a fill_diff too.
Writes <out>/p<n>-<pdf|screen>-overlay.png: original in the red channel, HTML in green+blue ->
cyan = only in the original, red = only in the HTML, grey = both.
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from collections import defaultdict
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1]))

import pdfplumber  # noqa: E402
import pypdfium2 as pdfium  # noqa: E402
from PIL import Image, ImageChops  # noqa: E402

DPI = 100
SCALE = DPI / 72


def convert_to_html(pdf: Path, work: Path) -> tuple[str, Path]:
    """The editor's code conversion, without the server."""
    from editor.jobs import Jobs
    from editor.ollama import ModelSettings
    from editor.store import Store

    st = Store(work)
    pid = st.create(pdf.read_bytes(), pdf.name)["id"]
    jobs = Jobs(st, lambda: ModelSettings())
    j = jobs.submit(pid, "convert", {"mode": "code"})
    import time
    while j.state in ("queued", "running"):
        time.sleep(0.05)
    if j.state != "done":
        raise SystemExit(f"conversion failed: {j.to_dict()['events'][-3:]}")
    return st.document(pid), st.dir(pid) / "files" / "assets"


def html_to_pdf(doc: str, assets: Path) -> bytes:
    from engine.binder import bind
    from engine.render import ChromeRenderer

    bound = bind(doc, {})
    with ChromeRenderer() as r:
        return r.render(bound.html, assets, bound.toc_targets).pdf


def raster(pdf: bytes | Path, n: int) -> Image.Image:
    doc = pdfium.PdfDocument(pdf)
    try:
        return doc[n].render(scale=SCALE).to_pil().convert("RGB")
    finally:
        doc.close()


def words(pdf: bytes | Path, n: int) -> list[tuple[str, float, float]]:
    import io
    src = io.BytesIO(pdf) if isinstance(pdf, bytes) else pdf
    with pdfplumber.open(src) as p:
        if n >= len(p.pages):
            return []
        page = p.pages[n]
        out = []
        for w in page.extract_words(use_text_flow=False, return_chars=True):
            # Position = pen origin of the first glyph (x, baseline). Box tops are not comparable
            # across PDFs: they come from each font's FontBBox/descent, which embedded subsets often
            # lack (then pdfplumber puts the box bottom on the baseline).
            # c["top"] is cropbox-relative, c["y1"] and the matrix are user space: their difference
            # (y1 - baseline) carries over without knowing the cropbox.
            c = w["chars"][0]
            m = c.get("matrix")
            upright = m and abs(m[1]) < 1e-6 and abs(m[2]) < 1e-6 and m[0] > 0 and m[3] > 0
            y = float(c["top"] + (c["y1"] - m[5])) if upright else float(w["top"])
            out.append((w["text"], float(w["x0"]), float(w["top"]), float(w["x1"]), float(w["bottom"]),
                        float(w["x0"]), y))
        return out


def edges(pdf: bytes | Path, n: int) -> list[tuple[str, float, float, float]]:
    """Horizontal and vertical edges of every rect, line and box-like curve: ('h', y, x0, x1) or
    ('v', x, y0, y1). Edges, not shapes, are compared: one bordered box is a single stroked path in
    one PDF and four filled strips in the other."""
    import io
    src = io.BytesIO(pdf) if isinstance(pdf, bytes) else pdf
    out = []
    with pdfplumber.open(src) as p:
        if n >= len(p.pages):
            return []
        page = p.pages[n]
        for o in page.rects + page.lines + page.curves:
            x0, x1, t, b = float(o["x0"]), float(o["x1"]), float(o["top"]), float(o["bottom"])
            if x1 - x0 >= 15:
                out += [("h", t, x0, x1), ("h", b, x0, x1)] if b - t > 0.1 else [("h", t, x0, x1)]
            if b - t >= 15:
                out += [("v", x0, t, b), ("v", x1, t, b)] if x1 - x0 > 0.1 else [("v", x0, t, b)]
        width = float(page.width)
        height = float(page.height)
    return [e for e in out if not (e[0] == "h" and e[3] - e[2] >= width * 0.97)          # page backgrounds
            and not (e[0] == "v" and e[3] - e[2] >= height * 0.97)]


def edge_moves(ea, eb) -> dict:
    """For each original edge, the distance to the nearest HTML edge of the same direction that
    covers mostly the same span. Text glyphs are not involved: this shows whether boxes and rules
    sit where the PDF has them (the baseline step moves glyphs only)."""
    moves = []
    for d, pos, a0, a1 in ea:
        best = None
        for d2, pos2, b0, b1 in eb:
            if d2 != d:
                continue
            ov = min(a1, b1) - max(a0, b0)
            if ov < 0.8 * (a1 - a0):
                continue
            dist = abs(pos2 - pos)
            best = dist if best is None or dist < best else best
        # PDFs carry shapes with no visible counterpart (shadows, clip rects): beyond 6pt an edge
        # is counted as unmatched instead of being paired with an unrelated one
        if best is not None and best <= 6:
            moves.append(best)
    moves.sort()
    if not moves:
        return {"edges": len(ea), "edges_matched": 0}
    return {"edges": len(ea), "edges_matched": len(moves), "edge_median_pt": round(median(moves), 2),
            "edge_p95_pt": round(moves[max(0, int(len(moves) * 0.95) - 1)], 2),
            "edges_over_1pt": sum(1 for m in moves if m > 1)}


def align_shifts(doc: str) -> dict:
    """How far the baseline step had to move text (pt). Large shifts mean the flow put the block in the
    wrong place: those are layout bugs to fix where the HTML is generated."""
    import re
    vals = sorted(abs(float(m)) for m in re.findall(r'data-bl="[^"]*"[^>]*?(?<![\w-])top: (-?[\d.]+)pt', doc))
    if not vals:
        return {"aligned": 0}
    return {"aligned": len(vals), "shift_median_pt": round(median(vals), 2), "shift_max_pt": round(vals[-1], 2),
            "shifts_over_1pt": sum(1 for v in vals if v > 1)}


def compare_page(a: Image.Image, b: Image.Image, wa, wb, out: Path, n: int, tag: str = "pdf") -> dict:
    """wa/wb: words (text, x0, top, x1, bottom) in pt. Text areas are left out of the fill score:
    anti-aliasing differs between renderers there, and words are scored by position instead."""
    from PIL import ImageDraw

    size = {"original": a.size, "html": b.size}
    if b.size != a.size:
        b = b.resize(a.size)
    mask = Image.new("L", a.size, 255)
    d = ImageDraw.Draw(mask)
    for words_ in (wa, wb):
        for w in words_:
            d.rectangle([w[1] * SCALE - 3, w[2] * SCALE - 3, w[3] * SCALE + 3, w[4] * SCALE + 3], fill=0)
    diff = ImageChops.difference(a, b).convert("L")
    clear = mask.histogram()[255] or 1
    fill_diff = ImageChops.multiply(diff.point(lambda v: 255 if v > 12 else 0), mask).histogram()[255] / clear

    # word matching: same text, nearest occurrence
    pool = defaultdict(list)
    for t, *_, x, y in wb:
        pool[t].append((x, y))
    moves, missing = [], []
    for t, *_, x, y in wa:
        cands = pool.get(t)
        if not cands:
            missing.append(t)
            continue
        j = min(range(len(cands)), key=lambda i: (cands[i][0] - x) ** 2 + (cands[i][1] - y) ** 2)
        cx, cy = cands.pop(j)
        moves.append(((cx - x) ** 2 + (cy - y) ** 2) ** 0.5)
    moves.sort()

    # overlay: original -> red channel, html -> green+blue
    la, lb = a.convert("L"), b.convert("L")
    Image.merge("RGB", (la, lb, lb)).save(out / f"p{n + 1}-{tag}-overlay.png")
    return {"page": n + 1, "view": tag, "size_ok": size["original"] == size["html"] or tag == "screen",
            "words": len(wa), "matched": len(moves), "missing": missing[:12],
            "move_median_pt": round(median(moves), 2) if moves else None,
            "move_p95_pt": round(moves[max(0, int(len(moves) * 0.95) - 1)], 2) if moves else None,
            "over_0_5pt": sum(1 for m in moves if m > 0.5), "over_2pt": sum(1 for m in moves if m > 2),
            "fill_diff": round(fill_diff, 4)}


def screen_pages(doc_file: Path) -> list[Image.Image]:
    """Each section.page as the editor shows it on screen, at DPI (1pt = DPI/72 px)."""
    import io

    from playwright.sync_api import sync_playwright
    out = []
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        page = b.new_page(device_scale_factor=(DPI / 72) / (96 / 72), viewport={"width": 1400, "height": 1000})
        page.goto(doc_file.as_uri(), wait_until="networkidle")
        page.evaluate("() => document.fonts.ready.then(() => 1)")
        page.add_style_tag(content="section.page { box-shadow: none !important; }")
        for el in page.query_selector_all("section.page"):
            out.append(Image.open(io.BytesIO(el.screenshot())).convert("RGB"))
        b.close()
    return out



def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    pdf = Path(args[0]).resolve()
    out = Path(args[1] if len(args) > 1 else HERE.parent / f"fidelity_{pdf.stem}").resolve()
    out.mkdir(parents=True, exist_ok=True)
    pages = None
    if "--pages" in sys.argv:
        pages = [int(v) - 1 for v in sys.argv[sys.argv.index("--pages") + 1].split(",")]
    work = Path(tempfile.mkdtemp(prefix="fid_"))
    try:
        doc, assets = convert_to_html(pdf, work)
        (out / "document.html").write_text(doc, encoding="utf-8")
        printed = html_to_pdf(doc, assets)
        screens = screen_pages(assets.parent / "document.html") if "--no-screen" not in sys.argv else []
    finally:
        shutil.rmtree(work, ignore_errors=True)
    (out / "html.pdf").write_bytes(printed)
    n_a = len(pdfium.PdfDocument(pdf))
    n_b = len(pdfium.PdfDocument(printed))
    report = {"pdf": pdf.name, "pages_original": n_a, "pages_html": n_b, "align": align_shifts(doc), "pages": []}
    print(json.dumps(report["align"]), flush=True)
    for n in pages if pages is not None else range(n_a):
        if n >= n_b:
            report["pages"].append({"page": n + 1, "error": "missing in the HTML version"})
            continue
        orig, wa, wb = raster(pdf, n), words(pdf, n), words(printed, n)
        r = compare_page(orig, raster(printed, n), wa, wb, out, n) | edge_moves(edges(pdf, n), edges(printed, n))
        report["pages"].append(r)
        print(json.dumps(r), flush=True)
        if n < len(screens):
            # the screen sheet has the same geometry as the print: words are taken from the print,
            # pixels from the screenshot (fills, header/footer placement)
            r = compare_page(orig, screens[n], wa, wb, out, n, tag="screen")
            r = {k: r[k] for k in ("page", "view", "fill_diff")} | {"size": list(screens[n].size)}
            report["pages"].append(r)
            print(json.dumps(r), flush=True)
    print(f"pages: original {n_a}, html {n_b}")
    (out / "report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    print("saved", out)


if __name__ == "__main__":
    main()
