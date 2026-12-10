"""Clean a whole document coming back from the editor (visual mode, HTML source mode, or the agent).

The document is shown in a sandboxed iframe and printed by Chrome with JavaScript off and every
outside request blocked, so this is defence in depth: no scripts, no event handlers, no javascript:
URLs, no frames/objects, nothing loaded from outside the project's files (assets/… or data: images).
Editor-only attributes (data-eid, contenteditable) are removed so they never reach the saved file.
"""
from __future__ import annotations

import re

import lxml.html

_DROP = ("script", "iframe", "object", "embed", "frame", "frameset", "applet", "base", "form", "input", "button",
         "textarea", "select")
_URL_ATTRS = ("src", "href", "srcset", "poster", "background", "action", "formaction", "xlink:href")
_SAFE_URL = re.compile(r"^(assets/|data:image/(png|jpe?g|gif|webp);|#)", re.I)
_CSS_URL = re.compile(r"url\(\s*(['\"]?)(?!assets/|data:image/|#)([^)'\"]*)\1\s*\)", re.I)
_EDITOR_ATTRS = ("data-eid", "contenteditable", "data-editor-selected", "spellcheck")
# lxml lower-cases attribute names; SVG needs these back in camelCase
_SVG_CASE = {"viewbox": "viewBox", "preserveaspectratio": "preserveAspectRatio", "gradientunits": "gradientUnits",
             "textlength": "textLength", "lengthadjust": "lengthAdjust"}


def clean_document(text: str) -> tuple[str, list[str]]:
    removed: list[str] = []
    if not text or not text.strip():
        raise ValueError("the document is empty")
    try:
        doc = lxml.html.document_fromstring(text)
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"the document is not parseable HTML ({type(e).__name__})") from None
    for el in list(doc.iter()):
        if not isinstance(el.tag, str):
            continue
        tag = el.tag.lower()
        if tag in _DROP or (tag == "meta" and (el.get("http-equiv") or "").lower() == "refresh") or (
                tag == "link" and (el.get("rel") or "").lower() != "icon"):
            removed.append(f"<{tag}>")
            el.drop_tree()
            continue
        for a in list(el.attrib):
            low = a.lower()
            if low.startswith("on"):
                removed.append(f"@{low}")
                del el.attrib[a]
            elif low in _EDITOR_ATTRS:
                del el.attrib[a]
            elif low in _URL_ATTRS:
                v = (el.attrib[a] or "").strip()
                if v and not _SAFE_URL.match(v):
                    removed.append(f"{low}={v[:60]}")
                    del el.attrib[a]
            elif low == "style" and _CSS_URL.search(el.attrib[a] or ""):
                removed.append("outside url() in style")
                el.attrib[a] = _CSS_URL.sub("none", el.attrib[a])
        if tag == "style" and el.text:
            css = el.text
            if "@import" in css.lower() or _CSS_URL.search(css):
                removed.append("outside url()/@import in <style>")
                css = re.sub(r"@import[^;]*;", "", css, flags=re.I)
                el.text = _CSS_URL.sub("none", css)
    out = lxml.html.tostring(doc, encoding="unicode", doctype="<!DOCTYPE html>")
    for low, camel in _SVG_CASE.items():
        out = re.sub(rf"\b{low}=", f"{camel}=", out)
    return out, removed
