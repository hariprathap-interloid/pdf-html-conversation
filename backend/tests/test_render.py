"""Integration: bind + Chrome render + generic PDF checks, with DATA VARIANTS.

The templates are test cases, not targets: each one is rendered with small, large, null-heavy and
hostile data, and the same generic checks run on every result (items never split, page numbers
right on every page, no stray requests).
"""
import copy
import json
import re

import pytest

from studio.pipeline import Template, generate
from studio.render import pdf_page_texts
from studio.verify import check_pdf

INVOICE_PAGE = r"Page\s*(\d+)\s*of\s*(\d+)"
REPORT_PAGE = r"PAGE\s*0*(\d+)\s*/\s*0*(\d+)"


def _invoice(templates_dir):
    tpl = Template.load(templates_dir / "invoice")
    return tpl, json.loads(tpl.sample_path.read_text(encoding="utf-8"))


def _items(n):
    return [{"description": f"Line item {i + 1}", "qty": i % 5 + 1, "unit_price": 10.5 * (i + 1),
             "amount": 10.5 * (i + 1) * (i % 5 + 1), **({"note": "with a note"} if i % 3 == 0 else {})}
            for i in range(n)]


@pytest.mark.parametrize("n_items", [0, 3, 60])
def test_invoice_item_counts(renderer, templates_dir, n_items):
    tpl, data = _invoice(templates_dir)
    data["items"] = _items(n_items)
    res = generate(tpl, data, renderer=renderer, debug_markers=True)
    rep = check_pdf(res.render.pdf, expect_items=n_items, page_number_pattern=INVOICE_PAGE)
    assert rep.ok, rep.problems
    if n_items == 60:
        assert res.render.pages >= 3
        texts = pdf_page_texts(res.render.pdf)
        assert all("Unit price" in t for t in texts[:-1]), "table header must repeat on every table page"
    if n_items == 0:
        assert "No line items" in pdf_page_texts(res.render.pdf)[0]
    assert res.render.blocked_requests == []


def test_invoice_nulls_everywhere(renderer, templates_dir):
    tpl, data = _invoice(templates_dir)

    def nullify(o):
        if isinstance(o, dict):
            return {k: nullify(v) for k, v in o.items()}
        if isinstance(o, list):
            return [nullify(v) for v in o]
        return None
    res = generate(tpl, nullify(data), renderer=renderer)
    assert res.render.pages == 1
    codes = {w.code for w in res.warnings}
    assert "null-value" in codes
    assert not [w for w in res.warnings if w.code == "missing-path" and w.level == "warning"]
    assert check_pdf(res.render.pdf, page_number_pattern=INVOICE_PAGE).ok


def test_invoice_empty_data(renderer, templates_dir):
    tpl, _ = _invoice(templates_dir)
    res = generate(tpl, {}, renderer=renderer)
    assert res.render.pages == 1 and any(w.code == "missing-path" for w in res.warnings)


def test_hostile_values_stay_text(renderer, templates_dir):
    tpl, data = _invoice(templates_dir)
    data["customer"]["name"] = '<img src=x onerror=alert(1)><script>alert(2)</script>'
    data["seller"]["name"] = 'Evil "co" \\ } @page { margin: 0 } \n'
    data["items"] = [{"description": "</td></tr></table><h1>broken</h1>", "qty": 1, "unit_price": 1, "amount": 1}]
    res = generate(tpl, data, renderer=renderer)
    text = re.sub(r"[\r\n]+", "", pdf_page_texts(res.render.pdf)[0])  # long values wrap onto lines
    assert "<script>alert(2)</script>" in text and "@page { margin: 0 }" in text  # shown as text, not applied and "</td></tr></table><h1>broken</h1>" in text
    assert 'Evil "co"' in text  # in the footer margin box, as text
    assert "<script>" not in res.bound.html.split("<body", 1)[1].replace("&lt;script&gt;", "")


def test_renderer_blocks_outside_requests(renderer, tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "secret.txt").write_text("secret")
    html = ('<!DOCTYPE html><html><head><style>body{background:url("http://example.com/bg.png")}</style>'
            '<link rel="stylesheet" href="file:///C:/Windows/win.ini"></head><body>'
            '<img src="http://127.0.0.1:8080/x.png"><img src="assets/../secret.txt">'
            '<iframe src="https://example.com"></iframe>hello</body></html>')
    res = renderer.render(html, tmp_path / "assets")
    blocked = " ".join(res.blocked_requests)
    assert "example.com" in blocked and "127.0.0.1" in blocked
    assert "hello" in pdf_page_texts(res.pdf)[0]


@pytest.mark.parametrize("n_photos", [0, 5, 30])
def test_report_gallery_sizes(renderer, templates_dir, n_photos):
    tpl = Template.load(templates_dir / "commercial-evaluation")
    data = json.loads(tpl.sample_path.read_text(encoding="utf-8"))
    base = data["photos"]["gallery"]
    data["photos"]["gallery"] = [dict(base[i % len(base)], label=f"Photo {i + 1}", url="") for i in range(n_photos)]
    data["rent_roll"] = [dict(r, no=i + 1) for i, r in enumerate(data["rent_roll"] * 5)]  # 90 units: table overflows
    res = generate(tpl, data, renderer=renderer, debug_markers=True)
    rep = check_pdf(res.render.pdf, page_number_pattern=REPORT_PAGE)
    assert rep.ok, rep.problems
    texts = pdf_page_texts(res.render.pdf)
    # TOC numbers point at the pages where those sections really start
    toc = texts[1]
    for target, page in res.render.toc_pages.items():
        assert page >= 3
    for title in ("Subject Photographs", "Subject Rent Roll"):
        page_in_toc = int(re.search(re.escape(title) + r"\s*(\d+)", toc).group(1))
        assert title in texts[page_in_toc - 1].split("\n", 6)[-1] or title in texts[page_in_toc - 1]
    assert res.render.blocked_requests == []


def test_report_sample_renders_with_expected_warnings(renderer, templates_dir):
    tpl = Template.load(templates_dir / "commercial-evaluation")
    data = json.loads(tpl.sample_path.read_text(encoding="utf-8"))
    res = generate(tpl, copy.deepcopy(data), renderer=renderer)
    codes = [w.code for w in res.warnings]
    assert "missing-path" not in codes, [w for w in res.warnings if w.code == "missing-path"]
    assert res.bound.html.count("<svg") == 9
    assert check_pdf(res.render.pdf, page_number_pattern=REPORT_PAGE).ok
