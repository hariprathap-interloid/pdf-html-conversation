"""Generic PDF analysis: facts about ANY uploaded PDF, as JSON-ready dicts.

Nothing here knows a particular client. For every page it reports:
  size, rotation, crop box, whether there is a text layer, text lines (font, size, colour,
  weight), images, candidate boxes (filled rectangles, innermost first), and charts found
  inside those boxes, with the chart type and style read from the drawing itself:
    filled paths of one colour standing on a common baseline  -> bars
    stroked polylines with 3+ points that move up and down    -> lines
    both -> bar+line;  bars sharing x and stacked -> stacked;  2+ bar colours side by side -> grouped
For the document: fonts (subset prefix removed, mapped to an open family), an area-weighted
colour palette, and warnings (scanned/no text layer, rotation, ...).

Broken input never crashes: not-a-PDF, corrupt, encrypted and empty files raise AnalyzeError
with a clear message; page-level problems become warnings.
"""
from __future__ import annotations

import logging
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import pdfplumber
import pypdfium2 as pdfium

logging.getLogger("pdfminer").setLevel(logging.ERROR)

MAX_OBJECTS_PER_PAGE = 40_000  # beyond this, drawings are summarized, not analysed one by one


class AnalyzeError(Exception):
    """The file cannot be analysed at all (not a PDF, corrupt, password-protected ...)."""


# ------------------------------------------------------------------ colours
def to_hex(color: Any) -> str | None:
    """pdfplumber colour (gray / RGB / CMYK tuple, or pattern name) -> #RRGGBB, or None."""
    if color is None or isinstance(color, str):
        return None
    try:
        c = [float(x) for x in (color if isinstance(color, (list, tuple)) else [color])]
    except (TypeError, ValueError):
        return None
    if len(c) == 1:
        r = g = b = c[0]
    elif len(c) == 3:
        r, g, b = c
    elif len(c) == 4:
        k = c[3]
        r, g, b = ((1 - c[0]) * (1 - k), (1 - c[1]) * (1 - k), (1 - c[2]) * (1 - k))
    else:
        return None
    clamp = lambda v: max(0, min(255, round(v * 255)))  # noqa: E731
    return f"#{clamp(r):02X}{clamp(g):02X}{clamp(b):02X}"


# ------------------------------------------------------------------ fonts
_OPEN_FAMILIES = ("noto", "roboto", "inter", "open sans", "opensans", "lato", "source sans", "sourcesans",
                  "source serif", "source code", "dejavu", "liberation", "ibm plex", "ibmplex", "montserrat",
                  "poppins", "merriweather", "pt sans", "ptsans", "pt serif", "fira", "ubuntu", "nunito",
                  "raleway", "work sans", "worksans", "jetbrains", "carlito", "caladea", "arimo", "tinos",
                  "cousine", "gelasio", "eb garamond", "ebgaramond", "oswald", "manrope")
_FALLBACKS = [  # (pattern in the font name, closest open family)
    (r"helvetica|arial|nimbus ?sans|swiss", "Liberation Sans"),
    (r"times|nimbus ?rom|tiempos", "Liberation Serif"),
    (r"courier|nimbus ?mono", "Liberation Mono"),
    (r"calibri", "Carlito"), (r"cambria", "Caladea"), (r"georgia", "Gelasio"),
    (r"verdana|tahoma|segoe", "DejaVu Sans"), (r"garamond", "EB Garamond"),
    (r"consolas|menlo|monaco|mono|code", "Noto Sans Mono"),
    (r"serif|roman|book|minion|palatino|baskerville", "Noto Serif"),
]


def font_info(raw_name: str) -> dict:
    name = re.sub(r"^[A-Z]{6}\+", "", raw_name or "")
    low = name.lower().replace("-", " ").replace("_", " ")
    family = re.split(r"[-,]", name)[0]
    family = re.sub(r"(MT|PS|Std|Pro|LT)$", "", family)
    family = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", family).strip() or name
    weight = 700 if re.search(r"bold|black|heavy|semibold|demi", low) else 400
    style = "italic" if re.search(r"italic|oblique", low) else "normal"
    is_open = any(f in low.replace(" ", "") or f in low for f in _OPEN_FAMILIES)
    mapped = family if is_open else next((fb for pat, fb in _FALLBACKS if re.search(pat, low)), "Noto Sans")
    return {"name": name, "family": family, "open": is_open, "mapped_family": mapped,
            "weight": weight, "style": style}


# ------------------------------------------------------------------ geometry helpers
def _bbox(o) -> list[float]:
    return [round(o["x0"], 1), round(o["top"], 1), round(o["x1"], 1), round(o["bottom"], 1)]


def _inside(inner, outer, tol=1.0) -> bool:
    return (inner[0] >= outer[0] - tol and inner[1] >= outer[1] - tol
            and inner[2] <= outer[2] + tol and inner[3] <= outer[3] + tol)


def _closed(o) -> bool:
    pts = _pts(o)
    return len(pts) >= 4 and abs(pts[0][0] - pts[-1][0]) < 1.5 and abs(pts[0][1] - pts[-1][1]) < 1.5


def candidate_boxes(page) -> list[list[float]]:
    """Panels/cards: filled or stroked rectangles and closed paths (rounded cards are curves), big enough
    to hold content. Innermost kept, near-duplicates merged."""
    W, H = page.width, page.height
    boxes: list[list[float]] = []
    for o in page.rects + page.curves:
        is_box = o.get("object_type") == "rect" or _closed(o)
        if not is_box or not (o.get("fill") or o.get("stroke")):
            continue
        w, h = o["width"], o["height"]
        if w < 60 or h < 24 or (w > W * 0.97 and h > H * 0.97):
            continue
        b = _bbox(o)
        if any(all(abs(a - c) < 4 for a, c in zip(b, s)) for s in boxes):
            continue
        boxes.append(b)
    inner = [b for b in boxes if not any(o is not b and _inside(o, b) and o != b for o in boxes)]
    return sorted(inner, key=lambda b: (round(b[1]), b[0]))


def _pts(o) -> list[tuple[float, float]]:
    pts = o.get("pts") or []
    out = []
    for p in pts:
        if isinstance(p, dict):
            out.append((p.get("x", 0.0), p.get("y", 0.0)))
        else:
            out.append((float(p[0]), float(p[1])))
    return out


def _chain(objs, key, tol=1.5):
    """Group objects whose key values are within tol of their neighbour (sorted)."""
    groups, cur, last = [], [], None
    for o in sorted(objs, key=key):
        k = key(o)
        if cur and k - last > tol:
            groups.append(cur)
            cur = []
        cur.append(o)
        last = k
    if cur:
        groups.append(cur)
    return groups


def _clusters_2d(objs, gap: float) -> list[list]:
    """Connected components of boxes closer than `gap` (sweep over x, union-find)."""
    items = sorted(objs, key=lambda o: o["x0"])
    parent = list(range(len(items)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, a in enumerate(items):
        for j in range(i + 1, len(items)):
            b = items[j]
            if b["x0"] > a["x1"] + gap:
                break
            if b["top"] <= a["bottom"] + gap and a["top"] <= b["bottom"] + gap:
                parent[find(i)] = find(j)
    groups = defaultdict(list)
    for i, o in enumerate(items):
        groups[find(i)].append(o)
    return list(groups.values())


def _ratio(vals) -> float:
    lo = min(vals)
    return max(vals) / lo if lo > 0 else float("inf")


def _union(bbs):
    return [min(b[0] for b in bbs), min(b[1] for b in bbs), max(b[2] for b in bbs), max(b[3] for b in bbs)]


def _fill_color(o):
    return to_hex(o.get("non_stroking_color"))


def _bar_sets(fills, W):
    """Vertical bar sets: one colour, shared baseline, similar widths, different heights, no overlap.
    Horizontal: one colour, shared left edge, similar heights, different widths. Equal-size shapes
    (gallery cards, table cells, zebra rows, legend swatches) are not bars."""
    sets = []
    by_color = defaultdict(list)
    for o in fills:
        by_color[_fill_color(o)].append(o)
    for color, group in by_color.items():
        if not color:
            continue
        for base in _chain(group, key=lambda o: o["bottom"]):
            cand = [o for o in base if 4 <= o["width"] < W * 0.25 and o["height"] >= 3]
            if len(cand) >= 2 and _ratio([o["width"] for o in cand]) <= 1.3:
                cand.sort(key=lambda o: o["x0"])
                if all(b["x0"] >= a["x1"] - 0.5 for a, b in zip(cand, cand[1:])) and _regular([o["x0"] for o in cand]):
                    sets.append({"orient": "v", "color": color, "items": cand,
                                 "varied": _ratio([o["height"] for o in cand]) > 1.05})
        for left in _chain(group, key=lambda o: o["x0"]):
            cand = [o for o in left if 4 <= o["height"] < 60 and o["width"] >= 3]
            if len(cand) >= 2 and _ratio([o["height"] for o in cand]) <= 1.3:
                cand.sort(key=lambda o: o["top"])
                if all(b["top"] >= a["bottom"] - 0.5 for a, b in zip(cand, cand[1:])) and _regular([o["top"] for o in cand]):
                    sets.append({"orient": "h", "color": color, "items": cand,
                                 "varied": _ratio([o["width"] for o in cand]) > 1.05})
    return sets


def _regular(starts: list[float]) -> bool:
    """Categories sit at a constant pitch; a missing (null) category doubles one gap, so every gap
    must be close to a whole multiple of the smallest gap."""
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    if len(gaps) < 2:
        return True
    g0 = min(gaps)
    if g0 <= 0:
        return False
    return all(abs(g / g0 - round(g / g0)) <= 0.15 for g in gaps)


def _has_text_inside(items, chars) -> bool:
    """Panels, badges, table cells and captioned cards contain text; chart bars normally do not."""
    hits = 0
    for o in items:
        if any(o["x0"] - 0.5 <= c["x0"] and c["x1"] <= o["x1"] + 0.5 and o["top"] - 0.5 <= c["top"]
               and c["bottom"] <= o["bottom"] + 0.5 for c in chars):
            hits += 1
    return hits >= max(1, len(items) / 2)


def _axis_evidence(items, objs) -> bool:
    """Flat strokes (axis, gridlines) or rows of small pieces (dashed gridlines) across the bars."""
    x0 = min(o["x0"] for o in items)
    x1 = max(o["x1"] for o in items)
    top = min(o["top"] for o in items)
    bottom = max(o["bottom"] for o in items)
    span = x1 - x0
    for o in objs:
        if o.get("fill") and not (o["width"] <= 2 and o["height"] <= 2):
            continue
        if o["height"] < 1.2 and o["width"] > span * 0.6 and o["x0"] <= x0 + span * 0.3 \
                and o["x1"] >= x1 - span * 0.3 and top - 60 <= o["top"] <= bottom + 3:
            return True
    dots = [o for o in objs if o.get("fill") and o["width"] <= 2 and o["height"] <= 2
            and x0 - 5 <= o["x0"] <= x1 + 5 and top - 60 <= o["top"] <= bottom + 3]
    rows = Counter(round(o["top"]) for o in dots)
    return any(n >= 8 for n in rows.values())


def _stack_segments(bar_set, fills):
    """Shapes of other colours sitting exactly on the bars (stacked charts)."""
    segs = []
    for bar in bar_set["items"]:
        for o in fills:
            if _fill_color(o) == bar_set["color"]:
                continue
            if bar_set["orient"] == "v":
                if abs(o["bottom"] - bar["top"]) <= 1.0 and abs(o["x0"] - bar["x0"]) <= 1.0 and abs(o["x1"] - bar["x1"]) <= 1.0:
                    segs.append(o)
            elif abs(o["x0"] - bar["x1"]) <= 1.0 and abs(o["top"] - bar["top"]) <= 1.0 and abs(o["bottom"] - bar["bottom"]) <= 1.0:
                segs.append(o)
    return segs


def _line_series(objs, fills_small):
    """Stroked polylines running left to right that move up and down; and series drawn as many small
    filled pieces of one colour (dashes, dots, markers) that are not on flat rows (dashed gridlines)."""
    out, grid = [], Counter()
    for o in objs:
        if o.get("object_type") not in ("curve", "line") or not o.get("stroke", not o.get("fill")):
            continue
        pts = _pts(o)
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        if not pts:
            continue
        if max(ys) - min(ys) < 1 and max(xs) - min(xs) > 40:
            grid[to_hex(o.get("stroking_color"))] += 1
            continue
        if len(pts) < 3 or _closed(o) or max(xs) - min(xs) < 40 or max(ys) - min(ys) < 2:
            continue
        if sum(1 for a, b in zip(xs, xs[1:]) if b < a - 0.5) > len(xs) * 0.1:
            continue  # not left-to-right (borders, arrows, glyph-like shapes)
        dash = o.get("dash")
        out.append({"bbox": _bbox(o), "color": to_hex(o.get("stroking_color")),
                    "width": round(o["linewidth"], 2) if o.get("linewidth") else None,
                    "dashed": bool(dash and dash[0])})
    by_color = defaultdict(list)
    for o in fills_small:
        by_color[_fill_color(o)].append(o)
    for color, pcs in by_color.items():
        if not color or len(pcs) < 6:
            continue
        for run in _clusters_2d(pcs, gap=12):  # the dashes of one series are close together in x AND y
            if len(run) < 6:
                continue
            cy = [(o["top"] + o["bottom"]) / 2 for o in run]
            cx = [(o["x0"] + o["x1"]) / 2 for o in run]
            rows = Counter(round(y) for y in cy)
            if sum(n for _, n in rows.most_common(12) if n >= 4) >= len(run) * 0.8:
                grid[color] += len(rows)
                continue
            if max(cx) - min(cx) > 40 and max(cy) - min(cy) > 4:
                out.append({"bbox": _union([_bbox(o) for o in run]), "color": color, "width": None,
                            "dashed": True, "pieces": len(run)})
    return out, grid


def _touch(a, b, gap):
    return not (a[2] + gap < b[0] or b[2] + gap < a[0] or a[3] + gap < b[1] or b[3] + gap < a[1])


def detect_charts(page, objs, chars, boxes) -> list[dict]:
    """Find charts anywhere on the page (inside a card or not) and classify them."""
    W, H = float(page.width), float(page.height)
    fills = [o for o in objs if o.get("fill") and o["width"] > 1.5 and o["height"] > 1.5
             and o["width"] * o["height"] < W * H * 0.2]
    small = [o for o in objs if o.get("fill") and o["width"] <= 6 and o["height"] <= 6]
    bar_sets = [s for s in _bar_sets(fills, W)
                if not _has_text_inside(s["items"], chars) and (s["varied"] or _axis_evidence(s["items"], objs))]
    lines, grid_all = _line_series(objs, small)

    # hollow markers punch holes in the panel colour: drop line "series" in a panel's own colour
    panel_colors = {_fill_color(o) for o in objs if o.get("fill") and o["width"] > 60 and o["height"] > 24}
    lines = [ln for ln in lines if not (ln.get("pieces") and ln["color"] in panel_colors)]
    # a series drawn as a stroke plus same-coloured markers is one series
    strokes = [ln for ln in lines if not ln.get("pieces")]
    lines = strokes + [ln for ln in lines if ln.get("pieces") and not any(
        s["color"] == ln["color"] and _touch(s["bbox"], ln["bbox"], 4) for s in strokes)]

    parts = [{"kind": "bars", "set": s, "bbox": _union([_bbox(o) for o in s["items"]])} for s in bar_sets]
    parts += [{"kind": "line", "line": ln, "bbox": ln["bbox"]} for ln in lines]
    # connected components by proximity
    groups: list[list[dict]] = []
    def container_of(bb):
        inside = [b for b in boxes if _inside(bb, b, tol=2)]
        return min(inside, key=lambda b: (b[2] - b[0]) * (b[3] - b[1])) if inside else None

    for p in parts:
        p["container"] = container_of(p["bbox"])

    def related(p, q) -> bool:
        if p["container"] != q["container"]:
            return False  # parts in different cards are different charts
        if _touch(p["bbox"], q["bbox"], 6):
            return True
        # series of one chart share the category x positions even when they don't touch
        a, b = p["bbox"], q["bbox"]
        return (abs(a[0] - b[0]) <= 3 and abs(a[2] - b[2]) <= 3 and min(abs(a[1] - b[3]), abs(b[1] - a[3])) < 250)

    for p in parts:
        hits = [g for g in groups if any(related(p, q) for q in g)]
        merged = [p] + [q for g in hits for q in g]
        groups = [g for g in groups if g not in hits] + [merged]

    charts = []
    for g in groups:
        sets = [p["set"] for p in g if p["kind"] == "bars"]
        lns = [p["line"] for p in g if p["kind"] == "line"]
        vsets = [s for s in sets if s["orient"] == "v"]
        hsets = [s for s in sets if s["orient"] == "h"]
        stacked = any(_stack_segments(s, fills) for s in sets)
        if not sets and len(lns) == 1 and lns[0]["bbox"][2] - lns[0]["bbox"][0] < 80:
            continue  # a lone short squiggle is decoration, not a chart
        if hsets and not vsets:
            ctype = "hbar"
        elif vsets and lns:
            ctype = "bar+line"
        elif vsets:
            ctype = "stacked-bar" if stacked else ("grouped-bar" if len({s["color"] for s in vsets}) > 1 else "bar")
        else:
            ctype = "line"
        bbox = _union([p["bbox"] for p in g])
        bar_colors = list(dict.fromkeys(s["color"] for s in sets))
        if stacked:
            for s in sets:
                bar_colors += [c for c in dict.fromkeys(_fill_color(o) for o in _stack_segments(s, fills)) if c not in bar_colors]
        area = [bbox[0] - 45, bbox[1] - 6, bbox[2] + 45, bbox[3] + 22]
        labels = [c for c in chars if area[0] <= c["x0"] and c["x1"] <= area[2] and area[1] <= c["top"] and c["bottom"] <= area[3]]
        smallest = min((c["size"] for c in labels), default=0)
        small_labels = [c for c in labels if c["size"] <= smallest + 1.5]
        grid_here = Counter()
        for o in objs:
            if not o.get("fill") and o["height"] < 1 and o["width"] > 40 and _touch(_bbox(o), bbox, 2):
                grid_here[to_hex(o.get("stroking_color"))] += 1
        container = next((b for b in boxes if _inside(bbox, b, tol=2)), None)
        widths = sorted(round(o["width"] if s["orient"] == "v" else o["height"], 1) for s in sets for o in s["items"])
        lf = Counter(font_info(c["fontname"])["mapped_family"] for c in small_labels).most_common(1)
        charts.append({
            "type": ctype, "bbox": [round(v, 1) for v in bbox], "box": container,
            "bars": sum(len(s["items"]) for s in sets), "lines": len(lns),
            "style": {
                "bar_colors": bar_colors,
                "bar_width": widths[len(widths) // 2] if widths else None,
                "line_styles": [{k: ln[k] for k in ("color", "width", "dashed")} for ln in lns][:8],
                "grid_color": (grid_here or grid_all).most_common(1)[0][0] if (grid_here or grid_all) else None,
                "label_font": lf[0][0] if lf else None,
                "label_size": round(smallest, 1) or None,
                "label_color": Counter(to_hex(c.get("non_stroking_color")) for c in small_labels).most_common(1)[0][0]
                if small_labels else None,
            },
        })
    return sorted(charts, key=lambda c: (round(c["bbox"][1] / 20), c["bbox"][0]))


def pixel_palette(raw: bytes, indexes: list[int], max_pages: int = 8, scale: float = 0.3) -> Counter:
    """Colours as they look on the rendered page (transparency, shadows and images included),
    weighted by pixel area; near-identical colours are merged."""
    from PIL import Image
    counts: Counter = Counter()
    doc = pdfium.PdfDocument(raw)
    try:
        for i in indexes[:max_pages]:
            im = doc[i].render(scale=scale).to_pil().convert("RGB")
            q = im.quantize(colors=24, method=Image.Quantize.MEDIANCUT)
            pal = q.getpalette() or []
            for n, idx in q.getcolors() or []:
                r, g, b = pal[idx * 3:idx * 3 + 3]
                counts[(r, g, b)] += n
    finally:
        doc.close()
    merged: list[list] = []  # [rgb, count]
    for rgb, n in counts.most_common():
        for m in merged:
            if sum((a - c) ** 2 for a, c in zip(rgb, m[0])) < 24 ** 2:
                m[1] += n
                break
        else:
            merged.append([rgb, n])
    return Counter({f"#{r:02X}{g:02X}{b:02X}": n for (r, g, b), n in merged})


# ------------------------------------------------------------------ main
def _open_checked(path: Path) -> bytes:
    try:
        raw = path.read_bytes()
    except OSError as e:
        raise AnalyzeError(f"cannot read file: {e.strerror or e}") from None
    if not raw:
        raise AnalyzeError("the file is empty")
    if b"%PDF-" not in raw[:1024]:
        raise AnalyzeError("not a PDF file (no %PDF header)")
    try:
        doc = pdfium.PdfDocument(raw)
    except pdfium.PdfiumError as e:
        msg = str(e)
        if "password" in msg.lower():
            raise AnalyzeError("the PDF is password-protected; ask for an unlocked copy") from None
        raise AnalyzeError(f"the PDF is damaged and cannot be opened ({msg})") from None
    n = len(doc)
    doc.close()
    if n == 0:
        raise AnalyzeError("the PDF has no pages")
    return raw


def _page_range(spec: str | None, n: int) -> list[int]:
    if not spec:
        return list(range(n))
    out: list[int] = []
    for part in spec.split(","):
        a, _, b = part.strip().partition("-")
        lo, hi = int(a), int(b or a)
        out += [i - 1 for i in range(lo, hi + 1) if 1 <= i <= n]
    return sorted(set(out))


def analyze_pdf(path: Path | str, pages: str | None = None, max_lines: int = 400) -> dict:
    path = Path(path)
    raw = _open_checked(path)
    warnings: list[str] = []
    fonts: dict[str, dict] = {}
    palette = Counter()
    out_pages = []
    try:
        pdf = pdfplumber.open(path)
    except Exception as e:  # noqa: BLE001 - pdfminer raises many types on bad files
        raise AnalyzeError(f"the PDF could not be parsed ({type(e).__name__})") from None
    with pdf:
        meta = {k: str(v)[:200] for k, v in (pdf.metadata or {}).items() if isinstance(v, (str, int, float))}
        n = len(pdf.pages)
        for i in _page_range(pages, n):
            try:
                out_pages.append(_analyze_page(pdf.pages[i], i + 1, fonts, palette, warnings, max_lines))
            except Exception as e:  # noqa: BLE001 - one bad page must not stop the rest
                warnings.append(f"page {i + 1}: could not be analysed ({type(e).__name__}: {str(e)[:120]})")
                out_pages.append({"number": i + 1, "error": f"{type(e).__name__}"})
    text_pages = sum(1 for p in out_pages if p.get("has_text"))
    if out_pages and text_pages == 0:
        warnings.append("no page has a text layer: this looks like a scanned PDF; text needs OCR first")
    elif text_pages < len(out_pages):
        warnings.append(f"{len(out_pages) - text_pages} of {len(out_pages)} pages have no text layer (scanned?)")
    palette.update(pixel_palette(raw, [p["number"] - 1 for p in out_pages if "error" not in p]))
    total_area = sum(palette.values()) or 1
    return {
        "file": {"name": path.name, "bytes": len(raw), "pages": n, "metadata": meta},
        "pages": out_pages,
        "fonts": sorted(fonts.values(), key=lambda f: -f["chars"]),
        "palette": [{"color": c, "share": round(a / total_area, 4)} for c, a in palette.most_common(16)],
        "warnings": warnings,
    }


def _analyze_page(page, number: int, fonts: dict, palette: Counter, warnings: list, max_lines: int) -> dict:
    W, H = float(page.width), float(page.height)
    rotation = int(page.rotation or 0) % 360
    if rotation:
        warnings.append(f"page {number} is rotated {rotation}°; coordinates are in the unrotated page space")
    mb = [round(float(v), 1) for v in page.mediabox] if page.mediabox else None
    cb = [round(float(v), 1) for v in page.cropbox] if getattr(page, "cropbox", None) else mb
    if mb and cb and mb != cb:
        warnings.append(f"page {number} has a crop box different from its media box")

    chars = page.chars
    for c in chars:
        f = fonts.setdefault(c["fontname"], {**font_info(c["fontname"]), "chars": 0, "sizes": Counter()})
        f["chars"] += 1
        f["sizes"][round(c["size"], 1)] += 1
    for f in fonts.values():
        if isinstance(f.get("sizes"), Counter):
            f["common_sizes"] = [s for s, _ in f["sizes"].most_common(4)]
    lines = []
    try:
        raw_lines = page.extract_text_lines(return_chars=True)
    except Exception:  # noqa: BLE001
        raw_lines = []
    for ln in raw_lines[:max_lines]:
        cs = ln.get("chars") or []
        if not cs:
            continue
        top_font = Counter(c["fontname"] for c in cs).most_common(1)[0][0]
        fi = font_info(top_font)
        lines.append({
            "text": ln["text"][:300],
            "bbox": _bbox(ln),
            "font": fi["mapped_family"], "source_font": fi["name"], "weight": fi["weight"], "style": fi["style"],
            "size": round(Counter(round(c["size"], 1) for c in cs).most_common(1)[0][0], 1),
            "color": Counter(to_hex(c.get("non_stroking_color")) for c in cs).most_common(1)[0][0],
        })
    if len(raw_lines) > max_lines:
        warnings.append(f"page {number}: {len(raw_lines)} text lines, only the first {max_lines} listed")

    objs = page.rects + page.curves + page.lines
    images = [{"bbox": _bbox(im), "src_size": list(im.get("srcsize") or [])} for im in page.images]
    if len(objs) > MAX_OBJECTS_PER_PAGE:
        warnings.append(f"page {number}: {len(objs)} drawing objects; chart detection skipped")
        boxes, charts_found = candidate_boxes(page), []
    else:
        boxes = candidate_boxes(page)
        charts_found = detect_charts(page, objs, chars, boxes)
    full_page_image = any(im["bbox"][2] - im["bbox"][0] > W * 0.8 and im["bbox"][3] - im["bbox"][1] > H * 0.8
                          for im in images)
    return {
        "number": number, "width": round(W, 1), "height": round(H, 1), "rotation": rotation,
        "mediabox": mb, "cropbox": cb,
        "has_text": bool(chars), "scanned": not chars and full_page_image,
        "text_lines": lines, "images": images, "boxes": boxes, "charts": charts_found,
        "counts": {"chars": len(chars), "rects": len(page.rects), "curves": len(page.curves),
                   "lines": len(page.lines), "images": len(images)},
    }


def finalize_fonts(facts: dict) -> dict:
    for f in facts.get("fonts", []):
        f.pop("sizes", None)
    return facts


_analyze_pdf = analyze_pdf


def analyze_pdf(path: Path | str, pages: str | None = None, max_lines: int = 400) -> dict:  # noqa: F811
    """Public entry: analysis with JSON-safe output."""
    return finalize_fonts(_analyze_pdf(path, pages, max_lines))
