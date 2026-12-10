"""AI design mode: the model writes the HTML and CSS of one section from measured design facts.

Rules the code enforces (the prompt asks for them too):
  * text: no invented words, nothing left out (convert.check, unchanged);
  * values: every colour and font family in the CSS must come from the facts; lengths not within
    LENGTH_TOLERANCE of a fact value are reported (not fatal: the measurement shows their effect);
  * safety: no url(), @import, expression(), fixed/absolute/sticky positioning; every selector is scoped
    to the section ([data-sec="..."]) so one section's CSS cannot restyle another.
The model's output is wrapped in a frame of the section's measured size: its mistakes cannot move the
sections after it, so each section is measured on its own.
"""
from __future__ import annotations

import html as _html
import re
from dataclasses import dataclass, field

from . import convert
from .facts import LENGTH_TOLERANCE, Facts

SYSTEM = """You are a front-end developer. You rebuild one section of a PDF page as HTML + CSS that looks exactly like the PDF.
You get the measured facts of every element: position, size, font, colour, borders, corner radius.
STRICT RULES:
1. Text: use ONLY the quoted text of the facts, every text element, words unchanged. Keep the line breaks of
   multi-line text (" / " in the facts) as <br>.
2. Pictures: <img data-ref="ID"> with exactly the given ID, sized with the fact's w and h.
3. Values: use ONLY the numbers, colours and font-family values given in the facts, in pt. Do not invent values.
4. Layout: real structure -- flex, grid or <table> for rows and columns; margin, padding and gap taken from the
   facts' x, y and gap values; widths and heights from w and h. No position:absolute, fixed or sticky.
   Boxes become elements with that background, border and border-radius; lines become borders or <hr>.
5. The facts' x/y are measured from the section frame's top-left; inside a box, from the box's inner corner.
6. Answer with one <style> block followed by the HTML. Use your own class names. No scripts, no explanation,
   no markdown fences. Compact: no indentation, no blank lines."""

USER = """Facts of this section:
{facts}
{extra}
Write the <style> and the HTML now. Remember: only the given text, only the given values (pt), flex/grid/table,
no absolute positioning, compact, no explanation."""

REPAIR_EXTRA = """
Your previous answer (rendered in Chrome and measured against the PDF):
{previous}

Measured differences to fix:
{diffs}
{prompt}"""

_STYLE = re.compile(r"<style[^>]*>(.*?)</style>", re.I | re.S)
_CLASS_OK = re.compile(r"^[A-Za-z_][\w-]{0,40}$")
_BAD_VALUE = re.compile(r"url\s*\(|expression\s*\(|javascript:|@import|behavior\s*:", re.I)
_BAD_POS = re.compile(r"^(absolute|fixed|sticky)$", re.I)
_LEN = re.compile(r"(-?\d*\.?\d+)(pt|px|mm|cm|in|em|rem|%)?", re.I)
_HEX = re.compile(r"#[0-9a-fA-F]{3,8}\b")
NAMED = {"white": "#FFFFFF", "black": "#000000"}


@dataclass
class DesignCheck:
    ok: bool
    html: str
    css: str
    reasons: list[str]
    notes: list[str] = field(default_factory=list)
    invented: list[str] = field(default_factory=list)
    unmeasured_lengths: list[str] = field(default_factory=list)


def build_prompt(facts: Facts, previous: str = "", diffs: list[str] | None = None, prompt: str = "") -> tuple[str, str]:
    extra = ""
    if previous:
        extra = REPAIR_EXTRA.format(previous=previous, diffs="\n".join(f"- {d}" for d in diffs or []) or "- (none selected)",
                                    prompt=f"\nInstruction from the user: {prompt.strip()}\n" if prompt.strip() else "")
    return SYSTEM, USER.format(facts=facts.text, extra=extra)


def expected_tokens(facts: Facts) -> int:
    """Measured later on the real model (tools/design_try.py); start: HTML tags + CSS rule per element + text."""
    return int(sum(45 + len(e.get("text") or "") / convert.TEXT_CHARS_PER_TOKEN for e in facts.elements)) + 80


# ------------------------------------------------------------------ CSS
def _split_rules(css: str) -> list[tuple[str, str]]:
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    out, depth, start, sel = [], 0, 0, ""
    i = 0
    while i < len(css):
        ch = css[i]
        if ch == "{":
            if depth == 0:
                sel, start = css[:i].rsplit("}", 1)[-1].strip(), i + 1
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                out.append((sel, css[start:i]))
            depth = max(depth, 0)
        i += 1
    return out


def clean_decls(decls: str, notes: list[str]) -> list[tuple[str, str]]:
    out = []
    for d in decls.split(";"):
        if ":" not in d:
            continue
        prop, val = (s.strip() for s in d.split(":", 1))
        prop = prop.lower()
        if not re.fullmatch(r"-?[a-z][a-z-]*", prop) or not val:
            continue
        if _BAD_VALUE.search(val) or "<" in val:
            notes.append(f"removed unsafe CSS: {prop}")
            continue
        if prop == "position" and _BAD_POS.match(val):
            notes.append(f"removed position: {val}")
            continue
        out.append((prop, val))
    return out


def scope_css(css: str, scope: str, notes: list[str]) -> tuple[str, list[tuple[str, str]]]:
    """-> (scoped CSS text, all declarations). At-rules are dropped (fonts and pages belong to the document)."""
    rules, decls_all = [], []
    for sel, body in _split_rules(css):
        if not sel or sel.startswith("@"):
            if sel:
                notes.append(f"removed {sel.split()[0]}")
            continue
        decls = clean_decls(body, notes)
        if not decls:
            continue
        sels = []
        for s in sel.split(","):
            s = s.strip()
            if not s or re.search(r"[<{}\\]", s):
                continue
            s = re.sub(r"^(html|body|:root)\b\s*", "", s)
            sels.append(f"{scope} {s}".strip())
        if sels:
            decls_all += decls
            rules.append(", ".join(sels) + " { " + "; ".join(f"{p}: {v}" for p, v in decls) + " }")
    return "\n".join(rules), decls_all


# ------------------------------------------------------------------ value check
def _is_measured(v: float, allowed: set[float]) -> bool:
    return any(abs(v - a) <= LENGTH_TOLERANCE for a in allowed)


def value_check(decls: list[tuple[str, str]], facts: Facts) -> tuple[list[str], list[str], list[str]]:
    """-> (invented colours, invented font families, unmeasured lengths)."""
    colors, fams, lengths = set(), set(), []
    allowed_c = {c.upper() for c in facts.colors} | {"#FFFFFF"}     # white: the page itself
    for prop, val in decls:
        for h in _HEX.findall(val):
            hx = h.upper()
            if len(hx) == 4:
                hx = "#" + "".join(ch * 2 for ch in hx[1:])
            if hx[:7] not in allowed_c:
                colors.add(h)
        for name, hx in NAMED.items():
            if re.search(rf"\b{name}\b", val, re.I) and hx not in allowed_c:
                colors.add(name)
        if re.search(r"\brgba?\s*\(", val, re.I):
            colors.add(val[:30])
        if prop == "font-family":
            for f in val.split(","):
                f = f.strip().strip("'\"").lower()
                if f and f not in facts.families and f not in ("sans-serif", "serif", "monospace", "inherit"):
                    fams.add(f)
        if prop in ("font", "z-index", "font-weight", "line-height", "opacity", "flex", "flex-grow", "flex-shrink",
                    "order", "grid-column", "grid-row", "grid-area", "columns", "column-count"):
            continue
        for num, unit in _LEN.findall(_HEX.sub(" ", val)):
            u = unit.lower()
            if u in ("", "%", "em", "rem"):      # unitless and relative values say nothing about measurements
                continue
            v = abs(float(num)) * {"pt": 1, "px": 0.75, "mm": 72 / 25.4, "cm": 72 / 2.54, "in": 72}[u]
            if v and not _is_measured(v, facts.lengths):
                lengths.append(f"{prop}: {num}{unit}")
    return sorted(colors), sorted(fams), lengths


# ------------------------------------------------------------------ the whole answer
def check_answer(answer: str, facts: Facts, sid: str, truncated: bool) -> DesignCheck:
    text = convert._FENCE.sub("", (answer or "").strip())
    css = "\n".join(_STYLE.findall(text))
    body = _STYLE.sub("", text)
    notes: list[str] = []
    scope = f'[data-sec="{sid}"]'
    # inline styles are allowed (models like them); they get the same scrubbing and value check
    inline_decls: list[tuple[str, str]] = []

    def keep_class(c: str) -> bool:
        return bool(_CLASS_OK.match(c))

    def style_filter(style: str) -> str:
        d = clean_decls(style, notes)
        inline_decls.extend(d)
        return "; ".join(f"{p}: {v}" for p, v in d)

    t = convert.check(body, facts.words, facts.refs, truncated)
    clean, removed = convert.sanitize(body, keep_class=keep_class, style_filter=style_filter)
    scoped, decls = scope_css(css, scope, notes)
    reasons = list(t.reasons)
    if not css.strip() and not inline_decls:
        reasons.append("no CSS in the answer")
    bad_c, bad_f, lengths = value_check(decls + inline_decls, facts)
    if bad_c:
        reasons.append(f"colours that are not in the PDF: {' '.join(bad_c[:8])}")
    if bad_f:
        reasons.append(f"fonts that are not in the PDF: {', '.join(bad_f[:5])}")
    if lengths:
        notes.append(f"{len(lengths)} length(s) not taken from the facts: {', '.join(lengths[:8])}")
    if removed:
        notes.append(f"removed: {' '.join(sorted(set(removed)))[:200]}")
    return DesignCheck(not reasons, clean, scoped, reasons, notes + t.notes, t.invented, lengths)


def frame_html(inner: str, css: str, frame, cursor: float) -> str:
    """The section's own box: measured size, placed in the page flow like the code version."""
    x0, y0, x1, y1 = frame
    style = (f"position: relative; display: flow-root; margin-top: {y0 - cursor:.1f}pt; "
             f"width: {x1 - x0:.1f}pt; height: {y1 - y0:.1f}pt")
    css_tag = f"<style>{css}</style>" if css.strip() else ""
    return f'{css_tag}<div class="ai-frame" style="{style}">{inner}</div>'


def previous_for_prompt(css: str, inner: str, sid: str) -> str:
    """The previous attempt as the model wrote it: unscoped CSS, pictures as data-ref placeholders."""
    from .docops import for_prompt
    plain_css = css.replace(f'[data-sec="{sid}"] ', "")
    return f"<style>{plain_css}</style>{for_prompt(inner)}"


def esc(s: str) -> str:
    return _html.escape(s or "")
