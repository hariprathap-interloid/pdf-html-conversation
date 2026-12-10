"""Any PDF -> a first editable layout (layout.json), with no AI.

The layout is the editor's model: a list of blocks, each with a box on its source page (in the page's
*visible* space: crop box applied, rotation applied, points, origin top-left) and a kind:

    text   static text (may hold {page} / {pages} tokens; those print only in headers and footers)
    field  one bound value            crop   a static picture cut from the original page
    image  a mapped image URL         chart  a chart generated from data
    table  a repeat-table             cards  a repeat-card gallery
    box    a filled/bordered panel    rule   a horizontal line

Everything is derived from geometry: words -> lines -> paragraphs, filled/stroked shapes -> boxes and
rules, embedded images -> crops, analyze.detect_charts -> crops that remember the detected chart type
and style (so switching them to "Generated chart" starts from the original's look), and text that
repeats in the top/bottom band of most pages -> header/footer. "Page 3 of 12"-like text becomes
{page}/{pages} tokens. Nothing here knows a particular document.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median
from typing import Any

import pdfplumber
import pypdfium2 as pdfium

from .analyze import AnalyzeError, _bbox, _closed, _open_checked, candidate_boxes, detect_charts, font_info, to_hex

LAYOUT_VERSION = 1
EDGE_ZONE = 0.11          # top/bottom fraction of the page searched for headers and footers
MAX_BOXES_PER_PAGE = 120  # table-cell grids would otherwise flood the editor
WHITE = {"#FFFFFF", None}
PIXEL_SCALE = 1.0         # page render used to read the colours actually painted


# ------------------------------------------------------------------ page space
def page_view(page) -> tuple[float, float, float, float]:
    """(ox, oy, width, height) of the visible page in pdfplumber's coordinates. pdfplumber already applies
    /Rotate; the crop box still has to be subtracted (pypdfium2 renders only the crop box)."""
    cb = getattr(page, "cropbox", None) or page.bbox
    x0, y0, x1, y1 = (float(v) for v in cb)
    px0, py0, px1, py1 = (float(v) for v in page.bbox)
    x0, y0, x1, y1 = max(x0, px0), max(y0, py0), min(x1, px1), min(y1, py1)
    if x1 - x0 < 1 or y1 - y0 < 1:
        x0, y0, x1, y1 = px0, py0, px1, py1
    return x0, y0, x1 - x0, y1 - y0


def _shift(bb, ox, oy):
    return [round(bb[0] - ox, 1), round(bb[1] - oy, 1), round(bb[2] - ox, 1), round(bb[3] - oy, 1)]


def _area(b):
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def _overlap(a, b):
    return _area([max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])])


def mostly_inside(inner, outer, share=0.7) -> bool:
    a = _area(inner)
    if a <= 0:
        cx, cy = (inner[0] + inner[2]) / 2, (inner[1] + inner[3]) / 2
        return outer[0] <= cx <= outer[2] and outer[1] <= cy <= outer[3]
    return _overlap(inner, outer) / a >= share


def _clip(bb, w, h):
    return [max(0.0, bb[0]), max(0.0, bb[1]), min(w, bb[2]), min(h, bb[3])]


# ------------------------------------------------------------------ text
def _style_of(w) -> dict:
    fi = font_info(w.get("fontname", ""))
    return {"font": fi["mapped_family"], "size": round(float(w.get("size") or 10), 1),
            "weight": fi["weight"], "italic": fi["style"] == "italic",
            "color": to_hex(w.get("non_stroking_color")) or "#000000"}


def _key(st):
    return (st["font"], st["size"], st["weight"], st["italic"], st["color"], st.get("letter_spacing"))


def text_segments(page, ox, oy) -> tuple[list[dict], list[list[float]]]:
    """Words -> horizontal segments (a run of words in one style with no wide gap).
    Returns (segments, boxes of non-upright text)."""
    try:
        words = page.extract_words(extra_attrs=["fontname", "size", "non_stroking_color"],
                                   keep_blank_chars=False, use_text_flow=False, return_chars=True)
    except Exception:  # noqa: BLE001 - odd colour spaces etc.: fall back to style-less words
        words = page.extract_words()
    rotated, rows = [], []
    for w in words:
        if not w.get("upright", True):
            rotated.append(_shift([w["x0"], w["top"], w["x1"], w["bottom"]], ox, oy))
            continue
        st = _style_of(w)
        # a short word's gaps may all be kerning pairs ("T.", "AV", "To"), not tracking: only words with
        # enough letters, where kerned pairs are a minority, say anything about the letter spacing
        gaps = _letter_gaps(w)
        if len(gaps) < TRACK_MIN_GAPS:
            gaps = []
        track = median(gaps) if gaps else None
        bb = _shift([w["x0"], w["top"], w["x1"], w["bottom"]], ox, oy)
        base = _baseline(w, bb)
        for r in rows:
            if (_key(r["style"]) == _key(st) and abs(r["bb"][1] - bb[1]) < st["size"] * 0.45
                    and (track is None or r["track"] is None or abs(r["track"] - track) < 0.15)):
                r["words"].append((bb, w["text"], base))
                r["gaps"].extend(gaps)
                r["track"] = median(r["gaps"]) if len(r["gaps"]) >= TRACK_MIN_GAPS else None
                r["bb"][1] = min(r["bb"][1], bb[1])
                break
        else:
            rows.append({"style": st, "bb": list(bb), "words": [(bb, w["text"], base)], "gaps": list(gaps),
                         "track": track})
    for r in rows:   # letter spacing (PDF Tc == CSS letter-spacing; see tests: tracking sample)
        if r["track"] is not None and abs(r["track"]) >= LETTER_SPACING_MIN:
            r["style"]["letter_spacing"] = round(r["track"], 2)
    segs = []
    for r in rows:
        ws = sorted(r["words"], key=lambda t: t[0][0])
        gap_limit = max(r["style"]["size"] * 1.1, 5)
        cur = [ws[0]]
        for item in ws[1:]:
            if item[0][0] - cur[-1][0][2] > gap_limit:
                segs.append(_seg(cur, r["style"]))
                cur = [item]
            else:
                cur.append(item)
        segs.append(_seg(cur, r["style"]))
    segs.sort(key=lambda s: (round(s["bbox"][1]), s["bbox"][0]))
    return segs, rotated


LETTER_SPACING_MIN = 0.05   # pt; below this a line is set without tracking (output stays unchanged)
TRACK_MIN_GAPS = 3          # letter gaps needed before a word or line has a letter spacing of its own


def _letter_gaps(word: dict) -> list[float]:
    """Gaps between consecutive letters of one word. The char box is the glyph's advance width, so
    the gap is exactly the PDF's character spacing (Tc), which is CSS letter-spacing."""
    cs = word.get("chars") or []
    return [b["x0"] - a["x1"] for a, b in zip(cs, cs[1:]) if a.get("text", "").strip() and b.get("text", "").strip()]


def _baseline(word: dict, bb: list[float]) -> float | None:
    """Where the word's baseline is (top-down page coordinates, like bb). The text matrix holds the
    exact baseline; the char box around it depends on the font's declared descent, which varies."""
    cs = word.get("chars") or []
    if not cs or not cs[0].get("matrix") or "y1" not in cs[0]:
        return None
    c = cs[0]
    return bb[1] + (c["top"] - word["top"]) + (float(c["y1"]) - float(c["matrix"][5]))


def _seg(items, style):
    bbs = [it[0] for it in items]
    bases = [it[2] for it in items if len(it) > 2 and it[2] is not None]
    return {"text": " ".join(it[1] for it in items),
            "bbox": [min(b[0] for b in bbs), min(b[1] for b in bbs), max(b[2] for b in bbs), max(b[3] for b in bbs)],
            "style": dict(style), "baseline": median(bases) if bases else None}


def paragraphs(segs: list[dict]) -> list[dict]:
    """Stack segments of one style that sit under each other with line-sized gaps into paragraphs."""
    paras: list[dict] = []
    for s in segs:
        sz = s["style"]["size"]
        best = None
        for p in paras:
            last = p["lines"][-1]
            if _key(p["style"]) != _key(s["style"]):
                continue
            gap = s["bbox"][1] - last["bbox"][3]
            if not (-0.25 * sz <= gap <= 0.75 * sz):
                continue
            left = abs(s["bbox"][0] - last["bbox"][0]) < 0.9 * sz
            right = abs(s["bbox"][2] - last["bbox"][2]) < 0.9 * sz
            center = abs((s["bbox"][0] + s["bbox"][2]) - (last["bbox"][0] + last["bbox"][2])) / 2 < sz
            if (left or right or center) and min(s["bbox"][2], p["bbox"][2]) > max(s["bbox"][0], p["bbox"][0]):
                best = (p, "left" if left else "right" if right else "center")
                break
        if best:
            p, how = best
            p["lines"].append(s)
            p["bbox"] = [min(p["bbox"][0], s["bbox"][0]), p["bbox"][1], max(p["bbox"][2], s["bbox"][2]), s["bbox"][3]]
            p["aligns"].append(how)
        else:
            paras.append({"lines": [s], "bbox": list(s["bbox"]), "style": dict(s["style"]), "aligns": []})
    out = []
    for p in paras:
        al = Counter(p["aligns"]).most_common(1)[0][0] if p["aligns"] else "left"
        first = p["lines"][0].get("baseline")
        out.append({"text": "\n".join(ln["text"] for ln in p["lines"]), "bbox": [round(v, 1) for v in p["bbox"]],
                    "style": {**p["style"], "align": al},
                    # first baseline below the block's top: codegen puts the browser's baseline there
                    "baseline": round(first - p["bbox"][1], 2) if first is not None else None})
    return out


_PAGE_OF = re.compile(r"(\d+)(\s*(?:of|/|de|von|sur|di|из)\s*)(\d+)", re.I)
_PAGE_ONLY = re.compile(r"^\s*((?:page|pg\.?|p\.|seite|página|pagina)\s*)?(\d+)\s*$", re.I)


def _tok(kind, digits):
    return "{%s:2}" % kind if len(digits) == 2 and digits.startswith("0") else "{%s}" % kind


def page_tokens(text: str, number: int, total: int) -> str | None:
    """'PAGE 06 / 16' on page 6 of 16 -> 'PAGE {page:2} / {pages:2}'. None if it is not a page number."""
    for m in _PAGE_OF.finditer(text):
        if int(m.group(1)) == number and int(m.group(3)) == total:
            pad = any(len(g) == 2 and g.startswith("0") for g in (m.group(1), m.group(3)))
            pt, ps = ("{page:2}", "{pages:2}") if pad else ("{page}", "{pages}")
            return text[:m.start()] + pt + m.group(2) + ps + text[m.end():]
    m = _PAGE_ONLY.match(text)
    if m and int(m.group(2)) == number:
        return (m.group(1) or "") + _tok("page", m.group(2))
    return None


# ------------------------------------------------------------------ drawings
def seen_color(img, bb, scale: float, declared: str | None = None) -> tuple[str | None, float, float]:
    """The colour actually painted inside a box (transparency, patterns and shadows included), from the
    rendered page: (most common colour, its share of the box)."""
    if img is None:
        return None, 0.0, 1.0
    x0, y0, x1, y1 = (int(round(v * scale)) for v in (bb[0] + 1.5, bb[1] + 1.5, bb[2] - 1.5, bb[3] - 1.5))
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(img.width, x1), min(img.height, y1)
    if x1 - x0 < 2 or y1 - y0 < 2:
        return None, 0.0, 1.0
    region = img.crop((x0, y0, x1, y1))
    region.thumbnail((48, 48))
    px = [(r // 6 * 6, g // 6 * 6, b // 6 * 6) for r, g, b in region.get_flattened_data()] \
        if hasattr(region, "get_flattened_data") else [(r // 6 * 6, g // 6 * 6, b // 6 * 6) for r, g, b in region.getdata()]
    counts = Counter(px)
    (c, n), = counts.most_common(1)
    hexed = "#%02X%02X%02X" % tuple(min(255, v + 3 if v >= 249 else v) for v in c)
    if declared:  # how much of the box really shows the colour the PDF declares
        d = tuple(int(declared[i:i + 2], 16) for i in (1, 3, 5))
        near = sum(k for col, k in counts.items() if sum(abs(a - b) for a, b in zip(col, d)) <= 30)
        return hexed, n / len(px), near / len(px)
    return hexed, n / len(px), 0.0


def mean_color(img, bb, scale: float) -> tuple[int, int, int] | None:
    if img is None:
        return None
    x0, y0, x1, y1 = (int(round(v * scale)) for v in (bb[0] + 1.5, bb[1] + 1.5, bb[2] - 1.5, bb[3] - 1.5))
    x0, y0, x1, y1 = max(0, x0), max(0, y0), min(img.width, x1), min(img.height, y1)
    if x1 - x0 < 2 or y1 - y0 < 2:
        return None
    from PIL import ImageStat
    return tuple(int(round(v)) for v in ImageStat.Stat(img.crop((x0, y0, x1, y1))).mean[:3])


SHADOW_RING_SHARE = 0.4  # share of the ring that shows the page colour for an outer box to be a shadow
RING_MIN_PX = 200


def ring_page_share(img, bb, kids: list[list[float]], scale: float, page_rgb=(255, 255, 255)) -> float | None:
    """Share of the pixels between a box's edge and the boxes inside it that show the page colour.
    A drop shadow is drawn as a bigger dark rect under a card through a soft mask: pdfplumber reports
    it as a solid rect, but around the card it fades into the page. A real panel shows its own colour
    there. None when there is no ring to look at."""
    if img is None or not kids:
        return None
    step = max(1, int(round(scale)))
    near = total = 0
    for y in range(max(0, int(bb[1] * scale)), min(img.height, int(bb[3] * scale)), step):
        for x in range(max(0, int(bb[0] * scale)), min(img.width, int(bb[2] * scale)), step):
            if any(k[0] * scale <= x <= k[2] * scale and k[1] * scale <= y <= k[3] * scale for k in kids):
                continue
            total += 1
            near += sum(abs(a - b) for a, b in zip(img.getpixel((x, y)), page_rgb)) <= 24
    return near / total if total >= RING_MIN_PX else None


def drawings(page, ox, oy, W, H, img=None, scale: float = 1.0) -> tuple[list[dict], list[dict], str | None, list[list[float]]]:
    """-> (boxes, rules, page background colour, small marks). Marks are icons, checkboxes, ticks and
    other small vector art: they become pictures, since HTML has no element for them."""
    boxes: list[dict] = []
    rules: list[dict] = []
    marks: list[list[float]] = []
    background = None
    for o in page.rects + page.curves:
        if not (o.get("object_type") == "rect" or _closed(o)):
            if o.get("stroke") or o.get("fill"):
                bb = _clip(_shift(_bbox(o), ox, oy), W, H)
                if 0 < bb[2] - bb[0] <= 60 and 0 < bb[3] - bb[1] <= 60:
                    marks.append(bb)
            continue
        fill = to_hex(o.get("non_stroking_color")) if o.get("fill") else None
        stroke = to_hex(o.get("stroking_color")) if o.get("stroke") else None
        # a pattern fill (hatching, tiles) has no colour of its own: read it from the page below
        pattern = bool(o.get("fill")) and fill is None
        if fill in WHITE and stroke in WHITE and not pattern:
            continue
        bb = _clip(_shift(_bbox(o), ox, oy), W, H)
        w, h = bb[2] - bb[0], bb[3] - bb[1]
        if w <= 0 or h <= 0:
            continue
        if w >= W * 0.97 and h >= H * 0.97:
            background = fill if fill not in WHITE else background
            continue
        if h <= 2.5 and w >= 15:
            rules.append({"bbox": bb, "color": fill or stroke, "thickness": round(max(h, 0.5), 2)})
            continue
        if w < 12 or h < 8:
            if w >= 3 and h >= 3:
                marks.append(bb)
            continue
        lw = round(float(o.get("linewidth") or 1), 2) if stroke not in WHITE else 0
        for b in boxes:
            # the same panel drawn twice (shadow + card, fill + border): what is painted later is on top
            if all(abs(a - c) < 4 for a, c in zip(b["bbox"], bb)):
                if fill:
                    b["fill"], b["bbox"] = fill, bb
                if pattern:
                    b["pattern"] = True
                if stroke not in WHITE:
                    b["stroke"], b["stroke_width"] = stroke, lw
                break
        else:
            boxes.append({"bbox": bb, "fill": fill, "stroke": stroke if stroke not in WHITE else None,
                          "stroke_width": lw, "radius": 0 if o.get("object_type") == "rect" else 4,
                          "pattern": pattern})
    for ln in page.lines:
        if abs(ln["top"] - ln["bottom"]) < 1.2 and ln["width"] >= 15:
            bb = _clip(_shift(_bbox(ln), ox, oy), W, H)
            rules.append({"bbox": bb, "color": to_hex(ln.get("stroking_color")) or "#000000",
                          "thickness": round(float(ln.get("linewidth") or 1), 2)})
    # drop shadows: an outer filled box whose ring around the boxes inside it shows the page
    page_rgb = tuple(int(background[i:i + 2], 16) for i in (1, 3, 5)) if background else (255, 255, 255)
    for b in boxes:
        if not b["fill"] or b["fill"] in WHITE:
            continue
        kids = [c["bbox"] for c in boxes if c is not b and c["bbox"] != b["bbox"] and mostly_inside(c["bbox"], b["bbox"], 0.95)]
        share = ring_page_share(img, b["bbox"], kids, scale, page_rgb)
        if share is not None and share >= SHADOW_RING_SHARE:
            b["fill"], b["shadow"] = None, True
    # pattern fills: the average colour they show (a flat tint is the closest plain CSS fill)
    for b in boxes:
        if b.get("pattern") and not b["fill"]:
            mean = mean_color(img, b["bbox"], scale)
            if mean and sum(255 - v for v in mean) > 6:
                b["fill"] = "#%02X%02X%02X" % mean
    # trust the pixels: a shadow drawn as a big translucent dark rect, or a hatched placeholder,
    # is reported by pdfplumber as its solid base colour
    for b in boxes:
        if b["fill"]:
            seen, share, declared_share = seen_color(img, b["bbox"], scale, b["fill"])
            if seen and (share >= 0.3 or declared_share < 0.1):
                b["fill"] = "#FFFFFF" if seen in ("#FCFCFC", "#FFFFFF", "#FDFDFD") else seen
    # a white panel matters only when it covers something coloured (a card on a dark band)
    coloured = [b["bbox"] for b in boxes if b["fill"] not in WHITE]
    boxes = [b for b in boxes if b["fill"] not in WHITE or b["stroke"]
             or any(mostly_inside(b["bbox"], c, 0.6) and b["bbox"] != c for c in coloured)]
    for b in boxes:
        if b["fill"] == "#FFFFFF" and not any(mostly_inside(b["bbox"], c, 0.6) and b["bbox"] != c for c in coloured):
            b["fill"] = None
    return boxes, rules, background, marks


# ------------------------------------------------------------------ main
class _Ids:
    def __init__(self):
        self.n = 0

    def __call__(self):
        self.n += 1
        return f"b{self.n}"


def _norm(text: str) -> str:
    return re.sub(r"\d+", "#", text.strip().lower())


def auto_layout(pdf_path: Path | str, max_pages: int = 60) -> dict:
    """Build the first layout for any PDF. Raises AnalyzeError for files that can't be read."""
    pdf_path = Path(pdf_path)
    _open_checked(pdf_path)
    try:
        pdf = pdfplumber.open(pdf_path)
    except Exception as e:  # noqa: BLE001
        raise AnalyzeError(f"the PDF could not be parsed ({type(e).__name__})") from None
    new_id = _Ids()
    pages_out, blocks, warnings = [], [], []
    pix = pdfium.PdfDocument(str(pdf_path))
    with pdf:
        total = len(pdf.pages)
        if total == 0:
            raise AnalyzeError("the PDF has no pages")
        if total > max_pages:
            warnings.append(f"only the first {max_pages} of {total} pages were laid out")
        for i, page in enumerate(pdf.pages[:max_pages]):
            n = i + 1
            try:
                img = None
                try:
                    img = pix[i].render(scale=PIXEL_SCALE).to_pil().convert("RGB")
                except Exception:  # noqa: BLE001 - colours then come from the drawing only
                    pass
                pinfo, pblocks = _page_layout(page, n, total, new_id, warnings, img)
            except Exception as e:  # noqa: BLE001 - one bad page must not stop the rest
                warnings.append(f"page {n}: could not be laid out ({type(e).__name__}); left empty")
                ox, oy, W, H = page_view(page)
                pinfo, pblocks = {"number": n, "width": round(W, 1), "height": round(H, 1)}, []
            pages_out.append(pinfo)
            blocks.extend(pblocks)
    pix.close()
    _mark_running(blocks, pages_out, total)
    _drop_crop_duplicates(blocks)
    texts = [b for b in blocks if b["kind"] == "text" and b["role"] == "body"]
    base = _base_style(texts)
    first = pages_out[0]
    if not any(b["kind"] == "text" for b in blocks):
        warnings.append("no text layer was found: pages are kept as pictures (scanned PDF?)")
    for p in pages_out:
        p["break_before"] = p["number"] > 1
        p["margin"] = _margins(p, [b for b in blocks if b["page"] == p["number"]])
    return {
        "version": LAYOUT_VERSION,
        "source": {"file": pdf_path.name, "pages": total},
        "page": {"width": first["width"], "height": first["height"]},
        "base": base,
        "pages": pages_out,
        "blocks": blocks,
        "warnings": warnings,
    }


def _page_layout(page, n, total, new_id, warnings, img=None) -> tuple[dict, list[dict]]:
    ox, oy, W, H = page_view(page)
    out: list[dict] = []

    def add(kind, bb, **kw):
        bb = _clip(bb, W, H)  # content cut off by the crop box: keep the visible part only
        if bb[2] - bb[0] < 0.5 or bb[3] - bb[1] < 0.2:
            if not (bb[2] > bb[0] and bb[3] >= bb[1] and kind == "rule"):
                return None
        bb = [bb[0], bb[1], max(bb[2], bb[0] + 1), max(bb[3], bb[1] + 1)]  # hairlines still get a box
        if bb[2] > W:
            bb = [bb[0] - (bb[2] - W), bb[1], W, bb[3]]
        if bb[3] > H:
            bb = [bb[0], bb[1] - (bb[3] - H), bb[2], H]
        b = {"id": new_id(), "page": n, "kind": kind, "role": "body", "bbox": [round(v, 1) for v in bb]}
        b.update(kw)
        out.append(b)
        return b

    # pictures: embedded images (a page-size image = scanned page)
    for im in page.images:
        bb = _clip(_shift(_bbox(im), ox, oy), W, H)
        if bb[2] - bb[0] >= 6 and bb[3] - bb[1] >= 6:
            add("crop", bb, note="image in the original")
    # charts: detected on the page, kept as a picture that remembers the chart's type and style
    objs = page.rects + page.curves + page.lines
    charts = []
    if len(objs) <= 40_000:
        try:
            charts = detect_charts(page, objs, page.chars, candidate_boxes(page))
        except Exception as e:  # noqa: BLE001
            warnings.append(f"page {n}: chart detection failed ({type(e).__name__})")
    segs, rotated = text_segments(page, ox, oy)
    sizes = Counter(s["style"]["size"] for s in segs)
    body_size = sizes.most_common(1)[0][0] if sizes else 10
    for c in charts:
        bb = _clip(_shift(c["bbox"], ox, oy), W, H)
        label_size = float((c.get("style") or {}).get("label_size") or body_size * 0.95)
        # a chart's parts touch each other: grow the box over every open line and small shape that
        # reaches it (a series the detector did not count still belongs to the picture) -- but never
        # over a title or body text, which must stay editable
        bigger = [s["bbox"] for s in segs if s["style"]["size"] > label_size + 0.6]
        bb = _grow_over(bb, [_clip(_shift(_bbox(o), ox, oy), W, H) for o in objs
                             if not ((o.get("object_type") == "rect" or _closed(o)) and o["width"] > 60 and o["height"] > 24)
                             and o["width"] < W * 0.9], gap=3,
                        allowed=lambda nb: not any(mostly_inside(t, nb, 0.3) for t in bigger))
        # tick and axis labels hug the plot area: short, small text next to it is part of the picture
        for _ in range(2):
            for s in segs:
                sb = s["bbox"]
                near = (sb[0] < bb[2] + 18 and sb[2] > bb[0] - 18 and sb[1] < bb[3] + 14 and sb[3] > bb[1] - 14)
                if near and s["style"]["size"] <= label_size + 0.6 and len(s["text"]) <= 16:
                    bb = [min(bb[0], sb[0]), min(bb[1], sb[1]), max(bb[2], sb[2]), max(bb[3], sb[3])]
        # a title (or other larger text) at the top/bottom edge stays text: trim the picture past it
        for t in sorted(bigger, key=lambda t: t[1]):
            if mostly_inside(t, bb, 0.5):
                h = bb[3] - bb[1]
                if t[1] - bb[1] < h * 0.35:
                    bb = [bb[0], max(bb[1], t[3] + 1), bb[2], bb[3]]
                elif bb[3] - t[3] < h * 0.35:
                    bb = [bb[0], bb[1], bb[2], min(bb[3], t[1] - 1)]
        if bb[3] - bb[1] < 8:
            continue
        add("crop", bb, note=f"{c['type']} chart in the original",
            detected={"chart": c["type"], "style": c.get("style", {}), "bars": c.get("bars"), "lines": c.get("lines")})
    # rotated text cannot flow as HTML text: keep it as a picture
    for cl in _cluster_boxes(rotated, gap=6):
        add("crop", cl, note="rotated text in the original")
    pictures = [b["bbox"] for b in out]

    def covered(bb):
        return any(mostly_inside(bb, p) for p in pictures)

    boxes, rules, background, marks = drawings(page, ox, oy, W, H, img, PIXEL_SCALE)
    mark_groups = [g for g in _cluster_boxes([m for m in marks if not covered(m)], gap=1.5)
                   if g[2] - g[0] <= 80 and g[3] - g[1] <= 80][:200]
    for g in mark_groups:
        add("crop", [g[0] - 0.5, g[1] - 0.5, g[2] + 0.5, g[3] + 0.5], note="drawing in the original")
    pictures.extend(b["bbox"] for b in out[len(pictures):])
    paras = [p for p in paragraphs([s for s in segs if not covered(s["bbox"])])]
    boxes = [b for b in boxes if not covered(b["bbox"])]
    boxes = [b for b in boxes if b["fill"] or any(mostly_inside(p["bbox"], b["bbox"]) for p in paras)
             or (b["bbox"][2] - b["bbox"][0] >= 60 and b["bbox"][3] - b["bbox"][1] >= 24)]
    if len(boxes) > MAX_BOXES_PER_PAGE:
        warnings.append(f"page {n}: {len(boxes)} boxes; only the {MAX_BOXES_PER_PAGE} largest kept")
        boxes = sorted(boxes, key=lambda b: -_area(b["bbox"]))[:MAX_BOXES_PER_PAGE]
    for b in boxes:
        add("box", b["bbox"], style={"bg": b["fill"], "border_color": b["stroke"],
                                     "border_width": b["stroke_width"], "radius": b["radius"]})
    for r in rules:
        if not covered(r["bbox"]):
            add("rule", r["bbox"], style={"color": r["color"], "thickness": r["thickness"]})
    for p in paras:
        extra = {"baseline": p["baseline"]} if p.get("baseline") is not None else {}
        add("text", p["bbox"], text=p["text"], style=p["style"], **extra)
    info = {"number": n, "width": round(W, 1), "height": round(H, 1)}
    if background:
        info["background"] = background
    return info, out


def _grow_over(bb, parts, gap, allowed=lambda nb: True):
    """Grow bb over every part that touches it, repeating until nothing more touches; a step that
    allowed() refuses is skipped."""
    bb = list(bb)
    changed = True
    while changed:
        changed = False
        for p in parts:
            if p[0] < bb[2] + gap and p[2] > bb[0] - gap and p[1] < bb[3] + gap and p[3] > bb[1] - gap and not (
                    p[0] >= bb[0] and p[1] >= bb[1] and p[2] <= bb[2] and p[3] <= bb[3]):
                nb = [min(bb[0], p[0]), min(bb[1], p[1]), max(bb[2], p[2]), max(bb[3], p[3])]
                if allowed(nb):
                    bb = nb
                    changed = True
    return bb


def _cluster_boxes(bbs, gap):
    groups: list[list[float]] = []
    for bb in sorted(bbs, key=lambda b: (b[0], b[1])):
        for g in groups:
            if bb[0] < g[2] + gap and bb[2] > g[0] - gap and bb[1] < g[3] + gap and bb[3] > g[1] - gap:
                g[:] = [min(g[0], bb[0]), min(g[1], bb[1]), max(g[2], bb[2]), max(g[3], bb[3])]
                break
        else:
            groups.append(list(bb))
    return groups


def _mark_running(blocks, pages, total):
    """Text and pictures in the top/bottom band: page numbers -> tokens; things that repeat on most
    pages -> header/footer."""
    heights = {p["number"]: p["height"] for p in pages}
    widths = {p["number"]: p["width"] for p in pages}
    counts: Counter = Counter()
    zone_of = {}
    boxes = defaultdict(list)
    for b in blocks:
        if b["kind"] == "box":
            boxes[b["page"]].append(b["bbox"])
    for b in blocks:
        H = heights[b["page"]]
        if b["bbox"][3] <= H * EDGE_ZONE:
            zone = "header"
        elif b["bbox"][1] >= H * (1 - EDGE_ZONE):
            zone = "footer"
        else:
            continue
        if b["kind"] == "text":  # a page number always moves to the margin box, so it can count
            tok = page_tokens(b["text"].replace("\n", " "), b["page"], total)
            if tok is not None:
                b["text"], b["role"] = tok, zone
                continue
        if b["kind"] != "box" and any(mostly_inside(b["bbox"], bx, 0.8) for bx in boxes[b["page"]]):
            continue  # part of a panel (e.g. a title band): the panel stays in the body as a whole
        zone_of[b["id"]] = zone
        counts[_sig(b)] += 1
    need = max(2, (len(pages) + 1) // 2)
    for b in blocks:
        z = zone_of.get(b["id"])
        if z and b["role"] == "body" and b["kind"] in ("text", "crop") and len(pages) >= 2 and counts[_sig(b)] >= need:
            b["role"] = z
    # whatever sits level with the header/footer (a rule above the footer, a note beside the page
    # number) belongs to it; left in the body it would run past the page's content area
    for n in heights:
        own = [b for b in blocks if b["page"] == n]
        foot = [b["bbox"][1] for b in own if b["role"] == "footer"]
        head = [b["bbox"][3] for b in own if b["role"] == "header"]
        for b in own:
            if b["role"] != "body" or b["kind"] not in ("text", "rule", "crop") or b["id"] not in zone_of and b["kind"] != "rule":
                continue
            if any(mostly_inside(b["bbox"], bx, 0.8) for bx in boxes[n]):
                continue
            if foot and b["bbox"][1] >= min(foot) - 14 and b["bbox"][1] >= heights[n] * (1 - EDGE_ZONE):
                b["role"] = "footer"
            elif head and b["bbox"][3] <= max(head) + 14 and b["bbox"][3] <= heights[n] * EDGE_ZONE:
                b["role"] = "header"
    for b in blocks:
        if b["role"] in ("header", "footer"):
            W = widths[b["page"]]
            cx = (b["bbox"][0] + b["bbox"][2]) / 2
            b["slot"] = "left" if cx < W / 3 else "right" if cx > W * 2 / 3 else "center"
            if b["kind"] == "text":
                b["text"] = b["text"].replace("\n", " ")


def _sig(b):
    zone = round(b["bbox"][1] / 12)
    if b["kind"] == "text":
        return ("t", _norm(b["text"]), round(b["bbox"][0] / 10), zone)
    return ("c", tuple(round(v / 6) for v in b["bbox"]))


def _drop_crop_duplicates(blocks):
    seen = set()
    for b in list(blocks):
        if b["kind"] != "crop":
            continue
        k = (b["page"], tuple(round(v) for v in b["bbox"]))
        if k in seen:
            blocks.remove(b)
        seen.add(k)


def _base_style(texts) -> dict:
    if not texts:
        return {"font": "Noto Sans", "size": 10, "color": "#000000"}
    weight = Counter()
    for t in texts:
        weight[(t["style"]["font"], t["style"]["size"], t["style"]["color"])] += len(t["text"])
    (font, size, color), _ = weight.most_common(1)[0]
    return {"font": font, "size": size, "color": color}


def _margins(page, blocks) -> list[float]:
    """[top, right, bottom, left] in pt: the body content's extent, leaving room for header/footer."""
    W, H = page["width"], page["height"]
    body = [b["bbox"] for b in blocks if b["role"] == "body"]
    head = [b["bbox"] for b in blocks if b["role"] == "header"]
    foot = [b["bbox"] for b in blocks if b["role"] == "footer"]
    if body:
        top, left = min(b[1] for b in body), min(b[0] for b in body)
        bottom, right = H - max(b[3] for b in body), W - max(b[2] for b in body)
    else:
        top = bottom = H * 0.08
        left = right = W * 0.08
    # the bottom margin only decides where content breaks to a new page: keep it as small as the
    # footer allows, so text that renders a little taller than the original still fits
    bottom = min(bottom, 18.0)
    if head:  # a margin box needs room for its content
        top = max(top, max(b[3] for b in head) + 4, 24)
    if foot:
        bottom = max(bottom, H - min(b[1] for b in foot) + 4, 24)
    clamp = lambda v, hi: round(max(0.0, min(v, hi)), 1)  # noqa: E731
    return [clamp(top, H * 0.3), clamp(right, W * 0.3), clamp(bottom, H * 0.3), clamp(left, W * 0.3)]


def suggest_table(pdf_path: Path | str, page_number: int, bbox: list[float]) -> dict:
    """Columns for a region the user marked as a table, read from the original text inside it:
    the column edges are the x-gaps that no text crosses; labels come from the top row."""
    with pdfplumber.open(pdf_path) as pdf:
        if not 1 <= page_number <= len(pdf.pages):
            return {"columns": [], "rows": 0}
        page = pdf.pages[page_number - 1]
        ox, oy, W, H = page_view(page)
        segs, _ = text_segments(page, ox, oy)
    inside = [s for s in segs if mostly_inside(s["bbox"], bbox, 0.6)]
    if not inside:
        return {"columns": [], "rows": 0}
    spans = sorted((s["bbox"][0], s["bbox"][2]) for s in inside)
    cols: list[list[float]] = []
    for a, b in spans:
        if cols and a < cols[-1][1] + 2:
            cols[-1][1] = max(cols[-1][1], b)
        else:
            cols.append([a, b])
    rows = sorted({round(s["bbox"][1] / 3) for s in inside})
    top = min(s["bbox"][1] for s in inside)
    header = [s for s in inside if s["bbox"][1] < top + max(s["style"]["size"] for s in inside) * 0.8]
    out = []
    for i, (a, b) in enumerate(cols):
        right = cols[i + 1][0] if i + 1 < len(cols) else bbox[2]
        left = a if i else bbox[0]
        label = " ".join(s["text"] for s in sorted(header, key=lambda s: s["bbox"][0]) if a - 1 <= s["bbox"][0] <= b + 1)
        values = [s["text"] for s in inside if a - 1 <= s["bbox"][0] <= b + 1 and s not in header]
        numeric = values and sum(bool(re.fullmatch(r"[-+(]?[$€£¥₹]?\s?[\d,.]+%?\)?", v.strip())) for v in values) >= len(values) * 0.6
        out.append({"label": label, "path": re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_") or f"col{i + 1}",
                    "width": round(right - left, 1), "align": "right" if numeric else "left",
                    "format": "number" if numeric else "text"})
    return {"columns": out[:20], "rows": max(0, len(rows) - 1)}


def summarize(layout: dict) -> dict[str, Any]:
    kinds = Counter(b["kind"] for b in layout["blocks"])
    roles = Counter(b["role"] for b in layout["blocks"])
    return {"pages": len(layout["pages"]), "blocks": len(layout["blocks"]), "kinds": dict(kinds),
            "roles": dict(roles), "body_font": layout["base"]}


__all__ = ["auto_layout", "page_view", "page_tokens", "mostly_inside", "suggest_table", "summarize", "LAYOUT_VERSION"]
