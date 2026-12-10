"""Surgical changes to the master document: replace the sections of one unit, read one section back.

The document may have been edited by the user while a job ran, so a job never re-assembles the whole
file: it swaps only the <div class="sec" data-sec=…> elements it owns and leaves everything else as is.
"""
from __future__ import annotations

import re

import lxml.html

_DOCTYPE = "<!DOCTYPE html>"


def _parse(doc: str):
    return lxml.html.document_fromstring(doc)


def _dump(root) -> str:
    return lxml.html.tostring(root, doctype=_DOCTYPE, encoding="unicode") + "\n"


def _fragment(html_text: str) -> list:
    """Parse a fragment into nodes (text before the first element is kept as a <span>)."""
    wrap = lxml.html.fragment_fromstring(html_text or "", create_parent="div")
    nodes = list(wrap)
    if wrap.text and wrap.text.strip():
        span = lxml.html.Element("span")
        span.text = wrap.text
        nodes.insert(0, span)
    return nodes


def sections_of(doc: str) -> dict[str, dict]:
    """sid -> {page, src, html} for every section element in the document."""
    out = {}
    for el in _parse(doc).iter("div"):
        sid = el.get("data-sec")
        if not sid:
            continue
        page_el = next((a for a in el.iterancestors("section") if a.get("data-page")), None)
        inner = (el.text or "") + "".join(lxml.html.tostring(c, encoding="unicode") for c in el)
        out[sid] = {"page": page_el.get("data-page") if page_el is not None else None,
                    "src": el.get("data-src") or "code", "html": inner}
    return out


def replace_unit(doc: str, old_sids: list[str], new_sid: str | None, html_text: str, src: str) -> tuple[str, bool]:
    """Replace the sections `old_sids` by one section (or, with new_sid None, by sections parsed from
    html_text that already carry data-sec). Returns (document, whether anything was found)."""
    root = _parse(doc)
    found = [el for el in root.iter("div") if el.get("data-sec") in old_sids]
    if not found:
        return doc, False
    first = found[0]
    parent = first.getparent()
    idx = parent.index(first)
    tail = found[-1].tail
    for el in found:
        el.getparent().remove(el)
    if new_sid is None:
        new_nodes = _fragment(html_text)
    else:
        sec = lxml.html.Element("div")
        sec.set("class", "sec ai" if src == "ai" else "sec")
        sec.set("data-sec", new_sid)
        sec.set("data-src", src)
        nodes = _fragment(html_text)
        for n in nodes:
            sec.append(n)
        new_nodes = [sec]
    for i, n in enumerate(new_nodes):
        parent.insert(idx + i, n)
    if new_nodes:
        new_nodes[-1].tail = tail
    return _dump(root), True


def section_wrapper(sid: str, html_text: str, src: str) -> str:
    cls = "sec ai" if src == "ai" else "sec"
    return f'<div class="{cls}" data-sec="{sid}" data-src="{src}">{html_text}</div>'


_IMG_REF = re.compile(r'<img\b[^>]*?data-ref="([^"]+)"[^>]*>', re.I)


def for_prompt(fragment: str) -> str:
    """Shrink stored HTML for the model: pictures become bare data-ref placeholders."""
    return _IMG_REF.sub(lambda m: f'<img data-ref="{m.group(1)}">', fragment)
