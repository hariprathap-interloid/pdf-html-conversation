"""Design fidelity of the code converter, measured on sample PDFs made in tests/samples.py."""
import pytest

from engine.autolayout import auto_layout


@pytest.fixture(scope="module")
def tracking(tmp_path_factory):
    import samples
    return samples.make_tracking(tmp_path_factory.mktemp("t") / "tracking.pdf"), samples.TRACKING_EXPECT


def test_letter_spacing_is_measured(tracking):
    pdf, expect = tracking
    texts = sorted((b for b in auto_layout(pdf)["blocks"] if b["kind"] == "text"), key=lambda b: b["bbox"][1])
    got = [float((b.get("style") or {}).get("letter_spacing") or 0) for b in texts]
    assert len(got) == len(expect), [b["text"] for b in texts]
    for g, e in zip(got, expect):
        assert abs(g - e) < 0.05, (got, expect)


def test_letter_spacing_reaches_the_html(tracking):
    from engine.codegen import to_html
    pdf, _ = tracking
    html = to_html(auto_layout(pdf), lambda b: None).html
    assert "letter-spacing: 2pt" in html and "letter-spacing: -1pt" in html and "letter-spacing: 0.5pt" in html

@pytest.fixture(scope="module")
def cards(tmp_path_factory):
    """The cards sample, converted the way the editor does it and printed back through the export path."""
    import samples
    from tools.fidelity import convert_to_html, html_to_pdf
    d = tmp_path_factory.mktemp("cards")
    pdf = samples.make_cards(d / "cards.pdf")
    doc, assets = convert_to_html(pdf, d / "work")
    return pdf, doc, html_to_pdf(doc, assets)


def test_drop_shadows_are_not_solid_panels(cards):
    pdf, _, _ = cards
    lay = auto_layout(pdf)
    boxes = [b for b in lay["blocks"] if b["kind"] == "box" and b["page"] == 1]
    assert boxes, "the cards must be found"
    for b in boxes:
        assert (b.get("style") or {}).get("bg") in (None, "#FFFFFF"), ("a shadow became a filled panel", b)


def test_text_and_footer_sit_on_the_pdf_positions(cards):
    """Every word, including footer text placed outside the body's edges, within 0.5pt of the PDF."""
    import samples
    from tools.fidelity import words
    pdf, doc, printed = cards
    assert 'data-slot="left"' in doc and "padding-bottom" in doc
    for n in (0, 1):
        a, b = words(pdf, n), words(printed, n)
        pool = {}
        for t, *_, x, y in b:
            pool.setdefault(t, []).append((x, y))
        far = []
        for t, *_, x, y in a:
            cands = pool.get(t) or []
            assert cands, f"page {n + 1}: {t!r} missing"
            cx, cy = min(cands, key=lambda c: (c[0] - x) ** 2 + (c[1] - y) ** 2)
            cands.remove((cx, cy))
            d = ((cx - x) ** 2 + (cy - y) ** 2) ** 0.5
            if d > 0.5:
                far.append((t, round(cx - x, 2), round(cy - y, 2), d))
        footer = [f for f in far if f[0].startswith(samples.CARDS_FOOTER)]
        assert not footer, f"page {n + 1}: footer moved {footer}"
        # Chrome lays out print on a 1px (0.75pt) grid: nothing may be further off than that
        assert all(f[3] <= 0.76 for f in far), f"page {n + 1}: {far}"


def test_kerning_is_not_letter_spacing(tmp_path):
    """'T.' is kerned 1pt tighter; that pair alone must not give the line a negative letter spacing."""
    import samples
    html = """<!DOCTYPE html><html><head><style>@page{size:A4;margin:20mm} body{font-family:sans-serif;font-size:12pt}
    p{margin:0 0 12pt}</style></head><body><p>T. Andersen</p><p>AV To Ty Wa</p><p>Plain text without kerning</p></body></html>"""
    pdf = samples._print(html, tmp_path / "kern.pdf")
    for b in auto_layout(pdf)["blocks"]:
        if b["kind"] == "text":
            assert abs(float((b.get("style") or {}).get("letter_spacing") or 0)) < 0.3, (b["text"], b["style"])
