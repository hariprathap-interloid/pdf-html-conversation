"""Bind JSON data into a template (see docs/template-spec.md).

bind(template_html, data, ...) -> BindResult(html, warnings, toc_targets)

* Generic: the binder knows the data-* contract, nothing about any client or PDF.
* Values go in as text/attributes through lxml's serializer, so they are HTML-escaped.
* Large generated content (chart SVG, image data URIs) is NOT put in the lxml tree: the tree
  gets a per-run random token, and the content is substituted after serialization. lxml's
  HTML4-era parser lower-cases SVG attributes such as viewBox, so SVG never passes through it.
* data-region elements become @page margin-box CSS (Chrome has no running elements), with
  values CSS-escaped.
* Never fails on data: problems become warnings. Template mistakes raise TemplateError.
"""
from __future__ import annotations

import copy
import re
import secrets
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

import lxml.html
from lxml import etree

from . import charts
from .formats import FormatError, format_value
from .images import ImageFetcher
from .paths import MISSING, PathError, Scope, describe, resolve


class TemplateError(ValueError):
    """The template breaks the contract (bad path syntax, chart JSON, format option ...)."""


@dataclass
class Warning:
    level: str            # "warning" | "info"
    code: str
    path: str
    component: str
    message: str

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class BindResult:
    html: str
    warnings: list[Warning]
    toc_targets: list[str] = field(default_factory=list)   # ids referenced by data-toc-target


BASE_CSS = """
/* studio base: layout guarantees for every template */
[data-studio-item] { break-inside: avoid; }
table thead { display: table-header-group; }
table tr { break-inside: avoid; }
[data-break="before"] { break-before: page; }
[data-break="after"] { break-after: page; }
[data-break="avoid"] { break-inside: avoid; }
img[data-fit="cover"] { object-fit: cover; }
img[data-fit="contain"] { object-fit: contain; }
img[data-image-failed] {
  background: repeating-linear-gradient(135deg, #e9ecef 0 6px, #f8f9fa 6px 12px);
  outline: 1px solid #dee2e6; outline-offset: -1px;
}
[data-chart] svg { display: block; }
html { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
"""

SLOTS = ("left", "center", "right")
_PAGE_NAME = re.compile(r"^[A-Za-z][\w-]{0,63}$")
_SAFE_SLOT_PROPS = re.compile(
    r"^(font(-[a-z]+)?|color|letter-spacing|text-transform|text-align|vertical-align|white-space|"
    r"line-height|padding(-[a-z]+)?|margin(-[a-z]+)?|background-color|border(-[a-z]+)*|width|height|opacity)$")
_URL_IN_CSS = re.compile(r"url\s*\(|expression\s*\(|@import|\\", re.I)


def css_string(text: str) -> str:
    """Escape text for a CSS "string": quotes, backslashes, newlines and control characters."""
    out = []
    for ch in text:
        o = ord(ch)
        if ch in '"\\':
            out.append("\\" + ch)
        elif o < 0x20 or o == 0x7F or ch in "  ":
            out.append(f"\\{o:x} ")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def _safe_inline_style(style: str) -> str:
    """Keep only presentational declarations (no url(), no escapes) for margin boxes."""
    keep = []
    for decl in style.split(";"):
        if ":" not in decl:
            continue
        prop, val = decl.split(":", 1)
        prop, val = prop.strip().lower(), val.strip()
        if _SAFE_SLOT_PROPS.match(prop) and val and not _URL_IN_CSS.search(val):
            keep.append(f"{prop}: {val}")
    return "; ".join(keep)


class _Binder:
    def __init__(self, data: Any, fetcher: ImageFetcher | None, debug_markers: bool):
        self.root_scope = Scope(data)
        self.fetcher = fetcher
        self.debug = debug_markers
        self.warnings: list[Warning] = []
        self.nonce = secrets.token_hex(8)
        self.slots: dict[str, str] = {}
        self.chart_style: dict[str, Any] = {}
        self.toc_targets: list[str] = []
        self.page_names: set[str] = set()
        self._item_counter = 0
        self.aliases: dict[str, str] = {}

    # ------------------------------------------------------------ helpers
    def warn(self, level, code, path, component, message):
        self.warnings.append(Warning(level, code, path, component, message))

    def slot(self, content: str) -> str:
        # closed token: "…-1" must never be a prefix of "…-10" (that bug pasted a photo into a chart)
        key = f"studio-slot-{self.nonce}-{len(self.slots)}-end"
        self.slots[key] = content
        return key

    def value(self, path: str, scope: Scope, component: str) -> Any:
        try:
            return resolve(path, scope)
        except PathError as e:
            raise TemplateError(f"{component}: {e}") from None

    def formatted(self, el, scope: Scope, component: str = "field") -> str | None:
        """Resolve + format a data-field element. None = render the empty text."""
        path = el.get("data-field")
        v = self.value(path, scope, component)
        where = describe(path, scope)
        if v is MISSING:
            optional = el.get("data-optional") is not None
            self.warn("info" if optional else "warning", "missing-path", where, component, f"no data at {where}")
            return None
        if v is None:
            self.warn("info", "null-value", where, component, f"{where} is null")
            return None
        dec = el.get("data-decimals")
        currency = el.get("data-currency", "USD")
        if el.get("data-currency-field"):
            cur = self.value(el.get("data-currency-field"), scope, component)
            if isinstance(cur, str) and cur.strip():
                currency = cur.strip()
            else:
                self.warn("info", "currency-default", describe(el.get("data-currency-field"), scope), component,
                          f"no currency code in data; using {currency}")
        try:
            text, problem = format_value(
                v, el.get("data-format", "text"),
                decimals=int(dec) if dec not in (None, "") else None,
                currency=currency,
                percent_scale=el.get("data-percent-scale", "fraction"),
                date_format=el.get("data-date-format", "%Y-%m-%d"),
                use_compact=el.get("data-compact", "false").lower() == "true")
        except (FormatError, ValueError) as e:
            raise TemplateError(f"{component} {path!r}: {e}") from None
        if problem:
            self.warn("warning", "format-failed", where, component, problem)
        return text

    # ------------------------------------------------------------ sanitizing
    def sanitize(self, doc) -> None:
        for bad in doc.xpath("//script|//iframe|//object|//embed|//base|//meta[@http-equiv]"):
            self.warn("warning", "unsafe-removed", bad.tag, "template", f"<{bad.tag}> removed from template")
            bad.drop_tree()
        for el in doc.iter(etree.Element):
            for attr in list(el.attrib):
                low = attr.lower()
                val = el.attrib[attr]
                if low.startswith("on") or (low in ("href", "src", "action", "formaction", "xlink:href")
                                            and val.strip().lower().startswith(("javascript:", "vbscript:"))):
                    del el.attrib[attr]
                    self.warn("warning", "unsafe-removed", attr, "template", f"{attr} removed from <{el.tag}>")

    # ------------------------------------------------------------ tree walk
    def process(self, el, scope: Scope) -> None:
        if not isinstance(el.tag, str):  # comments, processing instructions
            return
        if el.get("data-repeat") is not None:
            self.repeat(el, scope)
            return
        if el.get("data-field") is not None:
            text = self.formatted(el, scope)
            for child in list(el):
                el.remove(child)
            el.text = text if text is not None else el.get("data-empty", "")
            return
        if el.get("data-image") is not None:
            self.image(el, scope)
            return
        if el.get("data-chart") is not None:
            self.chart(el, scope)
            return
        if el.get("data-toc-target") is not None:
            target = el.get("data-toc-target").lstrip("#")
            if not target:
                raise TemplateError("data-toc-target needs '#id'")
            self.toc_targets.append(target)
            for child in list(el):
                el.remove(child)
            el.text = "000"  # width placeholder; the renderer fills the page number
            return
        if el.get("data-page") is not None and el.get("data-region") is None:
            name = el.get("data-page")
            if not _PAGE_NAME.match(name):
                raise TemplateError(f"data-page {name!r}: use letters, digits, '-' or '_', starting with a letter")
            self.page_names.add(name)
        for child in list(el):
            self.process(child, scope)

    def repeat(self, el, scope: Scope) -> None:
        path = el.get("data-repeat")
        if el.get("data-repeat-self") is not None:
            self.repeat_self(el, scope)
            return
        items = self.value(path, scope, "repeat")
        where = describe(path, scope)
        template_children = [c for c in el if isinstance(c.tag, str)]
        if not template_children:
            raise TemplateError(f"data-repeat {path!r} has no child element to repeat")
        for c in list(el):
            el.remove(c)
        el.text = None
        if items is MISSING:
            self.warn("warning", "missing-path", where, "repeat", f"no list at {where}")
            items = []
        elif items is None:
            self.warn("info", "null-value", where, "repeat", f"{where} is null")
            items = []
        elif not isinstance(items, list):
            self.warn("warning", "not-an-array", where, "repeat", f"{where} is not a list; shown as one item")
            items = [items]
        if not items and el.get("data-empty"):
            first = copy.deepcopy(template_children[0])
            for c in list(first):
                first.remove(c)
            first.text = el.get("data-empty")
            if first.tag == "tr":  # an empty-message row spans the whole table
                first.text = None
                td = etree.SubElement(first, "td", colspan="999")
                td.text = el.get("data-empty")
            first.set("data-studio-empty", "")
            el.append(first)
            return
        for i, item in enumerate(items):
            sub = scope.child(item, i)
            copies = []
            for tc in template_children:
                clone = copy.deepcopy(tc)
                clone.set("data-studio-item", "")
                self.process(clone, sub)
                el.append(clone)
                copies.append(clone)
            if self.debug:
                self._mark_item(copies)

    def repeat_self(self, el, scope: Scope) -> None:
        """data-repeat-self: the element itself is copied once per item, as siblings
        (table cells per year, list items ...). Contents are bound relative to each item."""
        path = el.get("data-repeat")
        items = self.value(path, scope, "repeat")
        where = describe(path, scope)
        if items is MISSING:
            self.warn("warning", "missing-path", where, "repeat", f"no list at {where}")
            items = []
        elif items is None:
            self.warn("info", "null-value", where, "repeat", f"{where} is null")
            items = []
        elif not isinstance(items, list):
            self.warn("warning", "not-an-array", where, "repeat", f"{where} is not a list; shown as one item")
            items = [items]
        tail = el.tail
        anchor = el
        for i, item in enumerate(items):
            clone = copy.deepcopy(el)
            for a in ("data-repeat", "data-repeat-self", "data-empty"):
                clone.attrib.pop(a, None)
            clone.set("data-studio-item", "")
            clone.tail = None
            self.process(clone, scope.child(item, i))
            anchor.addnext(clone)
            anchor = clone
        anchor.tail = tail if anchor is not el else anchor.tail
        if not items and el.get("data-empty"):
            for c in list(el):
                el.remove(c)
            el.text = el.get("data-empty")
            for a in ("data-repeat", "data-repeat-self", "data-empty"):
                el.attrib.pop(a, None)
            return
        el.getparent().remove(el) if items else el.drop_tree()

    def _mark_item(self, copies) -> None:
        """Debug renders only: tokens at the first and last text of one item, so checks can verify
        that the item was not split across pages, for any template."""
        self._item_counter += 1
        n = self._item_counter

        def host(el, last):
            # text directly inside table structure would be moved out of the table by the parser
            while el.tag in ("tr", "tbody", "thead", "tfoot", "table"):
                kids = [c for c in el if isinstance(c.tag, str)]
                if not kids:
                    return None
                el = kids[-1] if last else kids[0]
            return el

        start, end = host(copies[0], False), host(copies[-1], True)
        if start is None or end is None:
            return
        start.text = f"[[S{n}]]" + (start.text or "")
        # the end marker goes inside the item's last visible text (a marker after it could be
        # clipped by overflow:hidden cards); fall back to the end of the item
        texts = [e for e in end.iter(etree.Element) if (e.text or "").strip()]
        if texts:
            texts[-1].text = texts[-1].text + f"[[E{n}]]"
        elif len(end):
            end[-1].tail = (end[-1].tail or "") + f"[[E{n}]]"
        else:
            end.text = (end.text or "") + f"[[E{n}]]"

    def image(self, el, scope: Scope) -> None:
        path = el.get("data-image")
        url = self.value(path, scope, "image")
        where = describe(path, scope)
        if el.tag != "img":
            raise TemplateError(f"data-image must be on an <img>, found <{el.tag}>")
        el.attrib.pop("src", None)
        failure = None
        if url is MISSING:
            failure = ("warning", "missing-path", f"no image URL at {where}")
        elif url is None or url == "":
            failure = ("info", "null-value", f"{where} is empty")
        elif self.fetcher is None:
            failure = ("warning", "image-failed", "image fetching is disabled")
        else:
            edge = el.get("data-max-px")
            res = self.fetcher.get(str(url), int(edge) if edge and edge.isdigit() else None)
            if res.data_uri:
                el.set("src", self.slot(res.data_uri))
                return
            failure = ("warning", "image-failed", f"{res.error} ({str(url)[:120]})")
        self.warn(failure[0], failure[1], where, "image", failure[2])
        el.set("data-image-failed", "")
        # a 1x1 transparent GIF keeps <img> a replaced element, so width/height CSS still apply
        el.set("src", "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")

    def chart(self, el, scope: Scope) -> None:
        try:
            res = charts.render_chart(el.get("data-chart"), scope, self.chart_style, self.aliases)
        except charts.ChartConfigError as e:
            raise TemplateError(f"data-chart: {e}") from None
        for code, path, msg in res.warnings:
            self.warn("info" if code == "chart-null-category" else "warning", code, path, "chart", msg)
        for c in list(el):
            el.remove(c)
        el.text = self.slot(res.svg) if res.svg else None
        if not res.svg:
            el.set("data-chart-empty", "")

    # ------------------------------------------------------------ regions -> @page CSS
    def regions(self, doc) -> str:
        rules: dict[str, list[str]] = {}
        for reg in doc.xpath("//*[@data-region]"):
            role = reg.get("data-region")
            page = reg.get("data-page")
            if role in ("body",):
                continue
            if role not in ("header", "footer"):
                raise TemplateError(f"data-region must be header, footer or body; got {role!r}")
            if page is not None and not _PAGE_NAME.match(page):
                raise TemplateError(f"data-page {page!r}: use letters, digits, '-' or '_'")
            selector = f"@page {page}" if page else "@page"
            edge = "top" if role == "header" else "bottom"
            region_style = _safe_inline_style(reg.get("style", ""))
            for slot_el in reg.xpath(".//*[@data-slot]"):
                pos = slot_el.get("data-slot")
                if pos not in SLOTS:
                    raise TemplateError(f"data-slot must be left, center or right; got {pos!r}")
                decls = [d for d in (region_style, _safe_inline_style(slot_el.get("style", ""))) if d]
                content = self.slot_content(slot_el)
                rules.setdefault(selector, []).append(f"@{edge}-{pos} {{ {content}; {'; '.join(decls)} }}")
            reg.drop_tree()
        return "\n".join(f"{sel} {{ {' '.join(boxes)} }}" for sel, boxes in rules.items())

    def slot_content(self, slot_el) -> str:
        img = slot_el.xpath(".//img")
        if img:
            im = img[0]
            if im.get("data-image") is not None:
                url = self.value(im.get("data-image"), self.root_scope, "image")
                res = self.fetcher.get(str(url)) if (self.fetcher and isinstance(url, str) and url) else None
                if not res or not res.data_uri:
                    self.warn("warning", "image-failed", im.get("data-image"), "region",
                              f"header/footer image failed: {res.error if res else 'no URL'}")
                    return 'content: ""'
                src = res.data_uri
            else:
                src = im.get("src", "")
                if not src.startswith(("assets/", "data:image/")):
                    raise TemplateError("header/footer <img> src must be under assets/ or a data:image URI")
            h = im.get("height") or "100%"
            return (f'content: ""; background: url({css_string(src)}) no-repeat left center / contain; '
                    f'width: {im.get("width", "120")}px; height: {h if h.endswith("%") else h + "px"}')
        parts: list[str] = []

        def walk(node, top=False):
            if node.get("data-page-number") is not None:
                kind = node.get("data-page-number")
                if kind not in ("page", "pages"):
                    raise TemplateError("data-page-number must be 'page' or 'pages'")
                style = "decimal-leading-zero" if node.get("data-pad") == "2" else "decimal"
                parts.append(f"counter({kind}, {style})" if style != "decimal" else f"counter({kind})")
                if not top and node.tail:
                    parts.append(css_string(node.tail))
                return
            if node.get("data-field") is not None:
                text = self.formatted(node, self.root_scope, "region")
                parts.append(css_string(text if text is not None else node.get("data-empty", "")))
                if not top and node.tail:
                    parts.append(css_string(node.tail))
                return
            if node.text:
                parts.append(css_string(node.text))
            for child in node:
                if isinstance(child.tag, str):
                    walk(child)
                elif child.tail:
                    parts.append(css_string(child.tail))
            if not top and node.tail:
                parts.append(css_string(node.tail))

        walk(slot_el, top=True)
        joined = " ".join(p for p in parts if p != '""') or '""'
        return f"content: {joined}"

    def page_css(self) -> str:
        return "\n".join(f'[data-page="{n}"] {{ page: {n}; }}' for n in sorted(self.page_names))


def bind(template_html: str, data: Any, *, fetcher: ImageFetcher | None = None,
         debug_markers: bool = False, font_aliases: list[dict] | None = None) -> BindResult:
    """font_aliases: [{alias, real, src, weight, style}] from pipeline.font_aliases(). Charts are
    measured and drawn with the real family name, and Chrome gets an @font-face for it too."""
    b = _Binder(data, fetcher, debug_markers)
    b.aliases = {a["alias"]: a["real"] for a in (font_aliases or [])}
    try:
        doc = lxml.html.document_fromstring(template_html)
    except (etree.ParserError, ValueError) as e:
        raise TemplateError(f"template is not parseable HTML: {e}") from None
    b.sanitize(doc)
    css_text = "\n".join(s.text or "" for s in doc.xpath("//style"))
    b.chart_style = charts.style_from_css(css_text)
    for key in ("font", "labelFont"):
        if b.chart_style.get(key) in b.aliases:
            b.chart_style[key] = b.aliases[b.chart_style[key]]
    region_css = b.regions(doc)
    body = doc.find("body")
    b.process(body if body is not None else doc, b.root_scope)

    head = doc.find("head")
    if head is None:
        head = etree.Element("head")
        doc.insert(0, head)
    if head.find("meta[@charset]") is None:
        head.insert(0, etree.Element("meta", charset="utf-8"))
    # base CSS before the template's own <style> (the template may override it);
    # page names and header/footer regions after it, so the bound regions apply
    base = etree.Element("style", id="studio-base")
    base.text = BASE_CSS
    first_style = head.find("style")
    if first_style is not None:
        first_style.addprevious(base)
    else:
        head.append(base)
    gen = etree.SubElement(head, "style", id="studio-generated")
    real_faces = "".join(
        f'@font-face {{ font-family: {css_string(a["real"])}; src: url({css_string(a["src"])}); '
        f'font-weight: {a["weight"]}; font-style: {a["style"]}; }}\n'
        for a in (font_aliases or []) if re.fullmatch(r"[\w\s-]+", a["real"]) and re.fullmatch(r"[\w./-]+", a["src"]))
    gen.text = "\n" + real_faces + b.page_css() + "\n" + region_css + "\n"

    out = lxml.html.tostring(doc, doctype="<!DOCTYPE html>", encoding="unicode", method="html")
    # one pass: inserted content is never re-scanned for tokens
    token = re.compile(rf"studio-slot-{b.nonce}-\d+-end")
    out = token.sub(lambda m: b.slots[m.group(0)], out)
    return BindResult(out, b.warnings, b.toc_targets)


def summarize(warnings: list[Warning]) -> dict[str, int]:
    out: dict[str, int] = {}
    for w in warnings:
        out[w.code] = out.get(w.code, 0) + 1
    return out
