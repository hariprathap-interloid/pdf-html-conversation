"""layout.json (the editor's model) -> template.html (the template contract in docs/template-spec.md).

Deterministic: the same layout always gives the same HTML. The layout keeps every block's box on its
source page; the HTML must *flow* (tables and galleries grow onto new pages) yet look like the original.
So each source page becomes a <section>, and its blocks are placed by recursive XY-cut:

    cut by y into bands (blocks whose vertical extents overlap)
      a band with one column  -> its blocks, stacked (recursing)
      a band with 2+ columns  -> a CSS grid, one track per column at the column's x position,
                                 each column laid out recursively (so a growing table on the right
                                 leaves the left column alone)
      blocks that overlap in both x and y -> one grid cell, layered (like absolute positioning, but in flow)

Offsets become margins in pt. Only pictures and charts get a fixed height; text keeps its natural
height so a different font never clips it. Boxes hold the blocks inside them. Pictures, charts,
tables and galleries *absorb* blocks inside them (the text of a chart drawn in the PDF is part of the
chart). Header/footer blocks become data-region margin boxes; when every page has the same ones they
are emitted once, otherwise per named page.
"""
from __future__ import annotations

import html
import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import paths

KINDS = ("text", "field", "image", "crop", "chart", "table", "cards", "box", "rule")
ROLES = ("body", "header", "footer", "hidden")
ABSORBERS = ("crop", "image", "chart", "table", "cards")
FORMATS = ("text", "number", "currency", "percent", "date")
FONTS_DIR = Path(__file__).parent / "fonts"
_TOKEN = re.compile(r"\{(page|pages)(?::(2))?\}")
_SAFE_COLOR = re.compile(r"^#[0-9A-Fa-f]{3,8}$|^[a-zA-Z]{3,20}$")


class LayoutError(ValueError):
    """The layout itself is unusable (not the data)."""


@dataclass
class CodegenResult:
    html: str
    warnings: list[str] = field(default_factory=list)
    fonts: list[Path] = field(default_factory=list)


# ------------------------------------------------------------------ small helpers
def _pt(v) -> str:
    return f"{round(float(v), 2):g}pt"


def _color(c) -> str | None:
    return c if isinstance(c, str) and _SAFE_COLOR.match(c) else None


def _attr(v) -> str:
    return html.escape(str(v), quote=True)


def _font_files() -> dict[str, list[tuple[int, str, Path]]]:
    """Shipped open fonts by family: {family: [(weight, style, path)]}."""
    from fontTools.ttLib import TTFont

    out: dict[str, list] = defaultdict(list)
    for p in sorted(FONTS_DIR.glob("*.[ot]tf")):
        try:
            with TTFont(p, lazy=True) as tt:
                fam = tt["name"].getBestFamilyName()
                sub = (tt["name"].getBestSubFamilyName() or "").lower()
                w = tt["OS/2"].usWeightClass if "OS/2" in tt else (700 if "bold" in sub else 400)
        except Exception:  # noqa: BLE001
            continue
        out[fam].append((700 if w >= 600 else 400, "italic" if "italic" in sub else "normal", p))
    return out


def _generic(font: str) -> str:
    low = font.lower()
    return "monospace" if "mono" in low or "code" in low else "serif" if "serif" in low and "sans" not in low else "sans-serif"


# Open families and the common system fonts with the same metrics (same widths -> same line breaks).
METRIC_TWINS = {"Liberation Sans": ["Arial", "Helvetica"], "Liberation Serif": ["Times New Roman", "Times"],
                "Liberation Mono": ["Courier New", "Courier"], "Arimo": ["Arial"], "Tinos": ["Times New Roman"],
                "Cousine": ["Courier New"], "Carlito": ["Calibri"], "Caladea": ["Cambria"]}


def font_stack(font: str | None, shipped: dict) -> str:
    font = re.sub(r"[\"';{}<>\\]", "", font or "")[:60] or "Noto Sans"
    fallback = "Noto Sans Mono" if _generic(font) == "monospace" else "Noto Sans"
    parts = [f"'{font}'"] + [f"'{t}'" for t in METRIC_TWINS.get(font, [])]
    parts += [f"'{fallback}'"] if fallback != font and fallback in shipped else []
    return ", ".join(parts + [_generic(font)])


def text_css(st: dict, shipped: dict, base: dict | None = None) -> str:
    st = st or {}
    base = base or {}
    out = []
    if st.get("font") and st.get("font") != base.get("font"):
        out.append(f"font-family: {font_stack(st['font'], shipped)}")
    if st.get("size") and st.get("size") != base.get("size"):
        out.append(f"font-size: {_pt(max(3, min(200, float(st['size']))))}")
    if int(st.get("weight") or 400) >= 600:
        out.append("font-weight: 700")
    if st.get("italic"):
        out.append("font-style: italic")
    if _color(st.get("color")) and st.get("color") != base.get("color"):
        out.append(f"color: {st['color']}")
    if st.get("align") in ("left", "right", "center", "justify"):
        out.append(f"text-align: {st['align']}")
    if st.get("uppercase"):
        out.append("text-transform: uppercase")
    if st.get("letter_spacing"):
        out.append(f"letter-spacing: {_pt(st['letter_spacing'])}")
    return "; ".join(out)


def box_css(st: dict) -> str:
    st = st or {}
    out = []
    if _color(st.get("bg")):
        out.append(f"background: {st['bg']}")
    if _color(st.get("border_color")) and float(st.get("border_width") or 0) > 0:
        out.append(f"border: {_pt(st['border_width'])} solid {st['border_color']}")
    if float(st.get("radius") or 0) > 0:
        out.append(f"border-radius: {_pt(st['radius'])}")
    return "; ".join(out)


def check_path(p, what, warnings, bid) -> str | None:
    if not isinstance(p, str) or not p.strip():
        warnings.append(f"{bid}: {what} has no data path yet")
        return None
    try:
        paths.parse(p.strip())
    except paths.PathError as e:
        warnings.append(f"{bid}: {what} path {p!r} is invalid ({e})")
        return None
    return p.strip()


# ------------------------------------------------------------------ validation
def normalize(layout: dict) -> dict:
    """Check the shape of a layout coming from the editor; raises LayoutError with a clear message."""
    if not isinstance(layout, dict) or not isinstance(layout.get("pages"), list) or not layout["pages"]:
        raise LayoutError("layout needs a non-empty 'pages' list")
    if not isinstance(layout.get("blocks"), list):
        raise LayoutError("layout needs a 'blocks' list")
    numbers = set()
    for p in layout["pages"]:
        try:
            p["number"] = int(p["number"])
            p["width"], p["height"] = float(p["width"]), float(p["height"])
        except (KeyError, TypeError, ValueError):
            raise LayoutError("every page needs number, width and height") from None
        if not (50 <= p["width"] <= 5000 and 50 <= p["height"] <= 5000):
            raise LayoutError(f"page {p['number']}: size out of range")
        numbers.add(p["number"])
    ids = set()
    for b in layout["blocks"]:
        if not isinstance(b, dict) or b.get("kind") not in KINDS:
            raise LayoutError(f"block {b.get('id') if isinstance(b, dict) else b!r}: kind must be one of {', '.join(KINDS)}")
        if b.get("role", "body") not in ROLES:
            raise LayoutError(f"block {b.get('id')}: role must be one of {', '.join(ROLES)}")
        b.setdefault("role", "body")
        if not isinstance(b.get("id"), str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", b["id"]) or b["id"] in ids:
            raise LayoutError(f"block id {b.get('id')!r} must be unique, letters/digits/-/_")
        ids.add(b["id"])
        if b.get("page") not in numbers:
            raise LayoutError(f"block {b['id']}: page {b.get('page')!r} does not exist")
        try:
            bb = [float(v) for v in b["bbox"]]
        except (KeyError, TypeError, ValueError):
            raise LayoutError(f"block {b['id']}: bbox must be [x0, y0, x1, y1]") from None
        if len(bb) != 4 or bb[2] <= bb[0] or bb[3] <= bb[1]:
            raise LayoutError(f"block {b['id']}: bbox must be [x0, y0, x1, y1] with x1 > x0 and y1 > y0")
        b["bbox"] = bb
    return layout


# ------------------------------------------------------------------ geometry
def _inside(inner, outer, share=0.7) -> bool:
    ov = max(0.0, min(inner[2], outer[2]) - max(inner[0], outer[0])) * max(0.0, min(inner[3], outer[3]) - max(inner[1], outer[1]))
    a = (inner[2] - inner[0]) * (inner[3] - inner[1])
    return a > 0 and ov / a >= share


def _bands(blocks, tol=1.0):
    """Rows of blocks that overlap vertically. Items that start on the same line always share a row, even
    when they are thinner than the overlap tolerance (the segments of one table rule, 1pt tall, would
    otherwise each become a row of their own and stack: +3pt per table line)."""
    bands: list[list[dict]] = []
    bottom = top = None
    for b in sorted(blocks, key=lambda b: (b["bbox"][1], b["bbox"][0])):
        if bands and (b["bbox"][1] < bottom - tol or b["bbox"][1] <= top + 0.5):
            bands[-1].append(b)
            bottom = max(bottom, b["bbox"][3])
        else:
            bands.append([b])
            bottom, top = b["bbox"][3], b["bbox"][1]
    return bands


def _columns(blocks, tol=0.5):
    cols: list[list[dict]] = []
    right = None
    for b in sorted(blocks, key=lambda b: b["bbox"][0]):
        if cols and b["bbox"][0] < right - tol:
            cols[-1].append(b)
            right = max(right, b["bbox"][2])
        else:
            cols.append([b])
            right = b["bbox"][2]
    return cols


def _ext(blocks):
    return [min(b["bbox"][0] for b in blocks), min(b["bbox"][1] for b in blocks),
            max(b["bbox"][2] for b in blocks), max(b["bbox"][3] for b in blocks)]


# ------------------------------------------------------------------ generator
class _Gen:
    def __init__(self, layout: dict, crop_src: Callable[[dict], str | None]):
        self.L = layout
        self.crop_src = crop_src
        self.warnings: list[str] = []
        self.shipped = _font_files()
        self.base = layout.get("base") or {}
        self.used_fonts: set[str] = set()

    # ---- blocks
    def block(self, b: dict, frame_x0: float, width: float | None = None) -> str:
        x0, y0, x1, y1 = b["bbox"]
        w = width if width is not None else x1 - x0
        geo = f"margin-left: {_pt(max(0.0, x0 - frame_x0))}; width: {_pt(w)}"
        st = b.get("style") or {}
        if st.get("font"):
            self.used_fonts.add(st["font"])
        kind = b["kind"]
        tag_id = f' id="{_attr(b["anchor"])}"' if b.get("anchor") and re.fullmatch(r"[A-Za-z][\w-]{0,40}", str(b["anchor"])) else ""
        if kind == "text":
            text = str(b.get("text") or "")
            if _TOKEN.search(text):
                self.warnings.append(f"{b['id']}: page numbers print only in headers and footers; set its role to header or footer")
                text = _TOKEN.sub("", text)
            lines = text.split("\n")
            body = "<br>".join(html.escape(line) for line in lines)
            return (f'<div class="b b-text b-static"{tag_id}{self.baseline_attr(b)} style="{self.text_geo(b, frame_x0, len(lines))}; '
                    f'{text_css(st, self.shipped, self.base)}">{body}</div>')
        if kind == "field":
            return (f'<div class="b b-text"{tag_id}{self.baseline_attr(b)} style="{self.text_geo(b, frame_x0, 1)}; '
                    f'{text_css(st, self.shipped, self.base)}">{self.field_html(b)}</div>')
        if kind == "rule":
            col = _color(st.get("color")) or "#000000"
            t = max(0.25, float(st.get("thickness") or 1))
            # A rule must take exactly its measured height in the flow. A stroked line has a zero-height
            # bbox, and its thickness is drawn around it; a 1pt border per line would push everything
            # below down by 1pt, adding up over a ruled table or a form.
            bh = max(0.0, y1 - y0)
            off = max(0.0, (t - bh) / 2)
            return (f'<div class="b b-rule" style="{geo}; height: 0; border-top: {_pt(t)} solid {col}; '
                    f'margin-top: {_pt(-off)}; margin-bottom: {_pt(bh - t + off)}"></div>')
        h = f"height: {_pt(y1 - y0)}"
        if kind == "crop":
            src = self.crop_src(b)
            if not src:
                self.warnings.append(f"{b['id']}: picture could not be cut from the original")
                return f'<div class="b" style="{geo}; {h}"></div>'
            return f'<img class="b b-pic"{tag_id} src="{_attr(src)}" alt="" style="{geo}; {h}">'
        if kind == "image":
            cfg = b.get("image") or {}
            p = check_path(cfg.get("path"), "image", self.warnings, b["id"])
            if not p:
                return f'<div class="b b-unmapped" style="{geo}; {h}"></div>'
            fit = cfg.get("fit") if cfg.get("fit") in ("contain", "cover") else "contain"
            return (f'<img class="b b-pic"{tag_id} data-image="{_attr(p)}" data-fit="{fit}" '
                    f'data-max-px="{int((x1 - x0) * 3)}" alt="" style="{geo}; {h}">')
        if kind == "chart":
            return self.chart_html(b, geo, h, tag_id)
        if kind == "table":
            return self.table_html(b, geo, tag_id)
        if kind == "cards":
            return self.cards_html(b, geo, tag_id)
        if kind == "box":
            kids = b.get("_children") or []
            # children are laid out from the content box, which starts inside the border
            bw = float(st.get("border_width") or 0) if st.get("border_color") else 0.0
            inner = self.stack(kids, x0 + bw, y0 + bw, x1 - bw) if kids else ""
            return (f'<div class="b b-box"{tag_id} style="{geo}; min-height: {_pt(y1 - y0)}; {box_css(st)}">'
                    f'{inner}</div>')
        raise AssertionError(kind)

    def text_geo(self, b, frame_x0: float, nlines: int) -> str:
        """Text keeps the original line pitch (so pages don't grow because the browser's default
        line-height differs) and a little extra width (a substitute font may run wider)."""
        x0, y0, x1, y1 = b["bbox"]
        st = b.get("style") or {}
        size = float(st.get("size") or self.base.get("size") or 10)
        pitch = max(size * 0.95, min(size * 2.5, (y1 - y0) / max(1, nlines)))
        return (f"margin-left: {_pt(max(0.0, x0 - frame_x0))}; width: {_pt((x1 - x0) * 1.04 + 1)}; "
                f"line-height: {_pt(pitch)}")

    @staticmethod
    def baseline_attr(b) -> str:
        """The PDF's first baseline, in pt below the top of the page. editor.baselines measures where the
        browser really puts it (fonts round their metrics to pixels, borders and margins add up) and
        moves the glyphs there."""
        bl = b.get("baseline")
        return f' data-bl="{float(b["bbox"][1]) + float(bl):.2f}"' if isinstance(bl, (int, float)) else ""

    def field_html(self, b) -> str:
        f = b.get("field") or {}
        p = check_path(f.get("path"), "field", self.warnings, b["id"])
        pre = html.escape(str(f.get("prefix") or ""))
        suf = html.escape(str(f.get("suffix") or ""))
        if not p:
            return pre + html.escape(str(f.get("placeholder") or b.get("text") or "")) + suf
        attrs = [f'data-field="{_attr(p)}"']
        fmt = f.get("format") if f.get("format") in FORMATS else "text"
        if fmt != "text":
            attrs.append(f'data-format="{fmt}"')
        if f.get("decimals") not in (None, ""):
            try:
                attrs.append(f'data-decimals="{max(0, min(10, int(f["decimals"])))}"')
            except (TypeError, ValueError):
                self.warnings.append(f"{b['id']}: decimals must be a whole number")
        for key, attr in (("currency", "data-currency"), ("date_format", "data-date-format"), ("empty", "data-empty")):
            if f.get(key):
                attrs.append(f'{attr}="{_attr(f[key])}"')
        if f.get("currency_field") and check_path(f["currency_field"], "currency field", self.warnings, b["id"]):
            attrs.append(f'data-currency-field="{_attr(f["currency_field"])}"')
        if f.get("percent_scale") in ("fraction", "whole"):
            attrs.append(f'data-percent-scale="{f["percent_scale"]}"')
        if f.get("compact"):
            attrs.append('data-compact="true"')
        if f.get("optional"):
            attrs.append("data-optional")
        return f'{pre}<span {" ".join(attrs)}></span>{suf}'

    def chart_html(self, b, geo, h, tag_id) -> str:
        cfg = dict(b.get("chart") or {})
        x0, y0, x1, y1 = b["bbox"]
        ok = isinstance(cfg.get("series"), list) and cfg["series"] and isinstance(cfg.get("data"), dict)
        if ok:
            for s in cfg["series"]:
                key = "field" if cfg["data"].get("rows") else "path"
                if not isinstance(s, dict) or not check_path(s.get(key), f"chart series {key}", self.warnings, b["id"]):
                    ok = False
            cat = cfg["data"].get("category")
            if cfg["data"].get("rows"):
                ok = ok and bool(check_path(cfg["data"]["rows"], "chart rows", self.warnings, b["id"])) and bool(cat)
            else:
                ok = ok and bool(check_path(cat, "chart categories", self.warnings, b["id"]))
        if not ok:
            self.warnings.append(f"{b['id']}: chart is not mapped yet (needs categories and at least one series)")
            return f'<div class="b b-unmapped"{tag_id} style="{geo}; {h}"></div>'
        cfg["width"], cfg["height"] = round((x1 - x0) * 4 / 3), round((y1 - y0) * 4 / 3)
        if not cfg.get("type"):
            cfg["type"] = "bar"
        data = html.escape(json.dumps(cfg, ensure_ascii=False), quote=True)
        return f'<div class="b b-chart"{tag_id} data-chart="{data}" style="{geo}; {h}"></div>'

    def table_html(self, b, geo, tag_id) -> str:
        t = b.get("table") or {}
        st = b.get("style") or {}
        p = check_path(t.get("path"), "table rows", self.warnings, b["id"])
        cols = [c for c in (t.get("columns") or []) if isinstance(c, dict)]
        if not cols:
            self.warnings.append(f"{b['id']}: table has no columns yet")
        total = sum(float(c.get("width") or 0) for c in cols) or 0
        colgroup = "".join(f'<col style="width: {round(float(c.get("width") or 0) / total * 100, 2)}%">' if total else "<col>"
                           for c in cols)
        hcss = "; ".join(x for x in (
            f"background: {st['header_bg']}" if _color(st.get("header_bg")) else "",
            f"color: {st['header_color']}" if _color(st.get("header_color")) else "") if x)
        head = "".join(f'<th style="text-align: {c.get("align") if c.get("align") in ("left", "right", "center") else "left"}; {hcss}">'
                       f'{html.escape(str(c.get("label") or ""))}</th>' for c in cols)
        cells = []
        for c in cols:
            fake = {"id": b["id"], "field": {**c, "path": c.get("path")}}
            al = c.get("align") if c.get("align") in ("left", "right", "center") else "left"
            cells.append(f'<td style="text-align: {al}">{self.field_html(fake)}</td>')
        zebra = f'<style>#{b["id"]} tbody tr:nth-child(even) td {{ background: {st["zebra"]}; }}</style>' if _color(st.get("zebra")) else ""
        rule = _color(st.get("rule_color")) or "#D0D4D8"
        tcss = text_css(st, self.shipped, self.base)
        empty = f' data-empty="{_attr(t["empty"])}"' if t.get("empty") else ""
        body = (f'<tbody data-repeat="{_attr(p)}"{empty}><tr>{"".join(cells)}</tr></tbody>' if p and cols
                else f'<tbody><tr>{"".join("<td></td>" for _ in cols)}</tr></tbody>')
        return (f'{zebra}<table class="b b-table" id="{_attr(b["id"])}" style="{geo}; {tcss}; --rule: {rule}">'
                f'<colgroup>{colgroup}</colgroup><thead><tr>{head}</tr></thead>{body}</table>')

    def cards_html(self, b, geo, tag_id) -> str:
        c = b.get("cards") or {}
        st = b.get("style") or {}
        p = check_path(c.get("path"), "gallery items", self.warnings, b["id"])
        try:
            ncol = max(1, min(8, int(c.get("columns") or 3)))
            img_h = max(10.0, min(800.0, float(c.get("image_height") or 120)))
        except (TypeError, ValueError):
            ncol, img_h = 3, 120.0
        if not p:
            return f'<div class="b b-unmapped"{tag_id} style="{geo}; height: {_pt(b["bbox"][3] - b["bbox"][1])}"></div>'
        img = ""
        if c.get("image_path") and check_path(c["image_path"], "card image", self.warnings, b["id"]):
            fit = c.get("fit") if c.get("fit") in ("contain", "cover") else "cover"
            img = (f'<img data-image="{_attr(c["image_path"])}" data-fit="{fit}" alt="" '
                   f'style="width: 100%; height: {_pt(img_h)}; display: block">')
        label = ""
        if c.get("label_path") and check_path(c["label_path"], "card label", self.warnings, b["id"]):
            label = f'<figcaption data-field="{_attr(c["label_path"])}" style="{text_css(st, self.shipped, self.base)}"></figcaption>'
        gap = _pt(c.get("gap") or 8)
        card_css = box_css({"bg": st.get("card_bg"), "border_color": st.get("card_border"), "border_width": 0.75 if st.get("card_border") else 0})
        empty = f' data-empty="{_attr(c["empty"])}"' if c.get("empty") else ""
        return (f'<div class="b b-cards"{tag_id} data-repeat="{_attr(p)}"{empty} style="{geo}; display: grid; '
                f'grid-template-columns: repeat({ncol}, minmax(0, 1fr)); gap: {gap}">'
                f'<figure class="b-card" style="{card_css}">{img}{label}</figure></div>')

    # ---- layout
    def stack(self, blocks: list[dict], frame_x0: float, frame_y0: float, frame_x1: float) -> str:
        """Blocks in a frame, top to bottom (recursive XY-cut)."""
        out, cursor = [], frame_y0
        for band in _bands(blocks):
            ext = _ext(band)
            gap = max(0.0, ext[1] - cursor)
            cols = _columns(band)
            if len(band) == 1:
                html_ = self.block(band[0], frame_x0)
                out.append(f'<div class="band" style="margin-top: {_pt(gap)}">{html_}</div>')
            elif len(cols) > 1:
                tracks, cells, cur = [], [], frame_x0
                for col in cols:
                    ce = _ext(col)
                    if ce[0] > cur + 0.01:
                        tracks.append(_pt(ce[0] - cur))
                    tracks.append(f"minmax(0, {_pt(ce[2] - ce[0])})")
                    inner = self.stack(col, ce[0], ext[1], ce[2])
                    cells.append(f'<div class="col" style="grid-column: {len(tracks)}">{inner}</div>')
                    cur = ce[2]
                out.append(f'<div class="band grid" style="margin-top: {_pt(gap)}; grid-template-columns: '
                           f'{" ".join(tracks)}">{"".join(cells)}</div>')
            else:  # overlapping in x and y: layer them in one grid cell, offsets as margins
                layers = []
                for b in sorted(band, key=lambda b: (b["bbox"][1], b["bbox"][0])):
                    layers.append(f'<div class="layer" style="margin-top: {_pt(b["bbox"][1] - ext[1])}">'
                                  f'{self.block(b, frame_x0)}</div>')
                out.append(f'<div class="band layered" style="margin-top: {_pt(gap)}">{"".join(layers)}</div>')
            cursor = max(cursor, ext[3])
        return "".join(out)

    def nest(self, blocks: list[dict]) -> list[dict]:
        """Drop blocks absorbed by pictures/charts/tables; put blocks inside boxes. Returns top level."""
        for b in blocks:
            b["_children"] = []
        absorbers = sorted([b for b in blocks if b["kind"] in ABSORBERS], key=lambda b: -(b["bbox"][2] - b["bbox"][0]) * (b["bbox"][3] - b["bbox"][1]))
        gone = set()
        for a in absorbers:
            if a["id"] in gone:
                continue
            for b in blocks:
                if b is not a and b["id"] not in gone and _inside(b["bbox"], a["bbox"]):
                    if b["kind"] in ABSORBERS and _inside(a["bbox"], b["bbox"]):
                        continue
                    gone.add(b["id"])
        live = [b for b in blocks if b["id"] not in gone]
        boxes = sorted([b for b in live if b["kind"] == "box"], key=lambda b: (b["bbox"][2] - b["bbox"][0]) * (b["bbox"][3] - b["bbox"][1]))
        parent = {}
        for b in live:
            for box in boxes:  # smallest box that holds it
                if box is not b and _inside(b["bbox"], box["bbox"], 0.8) and not (
                        b["kind"] == "box" and (b["bbox"][2] - b["bbox"][0]) * (b["bbox"][3] - b["bbox"][1])
                        >= (box["bbox"][2] - box["bbox"][0]) * (box["bbox"][3] - box["bbox"][1])):
                    parent[b["id"]] = box
                    break
        for b in live:
            if b["id"] in parent:
                parent[b["id"]]["_children"].append(b)
        return [b for b in live if b["id"] not in parent]

    @staticmethod
    def slot_geometry(bs: list[dict], slot: str, role: str, geom) -> tuple[str, str]:
        """Exact placement of a header/footer slot, as declarations that mean the same in the screen grid
        and in Chrome's @page margin boxes (both honour margin-left/right, also negative, and
        vertical-align: top + padding-top there). -> (css, data-bl attribute).
        geom = (page width, page height, [top, right, bottom, left] margins) in pt."""
        pw, ph, m = geom
        x0 = min(b["bbox"][0] for b in bs)
        x1 = max(b["bbox"][2] for b in bs)
        # Chrome shares the margin area out between the left/center/right boxes by their content, so a
        # margin on one box moves the others: an explicit width makes each one land on its own. Slack
        # for a substitute font, anchored on the side the text is aligned to.
        width = f"width: {_pt((x1 - x0) * 1.2 + 6)}"
        if slot == "left":
            css = [f"margin-left: {_pt(x0 - m[3])}", width, "text-align: left"]
        elif slot == "right":
            css = [f"margin-right: {_pt(pw - m[1] - x1)}", width, "text-align: right"]
        else:   # a centred box moves by half of a one-sided margin
            dx = (x0 + x1) / 2 - (m[3] + (pw - m[3] - m[1]) / 2)
            css = [f"margin-left: {_pt(2 * dx)}" if dx >= 0 else f"margin-right: {_pt(-2 * dx)}", width,
                   "text-align: center"]
        first = min(bs, key=lambda b: (b["bbox"][1], b["bbox"][0]))
        bl = first.get("baseline")
        if not isinstance(bl, (int, float)):
            return "; ".join(css), ""
        # anchored to the page edge the region touches: that edge is exact in print, while the inner
        # edge of a margin box is rounded to whole pixels (a footer printed 1px low from the top)
        css += (["align-self: start", "vertical-align: top"] if role == "header"
                else ["align-self: end", "vertical-align: bottom"]) + ["line-height: 1.2"]
        # one line in the PDF stays one line: Chrome narrows margin boxes and would wrap it
        if all("\n" not in str(b.get("text") or "") and b["bbox"][3] - b["bbox"][1]
               < 1.8 * float((b.get("style") or {}).get("size") or 10) for b in bs):
            css.append("white-space: nowrap")
        return "; ".join(css), f' data-bl="{first["bbox"][1] + float(bl):.2f}"'

    def region_html(self, items: list[dict], role: str, page_name: str | None, geom=None) -> str:
        by_slot: dict[str, list[dict]] = defaultdict(list)
        for b in items:
            slot = b.get("slot") if b.get("slot") in ("left", "center", "right") else "center"
            by_slot[slot].append(b)
        spans = []
        rules = [b for b in items if b["kind"] == "rule"]
        edge = ""
        if rules:
            rs = rules[0].get("style") or {}
            side = "bottom" if role == "header" else "top"
            edge = (f"border-{side}: {_pt(max(0.25, float(rs.get('thickness') or 0.5)))} solid "
                    f"{_color(rs.get('color')) or '#000000'}; padding-{side}: 3pt")
        for b in rules:
            by_slot[b.get("slot") if b.get("slot") in ("left", "center", "right") else "center"].remove(b)
        for slot in ("left", "center", "right"):
            bs = sorted(by_slot.get(slot, []), key=lambda b: (b["bbox"][1], b["bbox"][0]))
            if not bs:
                if edge:
                    spans.append(f'<span data-slot="{slot}" style="{edge}"></span>')
                continue
            st = next((b.get("style") for b in bs if b.get("style")), {}) or {}
            css = "; ".join(x for x in (
                f"font-family: {font_stack(st.get('font') or self.base.get('font'), self.shipped)}",
                f"font-size: {_pt(st['size'])}" if st.get("size") else "",
                "font-weight: 700" if int(st.get("weight") or 400) >= 600 else "",
                f"color: {st['color']}" if _color(st.get("color")) else "",
                f"letter-spacing: {_pt(st['letter_spacing'])}" if st.get("letter_spacing") else "", edge) if x)
            bl_attr = ""
            if geom:
                place, bl_attr = self.slot_geometry(bs, slot, role, geom)
                css = f"{css}; {place}" if css else place
            if st.get("font"):
                self.used_fonts.add(st["font"])
            pics = [b for b in bs if b["kind"] in ("crop", "image")]
            if pics:
                pb = pics[0]
                if len(bs) > 1:
                    self.warnings.append(f"{role} {slot}: a slot holds one picture or text; extra blocks left out")
                wpx, hpx = round((pb["bbox"][2] - pb["bbox"][0]) * 4 / 3), round((pb["bbox"][3] - pb["bbox"][1]) * 4 / 3)
                if pb["kind"] == "crop":
                    src = self.crop_src(pb)
                    if not src:
                        continue
                    inner = f'<img src="{_attr(src)}" width="{wpx}" height="{hpx}" alt="">'
                else:
                    p = check_path((pb.get("image") or {}).get("path"), "image", self.warnings, pb["id"])
                    if not p:
                        continue
                    inner = f'<img data-image="{_attr(p)}" width="{wpx}" height="{hpx}" alt="">'
            else:
                parts = []
                for b in bs:
                    if b["kind"] == "field":
                        parts.append(self.field_html(b))
                    elif b["kind"] == "text":
                        parts.append(self.token_html(str(b.get("text") or "").replace("\n", " ")))
                inner = " ".join(parts)
            spans.append(f'<span data-slot="{slot}"{bl_attr} style="{css}">{inner}</span>')
        if not spans:
            return ""
        tag = "header" if role == "header" else "footer"
        pg = f' data-page="{page_name}"' if page_name else ""
        return f'<{tag} data-region="{role}"{pg}>{"".join(spans)}</{tag}>'

    @staticmethod
    def token_html(text: str) -> str:
        out, pos = [], 0
        for m in _TOKEN.finditer(text):
            out.append(html.escape(text[pos:m.start()]))
            pad = ' data-pad="2"' if m.group(2) else ""
            out.append(f'<span data-page-number="{m.group(1)}"{pad}></span>')
            pos = m.end()
        out.append(html.escape(text[pos:]))
        return "".join(out)

    def font_faces(self) -> tuple[str, list[Path]]:
        css, files = [], []
        want = set(self.used_fonts) | {self.base.get("font") or "Noto Sans", "Noto Sans"}
        # font_stack() falls back to a shipped family (Noto Sans Mono for monospace fonts): load it too,
        # or the browser skips it and uses a system font with other widths (Consolas is ~8% narrower)
        want |= {"Noto Sans Mono" if _generic(f) == "monospace" else "Noto Sans" for f in list(want)}
        for fam in sorted(want):
            for weight, style, path in self.shipped.get(fam, []):
                files.append(path)
                css.append(f'@font-face {{ font-family: "{fam}"; src: url("assets/fonts/{path.name}"); '
                           f"font-weight: {weight}; font-style: {style}; }}")
            if fam not in self.shipped and fam != (self.base.get("font")):
                pass
        missing = sorted(f for f in want if f not in self.shipped and not METRIC_TWINS.get(f))
        if missing:
            self.warnings.append("fonts not shipped with the app, the closest installed font is used: " + ", ".join(missing))
        return "\n".join(css), files

    def run(self) -> CodegenResult:
        L = self.L
        pages = sorted(L["pages"], key=lambda p: p["number"])
        blocks = [dict(b) for b in L["blocks"] if b.get("role", "body") != "hidden"]
        by_page: dict[int, list[dict]] = defaultdict(list)
        for b in blocks:
            by_page[b["page"]].append(b)
        # page groups: a page that does not start a new page continues the previous one's named page
        group_of, groups = {}, []
        for p in pages:
            if not groups or p.get("break_before", True) or p is pages[0]:
                groups.append(p)
            group_of[p["number"]] = groups[-1]
        page_css, regions, sections = [], {"header": {}, "footer": {}}, []
        for p in pages:
            own = by_page.get(p["number"], [])
            body = [b for b in own if b["role"] == "body"]
            for role in ("header", "footer"):
                items = [b for b in own if b["role"] == role]
                if group_of[p["number"]] is p:
                    regions[role][p["number"]] = items
                else:
                    regions[role].setdefault(group_of[p["number"]]["number"], []).extend(items)
            m = p.get("margin") or [36, 36, 36, 36]
            top = self.nest(body)
            x0 = float(m[3])
            inner = self.stack(top, x0, float(m[0]), p["width"] - float(m[1]))
            g = group_of[p["number"]]
            name = f"p{g['number']}"
            brk = ' data-break="before"' if g is p and p is not pages[0] else ""
            sections.append(f'<section data-section data-page="{name}"{brk} class="pg" style="width: '
                            f'{_pt(p["width"] - float(m[1]) - float(m[3]))}">{inner}</section>')
            if g is p:
                bg = f" background: {p['background']};" if _color(p.get("background")) else ""
                page_css.append(f"@page {name} {{ size: {_pt(p['width'])} {_pt(p['height'])}; margin: "
                                f"{' '.join(_pt(v) for v in m)};{bg} }}")
        # regions: once for all pages when every page group has the same ones, else per named page
        region_html = []
        for role in ("header", "footer"):
            per = {n: self.region_html(items, role, None) for n, items in regions[role].items()}
            distinct = set(per.values())
            if len(distinct) == 1:
                only = distinct.pop()
                if only:
                    region_html.append(only)
            else:
                for n, items in regions[role].items():
                    h = self.region_html(items, role, f"p{n}")
                    if h:
                        region_html.append(h)
        faces, files = self.font_faces()
        base = self.base
        first = pages[0]
        css = f"""
{faces}
@page {{ size: {_pt(first['width'])} {_pt(first['height'])}; }}
{chr(10).join(page_css)}
html, body {{ margin: 0; padding: 0; }}
body {{ font-family: {font_stack(base.get('font'), self.shipped)}; font-size: {_pt(base.get('size') or 10)};
  color: {_color(base.get('color')) or '#000'}; line-height: 1.2; }}
.b {{ box-sizing: border-box; display: block; }}
/* offsets are margins: stop them collapsing through parents (each container is its own formatting context) */
section.pg, .band, .col, .layer, .b-box {{ display: flow-root; }}
.b-text {{ white-space: normal; overflow-wrap: anywhere; }}
.b-static {{ white-space: nowrap; }}
.band.grid {{ display: grid; align-items: start; }}
.band.layered {{ display: grid; align-items: start; }}
.band.layered > .layer {{ grid-area: 1 / 1; }}
.b-pic {{ object-fit: contain; }}
.b-unmapped {{ background: repeating-linear-gradient(45deg, #eef0f2 0 6px, #f8f9fa 6px 12px); outline: 0.5pt dashed #9aa3ab; }}
.b-table {{ border-collapse: collapse; }}
.b-table th, .b-table td {{ padding: 2pt 4pt; border-bottom: 0.5pt solid var(--rule); vertical-align: top; }}
.b-table th {{ font-weight: 700; }}
.b-cards figure {{ margin: 0; }}
.b-cards figcaption {{ padding-top: 3pt; }}
"""
        doc = (f'<!DOCTYPE html>\n<html><head><meta charset="utf-8">'
               f'<title>{html.escape(str(L.get("name") or L.get("source", {}).get("file") or "template"))}</title>'
               f"<style>{css}</style></head><body>\n" + "\n".join(region_html) + "\n" + "\n".join(sections)
               + "\n</body></html>\n")
        return CodegenResult(doc, self.warnings, sorted(set(files)))


def to_html(layout: dict, crop_src: Callable[[dict], str | None]) -> CodegenResult:
    """layout -> template HTML. crop_src(block) returns the assets/… path of a block's picture."""
    return _Gen(normalize(layout), crop_src).run()
