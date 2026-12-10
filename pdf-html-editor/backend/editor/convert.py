"""PDF -> editable HTML document.

The document is ONE HTML file that is both the editing master and a template under
../docs/template-spec.md (so data mapping and PDF export later reuse the Studio's binder + renderer):

  <section class="page" data-section data-page="p3" data-break="before" data-src-page="3" style="--pw…">
    <header data-region="header" data-page="p3"> slots </header>      (margin boxes when printed)
    <footer data-region="footer" data-page="p3"> slots </footer>
    <div class="sec" data-sec="p3-s1" data-src="code|ai"> … </div>    (the unit the AI rewrites)
  </section>

On screen every source page is a page-sized box (margins as padding, header/footer positioned in it),
so it can be compared with the original side by side. In print, @page rules take over.

Three ways to build the body of a page:
  code      the Studio's geometric converter (autolayout + XY-cut codegen): exact positions, seconds
  ai-page   the model writes the whole page from a compact list of its items
  ai-sections  the model rewrites groups of bands, one request each
The model only gets text that is on the page and must give it back as semantic HTML with a fixed class
vocabulary (no inline styles: fewer output tokens, CSS stays in code). Every answer is sanitized and
checked: invented words, dropped words, lost pictures, truncation. A failed check keeps the code version.
"""
from __future__ import annotations

import hashlib
import html
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import lxml.html

from engine.codegen import METRIC_TWINS, _bands, _font_files, _Gen, font_stack  # noqa: F401 - shared converter

from .ollama import CONTEXT, estimate_tokens

# ------------------------------------------------------------------ the class vocabulary the AI may use
VOCAB = {
    "cols-2": "two columns side by side", "cols-3": "three columns", "cols-4": "four columns",
    "row": "items on one line, spread across", "box": "bordered panel", "panel": "shaded panel",
    "accent": "accent-coloured text", "on-accent": "white text on an accent-coloured band",
    "muted": "grey secondary text", "small": "smaller text", "large": "larger text", "bold": "bold",
    "upper": "capital letters", "right": "right aligned", "center": "centered",
    "kv": "label/value grid (children alternate label, value)", "label": "small field label", "value": "field value",
}
ALLOWED_TAGS = {"div", "section", "p", "span", "h1", "h2", "h3", "h4", "h5", "h6", "strong", "b", "em", "i", "u",
                "br", "hr", "ul", "ol", "li", "table", "thead", "tbody", "tfoot", "tr", "th", "td", "caption",
                "img", "figure", "figcaption", "small", "sup", "sub", "blockquote", "dl", "dt", "dd", "article", "aside"}
ALLOWED_ATTRS = {"class", "data-ref", "colspan", "rowspan"}

BASE_CSS = """
/* ---- page boxes: on screen every source page is a sheet; in print @page rules take over ---- */
html, body { margin: 0; padding: 0; }
body { font-family: var(--font); font-size: var(--size); color: var(--ink); line-height: 1.25; }
@media screen {
  body { background: #e5e7eb; padding: 16px 0; }
  section.page { position: relative; box-sizing: border-box; width: var(--pw); min-height: var(--ph);
    padding: var(--mt) var(--mr) var(--mb) var(--ml); margin: 0 auto 16px; background: var(--pbg, #fff);
    box-shadow: 0 1px 4px rgba(0,0,0,.18); }
  section.page > [data-region] { position: absolute; left: var(--ml); right: var(--mr); display: grid;
    grid-template-columns: 1fr auto 1fr; align-items: center; gap: 8pt; }
  section.page > [data-region="header"] { top: 0; height: var(--mt); }
  section.page > [data-region="footer"] { bottom: 0; height: var(--mb); }
  [data-region] [data-slot="left"] { grid-column: 1; justify-self: start; }
  [data-region] [data-slot="center"] { grid-column: 2; justify-self: center; }
  [data-region] [data-slot="right"] { grid-column: 3; justify-self: end; }
  [data-page-number="page"]::before { content: "#"; }
  [data-page-number="pages"]::before { content: "N"; }
}
/* print: nothing may stick out of the printable width, or Chrome shrinks the whole page to fit it
   (text boxes are slightly wider than their glyphs, so a substitute font never wraps) */
@media print { section.page { width: calc(var(--pw) - var(--ml) - var(--mr)) !important; overflow-x: clip; } }
/* ---- code-built blocks (positions kept as margins) ---- */
.b { box-sizing: border-box; display: block; }
.b-static { white-space: nowrap; }
.b-text { overflow-wrap: anywhere; }
section.page, .sec, .band, .col, .layer, .b-box { display: flow-root; }
.band.grid { display: grid; align-items: start; }
.band.layered { display: grid; align-items: start; }
.band.layered > .layer { grid-area: 1 / 1; }
.b-pic { object-fit: contain; }
.b-table { border-collapse: collapse; }
.b-table th, .b-table td { padding: 2pt 4pt; border-bottom: .5pt solid var(--line); vertical-align: top; }
/* ---- the AI's class vocabulary ---- */
.sec.ai { margin-bottom: 6pt; }
.sec.ai h1 { font-size: 2em; margin: .2em 0 .3em; } .sec.ai h2 { font-size: 1.5em; margin: .3em 0; }
.sec.ai h3 { font-size: 1.2em; margin: .3em 0; } .sec.ai h4, .sec.ai h5, .sec.ai h6 { font-size: 1em; margin: .3em 0; }
.sec.ai p { margin: 0 0 .5em; }
.sec.ai table { border-collapse: collapse; width: 100%; margin: 4pt 0 8pt; }
.sec.ai th, .sec.ai td { text-align: left; padding: 3pt 5pt; border-bottom: .5pt solid var(--line); vertical-align: top; }
.sec.ai th { font-weight: 700; background: var(--panel); }
.sec.ai img { display: block; max-width: 100%; }
.cols-2, .cols-3, .cols-4 { display: grid; gap: 12pt; align-items: start; }
.cols-2 { grid-template-columns: repeat(2, minmax(0, 1fr)); } .cols-3 { grid-template-columns: repeat(3, minmax(0, 1fr)); }
.cols-4 { grid-template-columns: repeat(4, minmax(0, 1fr)); }
.row { display: grid; grid-auto-flow: column; justify-content: space-between; align-items: baseline; gap: 12pt; }
.box { border: .75pt solid var(--line); border-radius: 3pt; padding: 8pt; margin: 4pt 0; }
.panel { background: var(--panel); padding: 8pt; margin: 4pt 0; }
.accent { color: var(--accent); } .on-accent { background: var(--accent); color: #fff; padding: 6pt 8pt; }
.muted { color: var(--muted); } .small { font-size: .82em; } .large { font-size: 1.3em; } .bold { font-weight: 700; }
.upper { text-transform: uppercase; letter-spacing: .04em; } .right { text-align: right; } .center { text-align: center; }
.kv { display: grid; grid-template-columns: max-content 1fr; gap: 3pt 12pt; }
.label { color: var(--muted); font-size: .8em; text-transform: uppercase; letter-spacing: .04em; } .value { font-weight: 600; }
"""


# ------------------------------------------------------------------ theme from the analysed PDF
def theme(layout: dict) -> dict:
    base = layout.get("base") or {}
    blocks = layout.get("blocks") or []
    text_colors = Counter((b.get("style") or {}).get("color") for b in blocks if b["kind"] == "text")
    fills = Counter((b.get("style") or {}).get("bg") for b in blocks if b["kind"] == "box")
    borders = Counter((b.get("style") or {}).get("border_color") for b in blocks if b["kind"] == "box")

    def sat(c):
        if not c or not re.fullmatch(r"#[0-9A-Fa-f]{6}", c):
            return 0
        r, g, b = (int(c[i:i + 2], 16) for i in (1, 3, 5))
        return max(r, g, b) - min(r, g, b)

    def light(c):
        r, g, b = (int(c[i:i + 2], 16) for i in (1, 3, 5))
        return (r + g + b) / 3

    colored = [c for c, _ in (text_colors + fills).most_common() if sat(c) > 60]
    greys = [c for c, _ in text_colors.most_common() if c and sat(c) <= 30 and 70 < light(c) < 190]
    panels = [c for c, _ in fills.most_common() if c and sat(c) <= 40 and 225 <= light(c) < 254]
    lines = [c for c, _ in borders.most_common() if c]
    return {"font": base.get("font") or "Noto Sans", "size": base.get("size") or 10, "ink": base.get("color") or "#111111",
            "accent": colored[0] if colored else "#1F4E79", "muted": greys[0] if greys else "#6B7280",
            "panel": panels[0] if panels else "#F3F4F6", "line": lines[0] if lines else "#D1D5DB"}


# ------------------------------------------------------------------ code draft
@dataclass
class Section:
    sid: str
    page: int
    blocks: list[dict]            # top-level blocks of this section (boxes hold their children)
    html: str                     # code version
    top: float
    bottom: float


@dataclass
class Draft:
    pages: list[dict]
    sections: dict[str, Section]
    page_order: dict[int, list[str]]
    regions: dict[int, str]
    head: str
    theme: dict
    fonts: list[Path] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _walk(blocks):
    for b in blocks:
        yield b
        yield from _walk(b.get("_children") or [])


def code_draft(layout: dict, crop_src: Callable[[dict], str | None], pages: list[int] | None = None,
               section_tokens: int | None = None) -> Draft:
    """Geometric conversion, split into sections (groups of bands) the AI can rewrite one at a time."""
    from engine.codegen import normalize

    section_tokens = section_tokens or SECTION_OUTPUT_TOKENS
    layout = normalize(layout)
    g = _Gen(layout, crop_src)
    th = theme(layout)
    g.base = {"font": th["font"], "size": th["size"], "color": th["ink"]}
    sections: dict[str, Section] = {}
    order: dict[int, list[str]] = {}
    regions: dict[int, str] = {}
    sel = [p for p in sorted(layout["pages"], key=lambda p: p["number"]) if pages is None or p["number"] in pages]
    for p in sel:
        n = p["number"]
        own = [dict(b) for b in layout["blocks"] if b["page"] == n and b.get("role", "body") != "hidden"]
        body = [b for b in own if b["role"] == "body"]
        m = [float(v) for v in (p.get("margin") or [36, 36, 36, 36])]
        x0, x1 = m[3], p["width"] - m[1]
        # A panel reaching into the bottom margin (a card fragment, a shadow) would make the page taller
        # than the sheet: on screen it drags the footer down, in print it adds a page. Chrome cannot paint
        # into the margin anyway, so the part below the body area is left out.
        floor = float(p["height"]) - m[2]
        for b in body:
            if b["kind"] == "box" and b["bbox"][3] > floor:
                b["bbox"] = [*b["bbox"][:3], max(b["bbox"][1], floor)]
        top = g.nest(body)
        groups, cur, size = [], [], 0
        for band in _bands(top):
            cost = sum(item_cost(b) for b in band)
            if cur and size + cost > section_tokens:
                groups.append(cur)
                cur, size = [], 0
            cur.append(band)
            size += cost
        if cur:
            groups.append(cur)
        cursor = m[0]
        order[n] = []
        for i, grp in enumerate(groups, 1):
            blocks = [b for band in grp for b in band]
            ext_top = min(b["bbox"][1] for b in blocks)
            ext_bottom = max(b["bbox"][3] for b in blocks)
            inner = g.stack(blocks, x0, cursor, x1)
            sid = f"p{n}-s{i}"
            sections[sid] = Section(sid, n, blocks, inner, ext_top, ext_bottom)
            order[n].append(sid)
            cursor = max(cursor, ext_bottom)
        regs = []
        for role in ("header", "footer"):
            items = [b for b in own if b["role"] == role]
            h = g.region_html(items, role, f"p{n}", (float(p["width"]), float(p["height"]), m)) if items else ""
            if h:
                regs.append(h)
        regions[n] = "".join(regs)
    faces, files = g.font_faces()
    page_rules = []
    for p in sel:
        m = p.get("margin") or [36, 36, 36, 36]
        bg = f" background: {p['background']};" if p.get("background") else ""
        page_rules.append(f"@page p{p['number']} {{ size: {p['width']}pt {p['height']}pt; margin: "
                          f"{' '.join(f'{v}pt' for v in m)};{bg} }}")
    theme_css = (f":root {{ --font: {font_stack(th['font'], g.shipped)}; --size: {th['size']}pt; --ink: {th['ink']}; "
                 f"--accent: {th['accent']}; --muted: {th['muted']}; --panel: {th['panel']}; --line: {th['line']}; }}")
    first = sel[0] if sel else layout["pages"][0]
    head = (f'<style id="doc-fonts">\n{faces}\n</style>\n'
            f'<style id="doc-base">{BASE_CSS}\n@page {{ size: {first["width"]}pt {first["height"]}pt; }}\n'
            + "\n".join(page_rules) + "\n</style>\n"
            f'<style id="doc-theme">\n{theme_css}\n</style>\n<style id="doc-custom">\n</style>')
    return Draft(sel, sections, order, regions, head, th, files, g.warnings)


def page_open(p: dict, first: bool) -> str:
    m = p.get("margin") or [36, 36, 36, 36]
    style = (f"--pw: {p['width']}pt; --ph: {p['height']}pt; --mt: {m[0]}pt; --mr: {m[1]}pt; --mb: {m[2]}pt; "
             f"--ml: {m[3]}pt;" + (f" --pbg: {p['background']};" if p.get("background") else ""))
    brk = "" if first else ' data-break="before"'
    return (f'<section class="page" data-section data-page="p{p["number"]}"{brk} data-src-page="{p["number"]}" '
            f'style="{style}">')


def assemble(draft: Draft, bodies: dict[str, tuple[str, str]], title: str) -> str:
    """bodies: sid -> (html, source) where source is 'code' or 'ai'. Missing sids use the code version."""
    out = [f'<!DOCTYPE html>\n<html><head><meta charset="utf-8"><title>{html.escape(title)}</title>\n{draft.head}\n'
           f"</head><body>"]
    for i, p in enumerate(draft.pages):
        n = p["number"]
        out.append(page_open(p, i == 0))
        out.append(draft.regions.get(n, ""))
        for sid in draft.page_order.get(n, []):
            sec = draft.sections[sid]
            body, src = bodies.get(sid, (sec.html, "code"))
            cls = "sec ai" if src == "ai" else "sec"
            out.append(f'\n<div class="{cls}" data-sec="{sid}" data-src="{src}">{body}</div>')
        out.append("\n</section>")
    out.append("\n</body></html>\n")
    return "".join(out)


# ------------------------------------------------------------------ what the model sees
def describe(blocks: list[dict], page: dict, crop_src: Callable[[dict], str | None]) -> tuple[str, list[str], dict[str, str]]:
    """Compact item list (reading order) -> (text, the page's words, picture refs {ref: src})."""
    m = page.get("margin") or [0, 0, 0, 0]
    lines, words, refs = [], [], {}
    items = sorted(_walk(blocks), key=lambda b: (round(b["bbox"][1] / 4), b["bbox"][0]))
    for i, b in enumerate(items, 1):
        x0, y0, x1, y1 = b["bbox"]
        pos = f"x={x0 - m[3]:.0f} y={y0 - m[0]:.0f} w={x1 - x0:.0f}"
        st = b.get("style") or {}
        if b["kind"] in ("text", "field"):
            txt = str(b.get("text") or (b.get("field") or {}).get("placeholder") or "").replace("\n", " ")
            if not txt.strip():
                continue
            fmt = [f"{st.get('size', '')}pt"] + (["bold"] if int(st.get("weight") or 400) >= 600 else []) + (
                ["italic"] if st.get("italic") else []) + ([st["color"]] if st.get("color") else [])
            lines.append(f"T{i} {pos} {' '.join(fmt)}: {txt}")
            words.append(txt)
        elif b["kind"] in ("crop", "image", "chart"):
            src = crop_src(b) if b["kind"] == "crop" else None
            if src:
                ref = f"r{b['id']}"
                refs[ref] = src
                lines.append(f"PICTURE {ref} {pos} h={y1 - y0:.0f} ({b.get('note') or 'picture'})")
        elif b["kind"] == "box":
            fill = st.get("bg")
            lines.append(f"PANEL {pos} h={y1 - y0:.0f}" + (f" fill={fill}" if fill else "")
                         + (f" border={st['border_color']}" if st.get("border_color") else ""))
        elif b["kind"] == "rule":
            lines.append(f"LINE {pos}")
    return "\n".join(lines), words, refs


SYSTEM = """You turn part of a PDF page into clean, semantic HTML.
STRICT RULES:
1. Use ONLY the text in the items. Never add, invent, translate, summarise, reorder words inside an item, or drop any item.
2. Keep every PICTURE as <img data-ref="ID"> with exactly the ID given. Do not add other pictures.
3. Choose the right structure: h1-h4 for titles (bigger/bolder text), p for sentences, table with thead/tbody when
   items line up in rows and columns, ul/li for lists, class="kv" for label/value pairs.
4. No style attributes, no scripts, no links. Allowed classes: {classes}.
   Use "cols-2"/"cols-3" for things side by side, "panel"/"box" for PANEL items, "on-accent" for text on a coloured band.
5. Answer with the HTML fragment only: no explanation, no markdown, no ```.
6. Write compact HTML: no indentation, no blank lines, no empty elements."""

USER = """Page width {w}pt. Items (x, y, w in pt from the top-left of the content area; size and colour of text):
{items}

Write the HTML for these items now. Remember: only the given text, every item, pictures as <img data-ref="ID">,
compact HTML only, no indentation."""


AGENT_SYSTEM = """You edit one part of an HTML document the way the user asks.
STRICT RULES:
1. Never add text that is not already in the current HTML, the source items or the user's instruction.
   Do not invent names, numbers, dates or sentences.
2. Keep every <img data-ref="ID"> unless the user asks to remove it. Never add other pictures.
3. No style attributes, no scripts, no links. Allowed classes: {classes}.
4. Answer with the complete new HTML for this part only: compact, no indentation, no explanation, no markdown."""

AGENT_USER = """Source items from the PDF page (for reference):
{items}

Current HTML of the part:
{current}

Instruction from the user: {instruction}

Write the complete new HTML for this part now. Remember: no new text, keep pictures as <img data-ref="ID">,
compact HTML only."""


def build_agent_prompt(items: str, current: str, instruction: str) -> tuple[str, str]:
    return (AGENT_SYSTEM.format(classes=", ".join(VOCAB)),
            AGENT_USER.format(items=items or "(none)", current=current or "(empty)", instruction=instruction.strip()))


def build_prompt(items: str, page: dict) -> tuple[str, str]:
    classes = ", ".join(VOCAB)
    return SYSTEM.format(classes=classes), USER.format(w=round(page["width"]), items=items)


# Output cost model, measured on qwen3:8b (tools/measure.py, compact HTML: inspection p1 = 445 tokens for 82 words).
# HTML costs far more tokens than the text
# it carries -- every item gets tags and wrappers. Tokens per item = tags + its text.
TAG_TOKENS = {"text": 10, "field": 10, "crop": 10, "image": 10, "chart": 10, "box": 6, "rule": 3}
TEXT_CHARS_PER_TOKEN = 3.0
OUTPUT_SLACK = 1.7           # headroom so a correct answer is never cut off (answers vary +-40%)
SECTION_OUTPUT_TOKENS = 700  # section mode: about 2 minutes of generation per section on CPU


def item_cost(b: dict) -> float:
    """Expected output tokens for one item (children included)."""
    cost = TAG_TOKENS.get(b.get("kind", "text"), 10) + len(str(b.get("text") or "")) / TEXT_CHARS_PER_TOKEN
    return cost + sum(item_cost(c) for c in b.get("_children") or [])


def output_budget(system: str, user: str, blocks: list[dict]) -> tuple[int, int, int]:
    """(prompt tokens estimate, expected output tokens, max output tokens allowed)."""
    prompt = estimate_tokens(system) + estimate_tokens(user)
    expect = int(sum(item_cost(b) for b in blocks)) + 60
    room = CONTEXT - prompt - 64
    return prompt, expect, max(0, min(int(expect * OUTPUT_SLACK) + 80, room))


# ------------------------------------------------------------------ checking what came back
_FENCE = re.compile(r"^\s*```(?:html)?\s*|\s*```\s*$", re.I)
_WORD = re.compile(r"[a-z0-9]+")


def words_of(text: str) -> list[str]:
    return _WORD.findall(text.lower())


def plain_text(fragment: str) -> str:
    """Text of an HTML fragment with a space between elements: compact HTML has no whitespace between
    tags, and text_content() would glue neighbouring cells into one word ("04</td><td>Client" -> "04client")."""
    try:
        root = lxml.html.fragment_fromstring(fragment or "<div></div>", create_parent="div")
    except Exception:  # noqa: BLE001
        return ""
    return " ".join(t for t in root.itertext())


@dataclass
class Check:
    ok: bool
    html: str
    invented: list[str]
    dropped: list[str]
    missing_refs: list[str]
    reasons: list[str]
    notes: list[str] = field(default_factory=list)


def sanitize(fragment: str, keep_class: Callable[[str], bool] | None = None,
             style_filter: Callable[[str], str] | None = None) -> tuple[str, list[str]]:
    """Allow-list clean-up of model HTML. Returns (html, removed things).
    Default: classes from VOCAB only, no style attributes. The design mode passes keep_class (its own class
    names) and style_filter (scrubbed inline styles)."""
    keep_class = keep_class or (lambda c: c in VOCAB)
    frag = _FENCE.sub("", fragment.strip())
    removed: list[str] = []
    if not frag:
        return "", ["empty answer"]
    try:
        root = lxml.html.fragment_fromstring(frag, create_parent="div")
    except Exception as e:  # noqa: BLE001
        return "", [f"not parseable HTML ({type(e).__name__})"]
    for el in list(root.iter()):
        if el is root or not isinstance(el.tag, str):
            continue
        tag = el.tag.lower()
        if tag in ("script", "style", "link", "iframe", "object", "embed", "svg", "math", "form", "input", "button", "meta"):
            removed.append(f"<{tag}>")
            el.drop_tree()
            continue
        if tag in ("html", "body", "head"):
            el.drop_tag()
            continue
        if tag not in ALLOWED_TAGS:
            removed.append(f"<{tag}>")
            el.tag = "div" if tag in ("main", "nav", "header", "footer") else "span"
        for a in list(el.attrib):
            if a == "style" and style_filter is not None:
                kept = style_filter(el.attrib[a])
                if kept:
                    el.attrib[a] = kept
                else:
                    del el.attrib[a]
                continue
            if a not in ALLOWED_ATTRS:
                if a not in ("style",):
                    removed.append(f"@{a}")
                del el.attrib[a]
        if "class" in el.attrib:
            keep = [c for c in el.attrib["class"].split() if keep_class(c)]
            if keep:
                el.attrib["class"] = " ".join(keep)
            else:
                del el.attrib["class"]
    inner = (html.escape(root.text) if root.text else "") + "".join(
        lxml.html.tostring(c, encoding="unicode") for c in root)
    return inner, removed


def check(answer: str, words: list[str], refs: dict[str, str], truncated: bool, *,
          allow_removal: bool = False, also_allowed: list[str] | None = None) -> Check:
    """allow_removal: an agent edit may leave text or pictures out on purpose (the user asked for it);
    then dropped words and pictures are reported as notes, not failures. Invented text always fails.
    words must all come back; also_allowed may appear without being required (agent: source items, instruction)."""
    clean, removed = sanitize(answer)
    reasons, notes = [], []
    if truncated:
        reasons.append("the answer was cut off (output limit reached)")
    if not clean.strip():
        reasons.append("no usable HTML in the answer")
    text = plain_text(clean)
    src = Counter(w for t in words for w in words_of(t))
    out = Counter(words_of(text))
    ok_words = set(src) | {w for t in (also_allowed or []) for w in words_of(t)}
    invented = sorted(set(w for w in out if w not in ok_words))
    dropped_n = sum(max(0, c - out.get(w, 0)) for w, c in src.items())
    dropped = sorted(set(w for w in src if out.get(w, 0) == 0))
    total = sum(src.values()) or 1
    # No tolerance for added words: one word can flip a meaning ("not") and one number can change a total
    # (309.00 -> 390.00 is one invented and one dropped token, which a percentage threshold would let through).
    if invented:
        reasons.append(f"added text that is not in the PDF: {' '.join(invented[:12])}")
    lost_numbers = sorted(w for w in dropped if any(ch.isdigit() for ch in w))
    if lost_numbers and not allow_removal:
        reasons.append(f"left out numbers: {' '.join(lost_numbers[:12])}")
    if dropped_n / total > 0.10:
        (notes if allow_removal else reasons).append(f"left out {dropped_n} of {total} words: {' '.join(dropped[:12])}")
    found = set(re.findall(r'data-ref="([^"]+)"', clean))
    missing = sorted(set(refs) - found)
    if missing:
        (notes if allow_removal else reasons).append(f"lost pictures: {', '.join(missing)}")
    extra = found - set(refs)
    if extra:
        reasons.append(f"pictures that do not exist: {', '.join(sorted(extra))}")
    if removed:  # stripped tags/attributes are reported, not fatal
        notes.append(f"removed: {' '.join(sorted(set(removed)))[:200]}")
    return Check(not reasons, clean, invented, dropped, missing, reasons, notes)


def place_pictures(fragment: str, refs: dict[str, str], blocks: list[dict]) -> str:
    """data-ref placeholders -> real pictures at their original size."""
    size = {}
    for b in _walk(blocks):
        size[f"r{b['id']}"] = (b["bbox"][2] - b["bbox"][0], b["bbox"][3] - b["bbox"][1])

    def sub(m):
        ref = m.group(1)
        if ref not in refs:
            return m.group(0)
        w, h = size.get(ref, (100, 100))
        return f'<img src="{html.escape(refs[ref])}" data-ref="{ref}" alt="" style="width: {w:.1f}pt; max-width: 100%; height: auto"'

    return re.sub(r'<img[^>]*?data-ref="([^"]+)"', sub, fragment)


def crop_name(b: dict) -> str:
    key = hashlib.sha1(repr([b["page"], [round(v, 1) for v in b["bbox"]]]).encode()).hexdigest()[:16]
    return f"{b['id']}-{key}.png"
