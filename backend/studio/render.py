"""HTML -> PDF with Chromium (Playwright). Chosen in Phase 0 (see CLAUDE.md).

* One persistent browser per renderer (launch costs ~1 s); a fresh context per render.
* Locked down: JavaScript disabled, and every request is routed. Only the page itself and the
  template's own assets/ folder are served; everything else is aborted (no network, no file:,
  no other folders). Mapped images are already data: URIs from the binder.
* Table-of-contents numbers (data-toc-target) use passes: pass 1 puts an absolutely positioned
  marker "@@T<n>@@" at the start of each target (absolute = no effect on grid/flex/flow layout),
  reads the page each marker landed on, fills the numbers, and repeats until stable (max 3).
  The final render has no markers.
"""
from __future__ import annotations

import mimetypes
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pypdfium2 as pdfium

from .binder import css_string

ORIGIN = "http://studio.invalid"
_MARK = re.compile(r"@@T(\d+)@@")


class RenderError(RuntimeError):
    pass


@dataclass
class RenderResult:
    pdf: bytes
    pages: int
    seconds: float
    passes: int = 1
    toc_pages: dict[str, int] = field(default_factory=dict)
    blocked_requests: list[str] = field(default_factory=list)
    toc_missing: list[str] = field(default_factory=list)   # data-toc-target ids with no element in the page


def pdf_page_texts(pdf: bytes) -> list[str]:
    doc = pdfium.PdfDocument(pdf)
    try:
        out = []
        for page in doc:
            tp = page.get_textpage()
            out.append(tp.get_text_range())
            tp.close()
            page.close()
        return out
    finally:
        doc.close()


class ChromeRenderer:
    def __init__(self):
        self._pw = None
        self._browser = None

    # -------------------------------------------------------------- lifecycle
    def start(self) -> "ChromeRenderer":
        if self._browser is None:
            from playwright.sync_api import sync_playwright
            self._pw = sync_playwright().start()
            try:
                self._browser = self._pw.chromium.launch()
            except Exception as e:  # noqa: BLE001 - report a clear setup error
                self._pw.stop()
                self._pw = None
                raise RenderError(f"cannot start Chromium ({e}); run: python -m playwright install chromium") from None
        return self

    def close(self) -> None:
        if self._browser is not None:
            self._browser.close()
            self._pw.stop()
            self._browser = self._pw = None

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.close()

    @property
    def version(self) -> str:
        return self.start()._browser.version

    # -------------------------------------------------------------- one pass
    def _print(self, html: str, assets_dir: Path | None, blocked: list[str]) -> bytes:
        self.start()
        ctx = self._browser.new_context(java_script_enabled=False, service_workers="block",
                                        accept_downloads=False)
        assets_root = assets_dir.resolve() if assets_dir and assets_dir.is_dir() else None

        def handle(route):
            url = route.request.url
            parts = urlsplit(url)
            if f"{parts.scheme}://{parts.netloc}" == ORIGIN:
                path = unquote(parts.path)
                if path in ("/", "/index.html"):
                    return route.fulfill(status=200, body=html.encode("utf-8"),
                                         headers={"content-type": "text/html; charset=utf-8"})
                if assets_root and path.startswith("/assets/"):
                    target = (assets_root / path[len("/assets/"):]).resolve()
                    if target.is_file() and target.is_relative_to(assets_root):
                        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                        return route.fulfill(status=200, body=target.read_bytes(), headers={"content-type": ctype})
            blocked.append(url[:200])
            return route.abort()

        try:
            ctx.route("**/*", handle)
            page = ctx.new_page()
            page.goto(ORIGIN + "/index.html", wait_until="networkidle", timeout=60_000)
            # fonts referenced from CSS must be loaded before printing; CDP evaluate works with JS off
            page.evaluate("() => document.fonts.ready.then(() => document.fonts.size)")
            return page.pdf(prefer_css_page_size=True, print_background=True)
        finally:
            ctx.close()

    # -------------------------------------------------------------- public
    def render(self, html: str, assets_dir: Path | None = None, toc_targets: list[str] | None = None) -> RenderResult:
        t0 = time.perf_counter()
        blocked: list[str] = []
        targets = list(dict.fromkeys(toc_targets or []))
        passes = 0
        numbers: dict[str, int] = {}
        if targets:
            for _ in range(3):
                passes += 1
                pdf = self._print(_with_markers(_fill_toc(html, numbers), targets), assets_dir, blocked)
                found = _find_markers(pdf, targets)
                if found == numbers:
                    break
                numbers = found
        passes += 1
        missing = [t for t in targets if t not in numbers]
        pdf = self._print(_fill_toc(html, numbers, final=True), assets_dir, blocked)
        doc = pdfium.PdfDocument(pdf)
        n = len(doc)
        doc.close()
        return RenderResult(pdf, n, round(time.perf_counter() - t0, 2), passes, numbers,
                            sorted(set(blocked)), missing)


def _with_markers(html: str, targets: list[str]) -> str:
    css = "".join(
        f'[id={css_string(t)}] {{ position: relative; }} '
        f'[id={css_string(t)}]::before {{ content: "@@T{i}@@"; position: absolute; top: 0; left: 0; '
        f'font: 5px monospace; color: #000; white-space: nowrap; }}\n'
        for i, t in enumerate(targets))
    return html.replace("</head>", f"<style id=\"studio-toc-markers\">{css}</style></head>", 1)


def _find_markers(pdf: bytes, targets: list[str]) -> dict[str, int]:
    found: dict[str, int] = {}
    for page_no, text in enumerate(pdf_page_texts(pdf), 1):
        for m in _MARK.finditer(text.replace("\r", "").replace("\n", "")):
            i = int(m.group(1))
            if i < len(targets) and targets[i] not in found:
                found[targets[i]] = page_no
    return found


def _fill_toc(html: str, numbers: dict[str, int], final: bool = False) -> str:
    """Fill <… data-toc-target="#id">000</…> placeholders written by the binder. In the final
    render a target that was never found prints an en dash, never the 000 placeholder."""
    def sub(m):
        target = m.group(2).lstrip("#")
        n = numbers.get(target)
        return m.group(1) + (str(n) if n is not None else ("–" if final else "000")) + m.group(3)
    return re.sub(r'(<[^>]*\bdata-toc-target="([^"]*)"[^>]*>)(?:000|\d+)(</)', sub, html)
