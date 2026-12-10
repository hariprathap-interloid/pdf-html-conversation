"""Design facts for the AI design mode: every element of a section with its measured geometry and style.

The model writes the HTML and CSS itself, but it may only use values that appear here (design.value_check
enforces it). Offsets are given ready-made -- relative to the parent box's inner edge and to the previous
sibling -- so the model copies numbers instead of doing arithmetic, which small models get wrong.

Units are pt; x/y are relative to the section's frame (content area left edge, section top), or for
elements inside a box, to that box's inner (inside the border) top-left corner.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from engine.codegen import _font_files, font_stack

LENGTH_TOLERANCE = 0.5   # pt: a CSS length within this of a fact value counts as measured


def _r(v: float) -> float:
    return round(float(v), 1)


@dataclass
class Facts:
    text: str                                  # what the model reads
    elements: list[dict]                       # [{id, kind, bbox (page pt), text?}] for measuring and diffs
    lengths: set[float] = field(default_factory=set)
    colors: set[str] = field(default_factory=set)
    families: set[str] = field(default_factory=set)
    words: list[str] = field(default_factory=list)
    refs: dict[str, str] = field(default_factory=dict)


def corner_radius(pdf_path, page_index: int, bbox: list[float]) -> float | None:
    """Measured corner radius of the rounded rectangle drawn at bbox (pt), or None when it is square.
    A rounded rect is a path whose straight top edge starts `radius` in from the bounding box corner."""
    import pdfplumber
    with pdfplumber.open(pdf_path) as pdf:
        page = pdf.pages[page_index]
        ox, oy = float(page.bbox[0]), float(page.bbox[1])
        for c in page.curves:
            bb = [float(c["x0"]) - ox, float(c["top"]) - oy, float(c["x1"]) - ox, float(c["bottom"]) - oy]
            if not all(abs(a - b) < 2.5 for a, b in zip(bb, bbox)):
                continue
            pts = [(float(x) - ox, float(y) - oy) for x, y in (c.get("pts") or [])]
            # pdfplumber gives pts top-down in recent versions; accept either orientation
            for top in (bb[1], float(page.height) - bb[1]):
                xs = [x for x, y in pts if abs(y - top) < 0.6]
                if xs:
                    r = min(xs) - bb[0]
                    if 0.3 <= r <= min(bb[2] - bb[0], bb[3] - bb[1]) / 2 + 0.5:
                        return round(r, 1)
    return None


class FactBuilder:
    def __init__(self, page: dict, pdf_path=None, crop_src=None):
        self.page = page
        self.pdf_path = pdf_path
        self.crop_src = crop_src or (lambda b: None)
        self.shipped = _font_files()
        self.lines: list[str] = []
        self.out = Facts("", [])
        self.n = 0
        self._fonts: dict[str, str] = {}

    def length(self, *vals: float) -> None:
        for v in vals:
            self.out.lengths.add(_r(v))

    def color(self, c) -> str | None:
        if isinstance(c, str) and c.startswith("#") and len(c) == 7:
            self.out.colors.add(c.upper())
            return c.upper()
        return None

    def build(self, blocks: list[dict], frame: tuple[float, float, float, float]) -> Facts:
        """frame = (x0, y0, x1, y1) of the section on the page."""
        fx0, fy0, fx1, fy1 = frame
        self.lines.append(f"SECTION FRAME w={_r(fx1 - fx0)} h={_r(fy1 - fy0)}")
        self.length(fx1 - fx0, fy1 - fy0, 0)
        self._list(blocks, fx0, fy0, 0)
        o = self.out
        fonts = [f"{fid} = font-family: {stack}" for stack, fid in self._fonts.items()]
        o.text = "\n".join(["FONTS:"] + fonts + [""] + self.lines + [
            "",
            "ALLOWED colours: " + (" ".join(sorted(o.colors)) if o.colors else "(none)") + " and #FFFFFF",
        ])
        return o

    def _list(self, blocks: list[dict], ox: float, oy: float, depth: int) -> None:
        prev = None   # (id, bbox) of the previous sibling
        for b in sorted(blocks, key=lambda b: (round(b["bbox"][1] / 3), b["bbox"][0])):
            self.n += 1
            x0, y0, x1, y1 = (float(v) for v in b["bbox"])
            st = b.get("style") or {}
            kind = b["kind"]
            eid = {"text": "T", "box": "B", "rule": "L", "crop": "P"}.get(kind, "X") + str(self.n)
            x, y, w, h = x0 - ox, y0 - oy, x1 - x0, y1 - y0
            self.length(x, y, w, h)
            pos = f"x={_r(x)} y={_r(y)} w={_r(w)} h={_r(h)}"
            if prev is not None:
                pid_, (px0, py0, px1, py1) = prev
                if y0 < py1 - 1 and x0 >= px1 - 1:          # beside the previous one: same row
                    gap = x0 - px1
                    self.length(gap, y0 - py0)
                    pos += f" (same row as {pid_}, {_r(gap)} to its right, top offset {_r(y0 - py0)})"
                elif y0 >= py1 - 1:
                    gap = y0 - py1
                    self.length(gap)
                    pos += f" ({_r(gap)} below {pid_})"
            ind = "  " * depth
            el = {"id": eid, "kind": kind, "bbox": [x0, y0, x1, y1]}
            if kind == "text":
                txt = str(b.get("text") or "")
                if not txt.strip():
                    continue
                stack = font_stack(st.get("font"), self.shipped)
                fid = self._fonts.setdefault(stack, f"F{len(self._fonts) + 1}")
                for fam in stack.split(","):
                    self.out.families.add(fam.strip().strip("'\"").lower())
                size = float(st.get("size") or 10)
                nlines = txt.count("\n") + 1
                fmt = [f"font {fid}", f"size {_r(size)}"]
                self.length(size)
                if int(st.get("weight") or 400) >= 600:
                    fmt.append("bold")
                if st.get("italic"):
                    fmt.append("italic")
                c = self.color(st.get("color"))
                if c:
                    fmt.append(f"color {c}")
                if st.get("letter_spacing"):
                    fmt.append(f"letter-spacing {_r(st['letter_spacing'])}")
                    self.length(st["letter_spacing"])
                if nlines > 1:
                    lh = h / nlines
                    fmt.append(f"{nlines} lines, line-height {_r(lh)}")
                    self.length(lh)
                if st.get("align") in ("right", "center"):
                    fmt.append(f"align {st['align']}")
                shown = txt.replace("\n", " / ")
                self.lines.append(f'{ind}{eid} text {pos} | {", ".join(fmt)} | "{shown}"')
                el["text"] = txt
                self.out.words.append(txt)
            elif kind == "box":
                bw = float(st.get("border_width") or 0) if st.get("border_color") else 0.0
                desc = []
                bg = self.color(st.get("bg"))
                if bg:
                    desc.append(f"background {bg}")
                bc = self.color(st.get("border_color"))
                if bc and bw > 0:
                    desc.append(f"border {_r(bw)} solid {bc}")
                    self.length(bw)
                r = None
                if float(st.get("radius") or 0) > 0 and self.pdf_path is not None:
                    try:
                        r = corner_radius(self.pdf_path, int(b["page"]) - 1, [x0, y0, x1, y1])
                    except Exception:  # noqa: BLE001 - radius is a detail; the box itself stays
                        r = None
                if r:
                    desc.append(f"radius {r}")
                    self.length(r)
                el["visible"] = bool(bg or (bc and bw > 0))
                kids = b.get("_children") or []
                self.lines.append(f"{ind}{eid} box {pos} | {', '.join(desc) or 'no fill'}"
                                  + (f" | contains (positions inside its border):" if kids else ""))
                self.out.elements.append(el)
                if kids:
                    self._list(kids, x0 + bw, y0 + bw, depth + 1)
                prev = (eid, [x0, y0, x1, y1])
                continue
            elif kind == "rule":
                t = float(st.get("thickness") or 1)
                c = self.color(st.get("color")) or "#000000"
                self.out.colors.add(c)
                self.length(t)
                self.lines.append(f"{ind}{eid} line {pos} | {_r(t)} solid {c}")
            elif kind == "crop":
                src = self.crop_src(b)
                if not src:
                    continue
                ref = f"r{b['id']}"
                self.out.refs[ref] = src
                self.lines.append(f'{ind}{eid} picture {pos} | <img data-ref="{ref}">')
                el["ref"] = ref
            else:
                continue
            self.out.elements.append(el)
            prev = (eid, [x0, y0, x1, y1])


def section_facts(blocks: list[dict], page: dict, frame, pdf_path=None, crop_src=None) -> Facts:
    return FactBuilder(page, pdf_path, crop_src).build(blocks, frame)
