"""Step 5: render the AI's HTML in Chromium and compare it with the PDF image.

Two scores, both 0..1 (lower is better):
- layout: both images shrunk 8x, so text turns into grey blocks. This sees
  wrong positions, sizes, colours and missing boxes, and ignores font details.
- detail: full-size difference after a light blur. Font shape and exact
  letter positions show up here.
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageChops, ImageFilter


PART_DOC = """<!doctype html><html><head><meta charset="utf-8"><base href="{base}">
<style>html,body{{margin:0;padding:0;background:#fff}}
#part{{position:relative;width:{w}pt;height:{h}pt;overflow:hidden;font-family:Arial,Helvetica,sans-serif;box-sizing:border-box;padding:{pad}}}
#part *{{box-sizing:border-box}}
{css}</style></head><body><div id="part">{html}</div></body></html>"""


class Renderer:
    """Owns one Chromium. Must be created and used on one thread."""

    def __init__(self, dpi: int):
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch()
        self._ctx = self._browser.new_context(device_scale_factor=dpi / 96)
        self._page = self._ctx.new_page()

    def render(self, doc_path: Path, w_pt: float, h_pt: float, out: Path) -> Image.Image:
        self._page.set_viewport_size({"width": int(w_pt * 96 / 72) + 2, "height": int(h_pt * 96 / 72) + 2})
        self._page.goto(doc_path.resolve().as_uri())
        self._page.wait_for_load_state("load")
        self._page.locator("#part").screenshot(path=str(out))
        return Image.open(out).convert("RGB")

    def pdf(self, html_path: Path, out_pdf: Path):
        self._page.goto(html_path.resolve().as_uri())
        self._page.pdf(path=str(out_pdf), prefer_css_page_size=True, print_background=True)

    def close(self):
        try:
            self._browser.close()
        finally:
            self._pw.stop()


def _ink(img: Image.Image) -> Image.Image:
    """Pixels that are not near-white."""
    g = ImageChops.invert(img.convert("L"))
    return g.point(lambda v: 255 if v > 40 else 0)


def compare(pdf_img: Image.Image, html_img: Image.Image, overlay_out: Path) -> dict:
    if html_img.size != pdf_img.size:
        html_img = html_img.resize(pdf_img.size)
    W, H = pdf_img.size

    small = (max(1, W // 8), max(1, H // 8))
    a, b = pdf_img.resize(small, Image.BOX), html_img.resize(small, Image.BOX)
    layout = _mean_diff(a, b)

    a2, b2 = pdf_img.filter(ImageFilter.GaussianBlur(1.2)), html_img.filter(ImageFilter.GaussianBlur(1.2))
    detail = _mean_diff(a2, b2)

    # overlay: grey = in both, cyan = only in the PDF, red = only in the HTML
    ia, ib = _ink(pdf_img), _ink(html_img)
    only_a = ImageChops.subtract(ia, ib)
    only_b = ImageChops.subtract(ib, ia)
    both = ImageChops.multiply(ia, ib)
    ov = Image.new("RGB", (W, H), "white")
    ov.paste((190, 190, 190), mask=both)
    ov.paste((0, 170, 210), mask=only_a)
    ov.paste((230, 40, 40), mask=only_b)
    ov.save(overlay_out)

    ink_px = max(1, sum(1 for v in ImageChops.lighter(ia, ib).getdata() if v))
    off_px = sum(1 for v in ImageChops.lighter(only_a, only_b).getdata() if v)
    return {
        "layout": round(layout, 4),
        "detail": round(detail, 4),
        "ink_off": round(off_px / ink_px, 4),   # share of ink that is in only one of the two
    }


def _mean_diff(a: Image.Image, b: Image.Image) -> float:
    d = ImageChops.difference(a.convert("RGB"), b.convert("RGB")).convert("L")
    hist = d.histogram()
    total = sum(hist) or 1
    return sum(i * c for i, c in enumerate(hist)) / total / 255


def verdict(scores: dict) -> str:
    """'matches' | 'close' | 'different' from the comparison scores."""
    # Provisional thresholds. First measurements (qwen2.5vl:7b, sample PDF):
    # header bar layout 0.34-0.47 (clearly wrong); table layout 0.084 (right structure, text 2x too big).
    if scores["layout"] <= 0.02 and scores["ink_off"] <= 0.35:
        return "matches"
    if scores["layout"] <= 0.05:
        return "close"
    return "different"
