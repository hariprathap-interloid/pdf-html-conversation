"""Phase 2: auto-layout (any PDF), layout -> template codegen, project store, API, and the editor end to end."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

from studio.analyze import AnalyzeError
from studio.autolayout import auto_layout, page_tokens, suggest_table
from studio.binder import bind
from studio.codegen import LayoutError, normalize, to_html
from studio.pipeline import Template, generate
from studio.project import PAGE_SCALE, ProjectError, Store, slugify
from studio.verify import check_pdf

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT.parent / "tests" / "fixtures"
REAL = ROOT.parent / "tests" / "real"
CLIENT = ROOT.parent / "jobs" / "143802b24c9d415c8cb86825a2c6c3cf" / "original.pdf"
GOOD = [p for p in [FIX / "inspection_report.pdf", FIX / "rotated.pdf", FIX / "cropped.pdf", FIX / "scanned_report.pdf",
                    REAL / "fw9.pdf", CLIENT] if p.is_file()]
BROKEN = [FIX / "corrupt.pdf", FIX / "encrypted.pdf", FIX / "not_a_pdf.pdf"]


# ------------------------------------------------------------------ page numbers
@pytest.mark.parametrize("text,n,total,expect", [
    ("Page 3 of 12", 3, 12, "Page {page} of {pages}"),
    ("PAGE 06 / 16", 6, 16, "PAGE {page:2} / {pages:2}"),
    ("p. 4", 4, 9, "p. {page}"),
    ("7", 7, 9, "{page}"),
    ("Seite 2 von 5", 2, 5, "Seite {page} von {pages}"),
    ("Invoice 2024 of 12", 3, 12, None),     # digits that are not this page's number
    ("Total 1,250.50", 1, 3, None),
])
def test_page_number_text_becomes_tokens(text, n, total, expect):
    assert page_tokens(text, n, total) == expect


# ------------------------------------------------------------------ auto layout on any PDF
@pytest.mark.parametrize("pdf", BROKEN, ids=lambda p: p.name)
def test_broken_files_give_a_clean_error(pdf):
    with pytest.raises(AnalyzeError):
        auto_layout(pdf)


@pytest.mark.parametrize("pdf", GOOD, ids=lambda p: p.name)
def test_every_pdf_gives_a_valid_layout_and_template(pdf):
    lay = normalize(auto_layout(pdf))
    assert lay["pages"] and all(p["margin"] for p in lay["pages"])
    ids = [b["id"] for b in lay["blocks"]]
    assert len(ids) == len(set(ids))
    for b in lay["blocks"]:
        page = next(p for p in lay["pages"] if p["number"] == b["page"])
        x0, y0, x1, y1 = b["bbox"]
        assert -0.5 <= x0 < x1 <= page["width"] + 0.5 and -0.5 <= y0 < y1 <= page["height"] + 0.5, b
    res = to_html(lay, lambda b: "assets/crops/x.png")
    bound = bind(res.html, {})  # must never raise TemplateError
    assert "<section" in bound.html


def test_scanned_pdf_is_kept_as_pictures():
    lay = auto_layout(FIX / "scanned_report.pdf")
    assert not [b for b in lay["blocks"] if b["kind"] == "text"]
    assert [b for b in lay["blocks"] if b["kind"] == "crop"]
    assert any("scanned" in w for w in lay["warnings"])


def test_repeated_header_footer_and_page_numbers_are_found():
    lay = auto_layout(FIX / "inspection_report.pdf")
    foot = [b for b in lay["blocks"] if b["role"] == "footer"]
    assert any("{page}" in (b.get("text") or "") and "{pages}" in b["text"] for b in foot)
    assert all(b.get("slot") in ("left", "center", "right") for b in lay["blocks"] if b["role"] != "body")


@pytest.mark.skipif(not CLIENT.is_file(), reason="client report not present")
def test_charts_start_as_pictures_that_remember_the_detected_chart():
    lay = auto_layout(CLIENT, max_pages=7)
    found = [b["detected"]["chart"] for b in lay["blocks"] if b.get("detected") and b["page"] == 7]
    assert sorted(found) == ["bar+line", "bar+line", "line", "line"]
    assert all(b["kind"] == "crop" for b in lay["blocks"] if b.get("detected"))


def test_overlay_coordinates_match_the_page_image(tmp_path):
    """Blocks are drawn over the page PNG: on cropped and rotated pages the text boxes must sit on ink."""
    store = Store(tmp_path / "ws", tmp_path / "tpl")
    for pdf in (FIX / "cropped.pdf", FIX / "rotated.pdf", FIX / "inspection_report.pdf"):
        meta = store.create(pdf.read_bytes(), pdf.name)
        lay = store.layout(meta["id"])
        for p in lay["pages"]:
            img = Image.open(store.dir(meta["id"]) / "pages" / f"{p['number']}.png").convert("L")
            assert abs(img.width / PAGE_SCALE - p["width"]) < 2 and abs(img.height / PAGE_SCALE - p["height"]) < 2
            texts = [b for b in lay["blocks"] if b["page"] == p["number"] and b["kind"] == "text"][:25]
            for b in texts:
                box = [int(v * PAGE_SCALE) for v in b["bbox"]]
                crop = img.crop(box)
                px = list(crop.get_flattened_data()) if hasattr(crop, "get_flattened_data") else list(crop.getdata())
                dark = sum(1 for v in px if v < 160) / max(1, len(px))
                assert dark > 0.02, (pdf.name, p["number"], b["text"][:30], dark)


# ------------------------------------------------------------------ codegen
def _layout(blocks, pages=None):
    return {"version": 1, "page": {"width": 595, "height": 842}, "base": {"font": "Noto Sans", "size": 10, "color": "#111111"},
            "pages": pages or [{"number": 1, "width": 595, "height": 842, "margin": [40, 40, 40, 40]}], "blocks": blocks}


def test_layout_errors_are_clear():
    with pytest.raises(LayoutError, match="kind"):
        normalize(_layout([{"id": "a", "page": 1, "kind": "banner", "bbox": [0, 0, 10, 10]}]))
    with pytest.raises(LayoutError, match="bbox"):
        normalize(_layout([{"id": "a", "page": 1, "kind": "text", "bbox": [10, 0, 5, 10]}]))
    with pytest.raises(LayoutError, match="page"):
        normalize(_layout([{"id": "a", "page": 4, "kind": "text", "bbox": [0, 0, 10, 10]}]))
    with pytest.raises(LayoutError, match="unique"):
        normalize(_layout([{"id": "a", "page": 1, "kind": "text", "bbox": [0, 0, 10, 10]}] * 2))


def test_unfinished_mappings_warn_but_never_break_the_template():
    lay = _layout([
        {"id": "c", "page": 1, "kind": "chart", "bbox": [40, 40, 300, 200], "chart": {"type": "bar"}},
        {"id": "f", "page": 1, "kind": "field", "bbox": [40, 220, 300, 240], "field": {"path": "a..b["}},
        {"id": "t", "page": 1, "kind": "table", "bbox": [40, 260, 500, 400], "table": {}},
        {"id": "g", "page": 1, "kind": "cards", "bbox": [40, 420, 500, 600], "cards": {}},
        {"id": "x", "page": 1, "kind": "text", "bbox": [40, 620, 300, 640], "text": "Page {page}"},
    ])
    res = to_html(lay, lambda b: None)
    joined = " | ".join(res.warnings)
    for expect in ("c: chart is not mapped", "invalid", "table has no columns", "no data path", "headers and footers"):
        assert expect in joined, joined
    bind(res.html, {})


def test_side_by_side_growing_table_leaves_the_left_column_alone(renderer, tmp_path):
    """The core reason for HTML: a table on the right grows onto 3 pages; the box on the left stays."""
    lay = _layout([
        {"id": "box", "page": 1, "kind": "box", "bbox": [40, 60, 220, 300], "style": {"bg": "#EEF2F7"}},
        {"id": "left", "page": 1, "kind": "text", "bbox": [50, 70, 210, 84], "text": "LEFT SUMMARY"},
        {"id": "tbl", "page": 1, "kind": "table", "bbox": [240, 60, 555, 300],
         "table": {"path": "rows", "columns": [{"label": "Unit", "path": "unit", "width": 100},
                                                {"label": "Rent", "path": "rent", "format": "currency", "width": 80}]}},
        {"id": "pn", "page": 1, "kind": "text", "role": "footer", "slot": "right", "bbox": [450, 810, 555, 822],
         "text": "Page {page} of {pages}"},
    ])
    data = {"rows": [{"unit": f"U{i:03d}", "rent": 1000 + i} for i in range(140)]}
    d = tmp_path / "t"
    (d / "assets").mkdir(parents=True)
    res = to_html(lay, lambda b: None)
    (d / "template.html").write_text(res.html, encoding="utf-8")
    out = generate(Template.load(d), data, renderer=renderer)
    from studio.render import pdf_page_texts

    import re as _re

    texts = [_re.sub(r"\s+", "", t) for t in pdf_page_texts(out.render.pdf)]
    assert out.render.pages >= 3
    assert "LEFTSUMMARY" in texts[0] and not any("LEFTSUMMARY" in t for t in texts[1:])
    assert "U139" in texts[-1] and "U000" in texts[0]
    report = check_pdf(out.render.pdf, page_number_pattern=r"Page\s*(\d+)\s*of\s*(\d+)")
    assert report.ok, report.problems


def test_offsets_do_not_collapse_through_boxes(renderer, tmp_path):
    """A child's top offset must stay inside its box (CSS margin collapsing would move the box)."""
    lay = _layout([
        {"id": "box", "page": 1, "kind": "box", "bbox": [40, 100, 300, 400], "style": {"bg": "#202020"}},
        {"id": "t", "page": 1, "kind": "text", "bbox": [60, 300, 200, 314], "text": "INSIDE"},
    ], pages=[{"number": 1, "width": 595, "height": 842, "margin": [0, 0, 0, 0]}])
    d = tmp_path / "t"
    (d / "assets").mkdir(parents=True)
    (d / "template.html").write_text(to_html(lay, lambda b: None).html, encoding="utf-8")
    out = generate(Template.load(d), {}, renderer=renderer)
    import pypdfium2 as pdfium

    img = pdfium.PdfDocument(out.render.pdf)[0].render(scale=1).to_pil().convert("L")
    assert img.getpixel((170, 105)) < 60, "the box moved down: margin collapsed through it"
    assert img.getpixel((170, 95)) > 200


def _png_uri(color) -> str:
    import base64
    import io

    buf = io.BytesIO()
    Image.new("RGB", (40, 30), color).save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def test_gallery_mapped_image_and_generated_chart_render(renderer, tmp_path):
    """The three picture-like components the editor offers, rendered for real: a 24-card gallery flows
    over pages with no card split, a mapped image fills its box, a chart is generated from data."""
    lay = _layout([
        {"id": "img", "page": 1, "kind": "image", "bbox": [40, 40, 200, 140], "image": {"path": "logo", "fit": "cover"}},
        {"id": "ch", "page": 1, "kind": "chart", "bbox": [220, 40, 555, 200],
         "chart": {"type": "bar+line", "data": {"category": "m.years"},
                   "series": [{"name": "Vol", "path": "m.vol", "mark": "bar"},
                              {"name": "Med", "path": "m.med", "mark": "line", "axis": "right", "dash": True}],
                   "style": {"colors": ["#C1652B", "#191D21"]}}},
        {"id": "gal", "page": 1, "kind": "cards", "bbox": [40, 220, 555, 700],
         "cards": {"path": "photos", "image_path": "url", "label_path": "label", "columns": 3, "image_height": 150}},
    ])
    data = {"logo": _png_uri("#2255AA"),
            "m": {"years": [2021, 2022, 2023], "vol": [5, None, 9], "med": [1.5, 2.5, 2.0]},
            "photos": [{"url": _png_uri((i * 9 % 255, 120, 90)), "label": f"PHOTO-{i:02d}"} for i in range(24)]}
    d = tmp_path / "t"
    (d / "assets").mkdir(parents=True)
    res = to_html(lay, lambda b: None)
    assert not res.warnings, res.warnings
    (d / "template.html").write_text(res.html, encoding="utf-8")
    out = generate(Template.load(d), data, renderer=renderer, debug_markers=True)
    assert not [w for w in out.warnings if w.level == "warning"], out.warnings
    assert out.render.pages >= 3
    report = check_pdf(out.render.pdf, expect_items=24)
    assert report.ok, report.problems
    import pypdfium2 as pdfium

    page = pdfium.PdfDocument(out.render.pdf)[0].render(scale=1).to_pil().convert("RGB")
    assert page.getpixel((120, 90)) == pytest.approx((0x22, 0x55, 0xAA), abs=12)   # the mapped image
    chart_area = page.crop((220, 40, 555, 200))
    px = list(chart_area.get_flattened_data()) if hasattr(chart_area, "get_flattened_data") else list(chart_area.getdata())
    assert sum(1 for p in px if abs(p[0] - 0xC1) < 20 and abs(p[1] - 0x65) < 20 and abs(p[2] - 0x2B) < 20) > 300  # bars


@pytest.mark.parametrize("pdf", [p for p in GOOD + [ROOT / "out" / "commercial.pdf"] if p.is_file()], ids=lambda p: p.name)
def test_chart_pictures_never_swallow_titles_or_body_text(pdf):
    import pdfplumber

    from studio.autolayout import mostly_inside, page_view, text_segments

    lay = auto_layout(pdf)
    with pdfplumber.open(pdf) as doc:
        for c in [b for b in lay["blocks"] if b.get("detected")]:
            p = doc.pages[c["page"] - 1]
            segs, _ = text_segments(p, *page_view(p)[:2])
            label = float(c["detected"]["style"].get("label_size") or 0)
            big = [s["text"] for s in segs if mostly_inside(s["bbox"], c["bbox"]) and s["style"]["size"] > label + 0.6]
            assert not big, (c["page"], c["detected"]["chart"], big)


# ------------------------------------------------------------------ store, preview, save
def test_project_preview_keeps_the_page_count(renderer, tmp_path):
    store = Store(tmp_path / "ws", tmp_path / "tpl")
    for pdf in [FIX / "inspection_report.pdf", FIX / "rotated.pdf", FIX / "scanned_report.pdf", REAL / "fw9.pdf"]:
        meta = store.create(pdf.read_bytes(), pdf.name)
        res = store.preview(meta["id"], renderer)
        assert res["pages"] == meta["pages"], (pdf.name, res["pages"], meta["pages"])
        assert not [w for w in res["layout_warnings"] if "could not" in w]


def test_saved_template_renders_without_the_editor(renderer, tmp_path):
    store = Store(tmp_path / "ws", tmp_path / "tpl")
    meta = store.create((FIX / "inspection_report.pdf").read_bytes(), "inspection_report.pdf",
                        data={"site": {"name": "Pier 9 Works"}})
    lay = store.layout(meta["id"])
    t = next(b for b in lay["blocks"] if b["kind"] == "text" and b["role"] == "body")
    t.update(kind="field", field={"path": "site.name"})
    store.save_layout(meta["id"], lay)
    saved = store.save_template(meta["id"], "Inspection Report")
    assert saved["slug"] == "inspection-report" and saved["version"] == 1
    tdir = tmp_path / "tpl" / "inspection-report"
    for f in ("template.html", "layout.json", "sample.json", "template.json", "source/original.pdf"):
        assert (tdir / f).is_file(), f
    out = generate(Template.load(tdir), json.loads((tdir / "sample.json").read_text()), renderer=renderer)
    from studio.render import pdf_page_texts

    assert "Pier9Works" in "".join(pdf_page_texts(out.render.pdf)).replace(" ", "").replace("\r", "").replace("\n", "")
    with pytest.raises(ProjectError, match="already exists"):
        store.save_template(meta["id"], "inspection report")
    assert store.save_template(meta["id"], "inspection report", overwrite=True)["version"] == 2
    reopened = store.create_from_template("inspection-report")
    assert store.layout(reopened["id"])["blocks"] == store.layout(meta["id"])["blocks"]


@pytest.mark.parametrize("name", ["..", "../..", "", "   ", "/", "\\\\"])
def test_template_names_cannot_escape_the_library(name):
    with pytest.raises(ProjectError):
        slugify(name)


def test_unknown_project_ids_are_refused(tmp_path):
    store = Store(tmp_path / "ws", tmp_path / "tpl")
    for bad in ("../../etc", "x" * 32, "", "0" * 32):
        with pytest.raises(ProjectError):
            store.dir(bad)


def test_table_columns_suggested_from_the_original():
    lay = auto_layout(FIX / "rotated.pdf")
    page = lay["pages"][2]
    texts = [b for b in lay["blocks"] if b["page"] == 3 and b["kind"] == "text"]
    region = [min(b["bbox"][0] for b in texts), min(b["bbox"][1] for b in texts),
              max(b["bbox"][2] for b in texts), max(b["bbox"][3] for b in texts)]
    res = suggest_table(FIX / "rotated.pdf", 3, region)
    assert res["columns"] and all(c["width"] > 0 for c in res["columns"])
    assert sum(c["width"] for c in res["columns"]) <= page["width"]


# ------------------------------------------------------------------ API
@pytest.fixture()
def client(tmp_path):
    from fastapi.testclient import TestClient

    from studio.server import create_app

    app = create_app(tmp_path / "ws", tmp_path / "tpl", frontend=None)
    with TestClient(app) as c:
        yield c


def test_api_flow(client):
    pdf = (FIX / "inspection_report.pdf").read_bytes()
    r = client.post("/api/projects", files={"pdf": ("a.pdf", pdf, "application/pdf"),
                                            "data": ("d.json", b'{"x": {"y": "API-VALUE"}}', "application/json")})
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    p = client.get(f"/api/projects/{pid}").json()
    assert p["data"] == {"x": {"y": "API-VALUE"}} and p["layout"]["blocks"]
    assert client.get(f"/api/projects/{pid}/pages/1.png").headers["content-type"] == "image/png"
    lay = p["layout"]
    blk = next(b for b in lay["blocks"] if b["kind"] == "text" and b["role"] == "body")
    blk.update(kind="field", field={"path": "x.y"})
    r = client.post(f"/api/projects/{pid}/preview", json={"layout": lay})
    assert r.status_code == 200, r.text
    assert r.json()["pages"] >= 1
    assert client.get(f"/api/projects/{pid}/preview.pdf").content.startswith(b"%PDF")
    assert "API-VALUE" not in client.get(f"/api/projects/{pid}/template.html").text  # template holds the path, not data
    assert 'data-field="x.y"' in client.get(f"/api/projects/{pid}/template.html").text
    r = client.post(f"/api/projects/{pid}/save-template", json={"name": "api test"})
    assert r.status_code == 200 and r.json()["slug"] == "api-test"
    assert client.post(f"/api/projects/{pid}/save-template", json={"name": "api test"}).status_code == 409
    assert client.post(f"/api/projects/{pid}/save-template", json={"name": ".."}).status_code == 400
    assert [t["slug"] for t in client.get("/api/templates").json()] == ["api-test"]


def test_api_rejects_bad_input(client):
    assert client.post("/api/projects", files={"pdf": ("x.pdf", b"hello", "application/pdf")}).status_code == 422
    enc = (FIX / "encrypted.pdf").read_bytes()
    r = client.post("/api/projects", files={"pdf": ("e.pdf", enc, "application/pdf")})
    assert r.status_code == 422 and "password" in r.json()["detail"]
    pdf = (FIX / "inspection_report.pdf").read_bytes()
    r = client.post("/api/projects", files={"pdf": ("a.pdf", pdf, "application/pdf"), "data": ("d.json", b"{oops", "application/json")})
    assert r.status_code == 422
    pid = client.post("/api/projects", files={"pdf": ("a.pdf", pdf, "application/pdf")}).json()["id"]
    assert client.put(f"/api/projects/{pid}/layout", json={"pages": [], "blocks": []}).status_code == 422
    assert client.get("/api/projects/../../etc/pages/1.png").status_code == 404
    assert client.get(f"/api/projects/{pid}/pages/..%2F..%2Fproject.json.png").status_code in (404, 422)


# ------------------------------------------------------------------ the editor, in a browser
def test_editor_end_to_end_in_a_browser():
    """Upload -> select a block -> make it a field -> preview -> save -> CLI render (tools/e2e_editor.py)."""
    if not (ROOT / "frontend" / "dist" / "index.html").is_file():
        pytest.skip("frontend not built (npm --prefix frontend run build)")
    r = subprocess.run([sys.executable, str(ROOT / "backend" / "tools" / "e2e_editor.py")], capture_output=True, text=True,
                       timeout=600, cwd=ROOT)
    report = json.loads(r.stdout)
    assert report["ok"], json.dumps(report, indent=1)
