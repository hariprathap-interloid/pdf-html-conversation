"""Regression tests for gaps found in the Phase 1 review."""
import base64
import collections
import io
import json
import logging
import sys
from pathlib import Path

import pdfplumber
import pypdfium2 as pdfium
import pytest
from PIL import Image

from studio.analyze import analyze_pdf
from studio.pipeline import Template, generate
from studio.render import pdf_page_texts

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
logging.getLogger("pdfminer").setLevel(logging.ERROR)


def _png(color, size=(240, 60)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


def _red_share(pdf: bytes, box) -> float:
    """Share of clearly red pixels inside box (fractions of the page: x0, y0, x1, y1)."""
    doc = pdfium.PdfDocument(pdf)
    im = doc[0].render(scale=1).to_pil().convert("RGB")
    doc.close()
    w, h = im.size
    crop = im.crop((int(box[0] * w), int(box[1] * h), int(box[2] * w), int(box[3] * h)))
    px = list(crop.get_flattened_data()) if hasattr(crop, "get_flattened_data") else list(crop.getdata())
    return sum(1 for r, g, b in px if r > 200 and g < 60 and b < 60) / max(1, len(px))


def test_header_and_footer_images_paint_in_margin_boxes(renderer, tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "logo.png").write_bytes(_png("red"))
    uri = "data:image/png;base64," + base64.b64encode(_png("red")).decode()
    (tmp_path / "template.html").write_text(
        '<!DOCTYPE html><html><head><style>@page{size:A4;margin:30mm 15mm}</style></head><body>'
        '<header data-region="header"><span data-slot="left"><img src="assets/logo.png" width="120" height="30"></span></header>'
        '<footer data-region="footer"><span data-slot="right"><img data-image="logo" width="120" height="30"></span></footer>'
        '<p>body</p></body></html>', encoding="utf-8")
    res = generate(Template.load(tmp_path), {"logo": uri}, renderer=renderer)
    assert not [w for w in res.warnings if w.level == "warning"], res.warnings
    assert _red_share(res.render.pdf, (0.0, 0.0, 0.5, 0.11)) > 0.05, "static header logo not painted"
    assert _red_share(res.render.pdf, (0.5, 0.89, 1.0, 1.0)) > 0.05, "mapped footer logo not painted"


def test_toc_target_typo_warns_and_prints_no_placeholder(renderer, tmp_path):
    (tmp_path / "template.html").write_text(
        '<!DOCTYPE html><html><body><p>Intro <span data-toc-target="#real"></span> '
        'Typo <span data-toc-target="#reall"></span></p>'
        '<section id="real" data-break="before">Real section</section></body></html>', encoding="utf-8")
    res = generate(Template.load(tmp_path), {}, renderer=renderer)
    text = pdf_page_texts(res.render.pdf)[0]
    assert "Intro 2" in text and "000" not in text and "Typo –" in text
    assert [w.path for w in res.warnings if w.code == "toc-target-missing"] == ["#reall"]


def test_chart_roundtrip_every_type_every_container(renderer):
    import chart_roundtrip
    rows = chart_roundtrip.run(renderer=renderer)
    misses = [r for r in rows if not r["ok"]]
    assert not misses, misses


def test_own_report_charts_detected(renderer, templates_dir, tmp_path):
    tpl = Template.load(templates_dir / "commercial-evaluation")
    data = json.loads(tpl.sample_path.read_text(encoding="utf-8"))
    res = generate(tpl, data, renderer=renderer)
    pdf = tmp_path / "report.pdf"
    pdf.write_bytes(res.render.pdf)
    facts = analyze_pdf(pdf)
    found = collections.Counter(c["type"] for p in facts["pages"] for c in p["charts"])
    # what the template configures: 6 line, 2 bar+line, 1 grouped-bar
    assert found == collections.Counter({"line": 6, "bar+line": 2, "grouped-bar": 1}), found


def test_chart_labels_use_the_template_font(renderer, templates_dir, tmp_path):
    tpl = Template.load(templates_dir / "commercial-evaluation")
    data = json.loads(tpl.sample_path.read_text(encoding="utf-8"))
    res = generate(tpl, data, renderer=renderer)
    with pdfplumber.open(io.BytesIO(res.render.pdf)) as pdf:
        fonts = {c["fontname"].split("+")[-1] for c in pdf.pages[4].chars}
    assert any("NotoSansMono" in f for f in fonts), fonts
    assert not any(f.startswith(("Arial", "Times", "DejaVu", "Liberation")) for f in fonts), fonts
