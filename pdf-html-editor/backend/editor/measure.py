"""Measure one section of the HTML against the PDF, in terms the model and the user can act on.

The document is printed through the export path (binder + Chrome), then compared with the original page
inside the section's frame:
  * text: each fact's words, by pen origin and baseline (box tops depend on font metadata, see CLAUDE.md);
  * boxes and lines: their edges (a bordered box is one path in one PDF and four strips in the other);
  * fills: share of non-text pixels that differ;
and an overlay picture: original in the red channel, HTML in green+blue (cyan = only in the PDF,
red = only in the HTML).
"""
from __future__ import annotations

import io
from collections import defaultdict
from pathlib import Path
from statistics import median

import pdfplumber
import pypdfium2 as pdfium
from PIL import Image, ImageChops, ImageDraw

DPI = 100
SCALE = DPI / 72
OFF_PT = 0.75        # one CSS pixel: Chrome lays print out on this grid, finer is not achievable
EDGE_SEARCH = 15.0   # pt: an edge further away than this counts as not drawn
MAX_DIFFS = 25


def render_pdf(doc: str, assets: Path) -> bytes:
    from engine.binder import bind
    from engine.render import ChromeRenderer
    bound = bind(doc, {})
    with ChromeRenderer() as r:
        return r.render(bound.html, assets, bound.toc_targets).pdf


def _open(pdf):
    return pdfplumber.open(io.BytesIO(pdf) if isinstance(pdf, (bytes, bytearray)) else pdf)


def page_words(pdf, n: int) -> list[tuple]:
    """(text, x0, top, x1, bottom, x, baseline) per word."""
    with _open(pdf) as p:
        if n >= len(p.pages):
            return []
        out = []
        for w in p.pages[n].extract_words(use_text_flow=False, return_chars=True):
            c = w["chars"][0]
            m = c.get("matrix")
            upright = m and abs(m[1]) < 1e-6 and abs(m[2]) < 1e-6 and m[0] > 0 and m[3] > 0
            y = float(c["top"] + (c["y1"] - m[5])) if upright else float(w["bottom"])
            out.append((w["text"], float(w["x0"]), float(w["top"]), float(w["x1"]), float(w["bottom"]), float(w["x0"]), y))
        return out


def page_edges(pdf, n: int) -> list[tuple]:
    out = []
    with _open(pdf) as p:
        if n >= len(p.pages):
            return []
        page = p.pages[n]
        W, H = float(page.width), float(page.height)
        for o in page.rects + page.lines + page.curves:
            x0, x1, t, b = float(o["x0"]), float(o["x1"]), float(o["top"]), float(o["bottom"])
            if x1 - x0 >= W * 0.97 and b - t >= H * 0.97:
                continue                       # page background
            if x1 - x0 >= 4:
                out += [("h", t, x0, x1), ("h", b, x0, x1)]
            if b - t >= 4:
                out += [("v", x0, t, b), ("v", x1, t, b)]
    return out


def raster(pdf, n: int) -> Image.Image | None:
    doc = pdfium.PdfDocument(pdf)
    try:
        return doc[n].render(scale=SCALE).to_pil().convert("RGB") if n < len(doc) else None
    finally:
        doc.close()


def _nearest_edge(edges, d, pos, a0, a1):
    best = None
    for d2, p2, b0, b1 in edges:
        if d2 != d or min(a1, b1) - max(a0, b0) < 0.6 * (a1 - a0):
            continue
        if best is None or abs(p2 - pos) < abs(best - pos):
            best = p2
    return best if best is not None and abs(best - pos) <= EDGE_SEARCH else None


def _dir(v: float, neg: str, pos: str) -> str:
    return f"{abs(v):.1f}pt {pos if v > 0 else neg}"


def section_report(orig, html_pdf, n: int, frame, elements: list[dict], out_png: Path | None = None) -> dict:
    """frame = (x0, y0, x1, y1) of the section on the page (pt). elements: Facts.elements."""
    fx0, fy0, fx1, fy1 = frame
    wa, wb = page_words(orig, n), page_words(html_pdf, n)
    pool = defaultdict(list)
    for w in wb:
        pool[w[0]].append(w)
    diffs: list[tuple[float, str]] = []
    moves, missing_total, words_total = [], 0, 0
    for el in elements:
        if el["kind"] != "text":
            continue
        x0, y0, x1, y1 = el["bbox"]
        mine = [w for w in wa if x0 - 1 <= (w[1] + w[3]) / 2 <= x1 + 1 and y0 - 1 <= (w[2] + w[4]) / 2 <= y1 + 1]
        dxs, dys, lost = [], [], []
        for w in mine:
            words_total += 1
            cands = [c for c in pool.get(w[0], []) if abs(c[5] - w[5]) < 80 and abs(c[6] - w[6]) < 80]
            if not cands:
                lost.append(w[0])
                continue
            c = min(cands, key=lambda c: (c[5] - w[5]) ** 2 + (c[6] - w[6]) ** 2)
            pool[w[0]].remove(c)
            dxs.append(c[5] - w[5])
            dys.append(c[6] - w[6])
            moves.append(((c[5] - w[5]) ** 2 + (c[6] - w[6]) ** 2) ** 0.5)
        missing_total += len(lost)
        label = f'{el["id"]} "{(el.get("text") or "").replace(chr(10), " ")[:30]}"'
        if lost:
            diffs.append((99.0, f"{label}: words not found near their place: {' '.join(lost[:6])}"))
        if dxs:
            dx, dy = median(dxs), median(dys)
            if max(abs(dx), abs(dy)) > OFF_PT:
                parts = ([_dir(dy, "too high", "too low")] if abs(dy) > OFF_PT else []) + \
                        ([_dir(dx, "too far left", "too far right")] if abs(dx) > OFF_PT else [])
                diffs.append((max(abs(dx), abs(dy)), f"{label}: {', '.join(parts)}"))
    ea, eb = page_edges(orig, n), page_edges(html_pdf, n)
    shapes_ok = shapes = 0
    for el in elements:
        if el["kind"] not in ("box", "rule") or not el.get("visible", True):
            continue
        x0, y0, x1, y1 = el["bbox"]
        shapes += 1
        if el["kind"] == "rule":
            want = [("h", (y0 + y1) / 2, x0, x1, "position")]
        else:
            want = [("h", y0, x0, x1, "top edge"), ("h", y1, x0, x1, "bottom edge"),
                    ("v", x0, y0, y1, "left edge"), ("v", x1, y0, y1, "right edge")]
        found, worst, parts = 0, 0.0, []
        for d, pos, a0, a1, name in want:
            # the original's own edge (a stroked rule is measured on the original too, for its centre line)
            ref = _nearest_edge(ea, d, pos, a0, a1)
            ref = pos if ref is None else ref
            got = _nearest_edge(eb, d, ref, a0, a1)
            if got is None:
                continue
            found += 1
            off = got - ref
            if abs(off) > OFF_PT:
                worst = max(worst, abs(off))
                parts.append(f"{name} {_dir(off, 'too high' if d == 'h' else 'too far left', 'too low' if d == 'h' else 'too far right')}")
        kind = "line" if el["kind"] == "rule" else "box"
        if not found:
            diffs.append((50.0, f"{el['id']} {kind}: not drawn (expected at x={x0 - fx0:.1f} y={y0 - fy0:.1f} "
                                f"w={x1 - x0:.1f} h={y1 - y0:.1f})"))
        elif parts:
            diffs.append((worst, f"{el['id']} {kind}: {', '.join(parts)}"))
        else:
            shapes_ok += 1
    # fills, inside the frame, text areas masked (anti-aliasing differs between renderers)
    fill = None
    a, b = raster(orig, n), raster(html_pdf, n)
    if a is not None and b is not None:
        if b.size != a.size:
            b = b.resize(a.size)
        box = tuple(int(round(v * SCALE)) for v in (fx0 - 2, fy0 - 2, fx1 + 2, fy1 + 2))
        box = (max(0, box[0]), max(0, box[1]), min(a.width, box[2]), min(a.height, box[3]))
        ca, cb = a.crop(box), b.crop(box)
        mask = Image.new("L", ca.size, 255)
        dr = ImageDraw.Draw(mask)
        for w in wa + wb:
            dr.rectangle([(w[1] - fx0 + 2) * SCALE - 3, (w[2] - fy0 + 2) * SCALE - 3,
                          (w[3] - fx0 + 2) * SCALE + 3, (w[4] - fy0 + 2) * SCALE + 3], fill=0)
        diff = ImageChops.difference(ca, cb).convert("L").point(lambda v: 255 if v > 12 else 0)
        clear = mask.histogram()[255] or 1
        fill = ImageChops.multiply(diff, mask).histogram()[255] / clear
        if out_png is not None:
            la, lb = ca.convert("L"), cb.convert("L")
            Image.merge("RGB", (la, lb, lb)).save(out_png)
    diffs.sort(key=lambda d: -d[0])
    moves.sort()
    return {
        "words": words_total, "words_matched": len(moves), "words_missing": missing_total,
        "word_median_pt": round(median(moves), 2) if moves else None,
        "words_off": sum(1 for m in moves if m > OFF_PT),
        "shapes": shapes, "shapes_ok": shapes_ok,
        "fill_diff": round(fill, 4) if fill is not None else None,
        "diffs": [d for _, d in diffs[:MAX_DIFFS]], "diffs_total": len(diffs),
    }
