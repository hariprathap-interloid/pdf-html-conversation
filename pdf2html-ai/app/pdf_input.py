"""Step 1-2: PDF -> page images, text lines, pictures, and horizontal parts.

Nothing here measures style. Coordinates are used only to decide which text
and pictures belong to which part of the page; the AI never sees them.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from pathlib import Path

import pdfplumber
import pypdfium2 as pdfium
from PIL import Image


@dataclass
class Line:
    text: str
    top: float      # pt, only used to assign the line to a part
    bottom: float
    x0: float
    x1: float = 0
    size: float = 0     # font size in pt (hint for the AI)
    bold: bool = False


@dataclass
class Picture:
    name: str
    top: float
    bottom: float
    w: float        # pt, given to the AI so it can size the <img>
    h: float


@dataclass
class Page:
    n: int
    w: float
    h: float
    image: str                      # relative to project dir
    lines: list[Line] = field(default_factory=list)
    pictures: list[Picture] = field(default_factory=list)


def render_pages(pdf_path: Path, out_dir: Path, dpi: int, log) -> list[Page]:
    out_dir.mkdir(parents=True, exist_ok=True)
    pdf = pdfium.PdfDocument(str(pdf_path))
    pages = []
    try:
        for i in range(len(pdf)):
            page = pdf[i]
            w, h = page.get_size()
            img = page.render(scale=dpi / 72).to_pil().convert("RGB")
            name = f"page{i + 1}.png"
            img.save(out_dir / name)
            pages.append(Page(n=i + 1, w=round(w, 2), h=round(h, 2), image=f"pages/{name}"))
            log(f"Page {i + 1}: {w:.0f} x {h:.0f} pt rendered at {dpi} dpi ({img.width} x {img.height} px)")
    finally:
        pdf.close()
    return pages


def _group_lines(words: list[dict]) -> list[Line]:
    """Words -> lines. A line is also split where there is a wide gap, so a
    label and its value on the same row arrive as two separate items."""
    words = sorted(words, key=lambda w: (round(w["top"]), w["x0"]))
    rows: list[list[dict]] = []
    for w in words:
        hgt = w["bottom"] - w["top"]
        for row in rows:
            r = row[0]
            if abs(r["top"] - w["top"]) < 0.5 * hgt:
                row.append(w)
                break
        else:
            rows.append([w])
    lines: list[Line] = []
    for row in rows:
        row.sort(key=lambda w: w["x0"])
        seg = [row[0]]
        for w in row[1:]:
            size = w["bottom"] - w["top"]
            if w["x0"] - seg[-1]["x1"] > 1.5 * size:
                lines.append(_line(seg))
                seg = [w]
            else:
                seg.append(w)
        lines.append(_line(seg))
    lines.sort(key=lambda l: (round(l.top), l.x0))
    return lines


BOLD = ("bold", "black", "heavy", "semibold", "demi")


def _line(seg: list[dict]) -> Line:
    sizes = sorted(w.get("size", 0) for w in seg)
    return Line(
        text=" ".join(w["text"] for w in seg),
        top=min(w["top"] for w in seg),
        bottom=max(w["bottom"] for w in seg),
        x0=seg[0]["x0"],
        x1=seg[-1]["x1"],
        size=round(sizes[len(sizes) // 2] * 2) / 2,
        bold=all(any(b in w.get("fontname", "").lower() for b in BOLD) for w in seg),
    )


def read_text_and_pictures(pdf_path: Path, pages: list[Page], project_dir: Path, dpi: int, log):
    assets = project_dir / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    k = 0
    with pdfplumber.open(str(pdf_path)) as pdf:
        for page, pp in zip(pages, pdf.pages):
            page.lines = _group_lines(pp.extract_words(keep_blank_chars=False, extra_attrs=["size", "fontname"]))
            log(f"Page {page.n}: {len(page.lines)} text lines read from the text layer")
            img = Image.open(project_dir / page.image)
            s = dpi / 72
            for im in pp.images:
                x0, top, x1, bottom = im["x0"], im["top"], im["x1"], im["bottom"]
                if x1 - x0 < 2 or bottom - top < 2:
                    continue
                k += 1
                name = f"pic{k}.png"
                img.crop((int(x0 * s), int(top * s), int(x1 * s), int(bottom * s))).save(assets / name)
                page.pictures.append(Picture(name, top, bottom, round(x1 - x0, 1), round(bottom - top, 1)))
            if page.pictures:
                log(f"Page {page.n}: {len(page.pictures)} picture(s) cut out: "
                    + ", ".join(p.name for p in page.pictures))


def split_page(page: Page, project_dir: Path, dpi: int, max_part_pt: float, min_part_pt: float, log) -> list[dict]:
    """Cut the page into horizontal parts at blank gaps, never through text or pictures."""
    img = Image.open(project_dir / page.image).convert("L")
    W, H = img.size
    s = dpi / 72
    px = img.load()
    bg = max(img.getcolors(W * H) or [(0, 255)])[1]
    step = max(1, W // 400)

    blocked = [False] * H
    for item in [*page.lines, *page.pictures]:
        for y in range(max(0, int(item.top * s) - 1), min(H, int(item.bottom * s) + 2)):
            blocked[y] = True

    def blank(y):
        return not blocked[y] and all(abs(px[x, y] - bg) <= 10 for x in range(0, W, step))

    cuts, run = [], 0
    for y in range(H):
        if blank(y):
            run += 1
        else:
            if run >= 3 and y - run > 0:
                cuts.append((y - run // 2, run))
            run = 0
    max_px, min_px = max_part_pt * s, min_part_pt * s

    bounds, start = [], 0
    while start < H:
        if H - start <= max_px:
            end = H
        else:
            # prefer the widest blank gap (between sections), not the last one that fits
            # (which is often between two table rows)
            ok = [c for c in cuts if start + min_px <= c[0] <= start + max_px]
            later = [c[0] for c in cuts if c[0] > start + min_px]
            end = max(ok, key=lambda c: (c[1], c[0]))[0] if ok else (min(later) if later else H)
        bounds.append((start, end))
        start = end

    parts = []
    crops = project_dir / "parts"
    crops.mkdir(exist_ok=True)
    for i, (y0, y1) in enumerate(bounds, 1):
        top, bottom = y0 / s, y1 / s
        lines = [l for l in page.lines if top <= (l.top + l.bottom) / 2 < bottom]
        pics = [p for p in page.pictures if top <= (p.top + p.bottom) / 2 < bottom]
        crop = img.crop((0, y0, W, y1))
        has_ink = crop.getextrema() != (bg, bg) and any(
            abs(v - bg) > 10 for v in crop.resize((max(1, W // 8), max(1, (y1 - y0) // 8))).getdata())
        # where the ink starts and ends left/right: the rest is white page margin (hint for the AI)
        cols = crop.resize((W, 1), Image.BOX) if y1 > y0 else None
        ink_cols = [x for x, v in enumerate(cols.getdata()) if abs(v - bg) > 2] if cols else []
        margin_l = round(ink_cols[0] / s, 1) if ink_cols else 0
        margin_r = round((W - 1 - ink_cols[-1]) / s, 1) if ink_cols else 0
        rows = crop.resize((1, max(1, y1 - y0)), Image.BOX) if y1 > y0 else None
        ink_rows = [y for y, v in enumerate(rows.getdata()) if abs(v - bg) > 1] if rows else []
        margin_t = round(ink_rows[0] / s, 1) if ink_rows else 0
        margin_b = round((y1 - y0 - 1 - ink_rows[-1]) / s, 1) if ink_rows else 0
        pid = f"p{page.n}-{i}"
        name = f"parts/{pid}.png"
        Image.open(project_dir / page.image).crop((0, y0, W, y1)).save(project_dir / name)
        parts.append({
            "id": pid, "page": page.n, "index": i,
            "top": round(top, 2), "height": round(bottom - top, 2), "width": page.w,
            "y0": y0, "y1": y1, "image": name,
            "kind": "content" if (lines or pics or has_ink) else "blank",
            "lines": [l.text for l in lines],
            "line_styles": [{"size": l.size, "bold": l.bold, "x0": round(l.x0, 1), "x1": round(l.x1, 1),
                             "top": round(l.top, 1), "bottom": round(l.bottom, 1)} for l in lines],
            "margin_left": margin_l, "margin_right": margin_r,
            "margin_top": margin_t, "margin_bottom": margin_b,
            "pictures": [asdict(p) for p in pics],
            "status": "waiting", "attempts": [], "current": None,
        })
    log(f"Page {page.n}: split into {len(parts)} parts at blank gaps "
        f"({', '.join(f'{p['height']:.0f}pt' for p in parts)}); "
        f"{sum(p['kind'] == 'blank' for p in parts)} blank part(s) need no AI")
    return parts
