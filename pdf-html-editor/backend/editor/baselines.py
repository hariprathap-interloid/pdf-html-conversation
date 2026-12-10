"""Put every text block's first baseline exactly where the PDF has it.

The PDF places text by its baseline. Where a browser puts the baseline inside a line box depends on the
font it really uses and on how it rounds that font's ascent and descent to whole pixels, so it cannot be
predicted reliably from the font files. Instead the document is laid out once in Chrome (the same engine
that shows it in the editor and prints the PDF), each block marked data-bl="<pt below its top>" is
measured, and the difference is applied as position: relative; top (the glyphs move, the layout does not,
so the page keeps flowing like before).

data-bl is the PDF baseline in pt below the page's top edge, not below the element: errors in where the
flow put the element (borders, rounding that adds up down the page) are corrected too, and never cascade.
Header/footer slots are moved with padding-top, the only offset Chrome's @page margin boxes honour.
"""
from __future__ import annotations

import re
import uuid
from pathlib import Path

import lxml.html

MIN_SHIFT = 0.05   # pt

_MEASURE = """() => {
  const out = [];
  for (const el of document.querySelectorAll('[data-bl]')) {
    el.style.removeProperty('top');
    if (el.style.position === 'relative') el.style.removeProperty('position');
    if (el.dataset.slot) { el.style.removeProperty('padding-top'); el.style.removeProperty('padding-bottom'); }
    // data-bl is measured from the top of the page sheet, which is the PDF page's top edge both on
    // screen (sheet padding = page margins) and in print
    const sheet = el.closest('section.page');
    if (!sheet) { out.push(0); continue; }
    const probe = document.createElement('span');
    probe.style.cssText = 'display:inline-block;width:0;height:0;vertical-align:baseline';
    el.insertBefore(probe, el.firstChild);
    const at = (probe.getBoundingClientRect().top - sheet.getBoundingClientRect().top) * 0.75;
    probe.remove();
    out.push(parseFloat(el.dataset.bl) - at);
  }
  return out;
}"""


def measure(doc: str, files_dir: Path) -> list[float]:
    """Shift (pt) each [data-bl] element needs, in document order."""
    from playwright.sync_api import sync_playwright

    tmp = files_dir / f".align-{uuid.uuid4().hex[:8]}.html"
    tmp.write_text(doc, encoding="utf-8")
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                page = browser.new_page()
                page.route(re.compile(r"^https?://"), lambda r: r.abort())   # the document is local only
                page.goto(tmp.resolve().as_uri(), wait_until="load")
                page.evaluate("() => document.fonts.ready.then(() => 1)")
                return [float(v) for v in page.evaluate(_MEASURE)]
            finally:
                browser.close()
    finally:
        tmp.unlink(missing_ok=True)


_POS = re.compile(r";?\s*(position\s*:\s*relative|(?<![\w-])top\s*:\s*[-\d.]+pt)\s*", re.I)
_PAD = re.compile(r";?\s*padding-(top|bottom)\s*:\s*[-\d.]+pt\s*", re.I)


def apply(doc: str, shifts: list[float]) -> tuple[str, int]:
    root = lxml.html.document_fromstring(doc)
    els = [el for el in root.iter() if isinstance(el.tag, str) and el.get("data-bl") is not None]
    if len(els) != len(shifts):
        raise ValueError(f"baseline alignment: {len(els)} blocks but {len(shifts)} measurements")
    moved = 0
    for el, d in zip(els, shifts):
        if el.get("data-slot") is not None:
            # header/footer slots become @page margin boxes in print, where relative offsets do not
            # apply: the text is moved away from the page edge it hangs from with padding instead
            # (a header from the top edge, a footer up from the bottom edge)
            style = _PAD.sub("; ", el.get("style") or "").strip("; ").strip()
            from_bottom = "vertical-align: bottom" in style
            pad = f"padding-bottom: {max(0.0, -d):.2f}pt" if from_bottom else f"padding-top: {max(0.0, d):.2f}pt"
            el.set("style", f"{style}; {pad}" if style else pad)
            moved += abs(d) >= MIN_SHIFT
            continue
        style = _POS.sub("; ", el.get("style") or "").strip("; ").strip()
        if abs(d) >= MIN_SHIFT:
            style = f"{style}; position: relative; top: {d:.2f}pt" if style else f"position: relative; top: {d:.2f}pt"
            moved += 1
        el.set("style", style)
    return lxml.html.tostring(root, doctype="<!DOCTYPE html>", encoding="unicode") + "\n", moved


def align(doc: str, files_dir: Path) -> tuple[str, int]:
    """-> (document with baselines on the PDF's, number of blocks moved)."""
    if "data-bl=" not in doc:
        return doc, 0
    return apply(doc, measure(doc, files_dir))
