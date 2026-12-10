"""Generic analysis over many different PDFs, broken ones included. Never crash; facts or a clean error."""
from pathlib import Path

import pytest

from studio.analyze import AnalyzeError, analyze_pdf, font_info, to_hex

TEST_PDF = Path(__file__).resolve().parents[3]  # .../test-pdf
FIX = TEST_PDF / "tests" / "fixtures"
CLIENT = TEST_PDF / "jobs" / "143802b24c9d415c8cb86825a2c6c3cf" / "original.pdf"


def need(p: Path) -> Path:
    if not p.exists():
        pytest.skip(f"fixture not present: {p}")
    return p


@pytest.mark.parametrize("name,message", [
    ("corrupt.pdf", "damaged"), ("encrypted.pdf", "password"), ("not_a_pdf.pdf", "not a PDF"),
])
def test_broken_files_give_clean_errors(name, message):
    with pytest.raises(AnalyzeError, match=message):
        analyze_pdf(need(FIX / name))


def test_empty_file(tmp_path):
    p = tmp_path / "empty.pdf"
    p.write_bytes(b"")
    with pytest.raises(AnalyzeError, match="empty"):
        analyze_pdf(p)


@pytest.mark.parametrize("path,warning", [
    (FIX / "scanned_report.pdf", "scanned"), (FIX / "rotated.pdf", "rotated"), (FIX / "cropped.pdf", "crop box"),
    (FIX / "inspection_report.pdf", None), (TEST_PDF / "tests" / "real" / "fw9.pdf", None),
    (TEST_PDF / "pdf-mapping-wizard" / "samples" / "sample-invoice.pdf", None),
])
def test_varied_pdfs_analyse(path, warning):
    facts = analyze_pdf(need(path))
    assert facts["pages"] and all("width" in p for p in facts["pages"])
    assert facts["palette"] and abs(sum(c["share"] for c in facts["palette"]) - 1) < 0.2
    if warning:
        assert any(warning in w for w in facts["warnings"]), facts["warnings"]
    if "scanned" not in str(path):
        assert facts["fonts"] and all(f["mapped_family"] for f in facts["fonts"])


def test_chart_types_detected_from_drawings():
    facts = analyze_pdf(need(CLIENT), pages="6-7")
    p6, p7 = facts["pages"]
    assert [c["type"] for c in p6["charts"]] == ["line"] * 4
    assert [c["type"] for c in p7["charts"]] == ["line", "bar+line", "line", "bar+line"]
    combo = p7["charts"][1]
    assert combo["bars"] == 10 and combo["style"]["bar_colors"] == ["#C1652B"]
    assert combo["style"]["line_styles"][0]["dashed"] and combo["style"]["grid_color"]


def test_no_charts_on_plain_documents():
    for p in (FIX / "inspection_report.pdf", TEST_PDF / "tests" / "real" / "fw9.pdf"):
        facts = analyze_pdf(need(p))
        assert sum(len(pg["charts"]) for pg in facts["pages"]) == 0


@pytest.mark.parametrize("raw,mapped,is_open,weight", [
    ("ABCDEF+Helvetica-Bold", "Liberation Sans", False, 700), ("Times-Roman", "Liberation Serif", False, 400),
    ("CAAAAA+NotoSans-Italic", "Noto Sans", True, 400), ("Calibri", "Carlito", False, 400),
    ("Courier-Oblique", "Liberation Mono", False, 400), ("XYZWeird", "Noto Sans", False, 400),
])
def test_font_mapping(raw, mapped, is_open, weight):
    f = font_info(raw)
    assert (f["mapped_family"], f["open"], f["weight"]) == (mapped, is_open, weight)


def test_colors():
    assert to_hex((1, 0, 0)) == "#FF0000" and to_hex(0.5) == "#808080"
    assert to_hex((0, 0, 0, 1)) == "#000000" and to_hex("P12") is None
