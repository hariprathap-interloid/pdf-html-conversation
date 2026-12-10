"""AI design mode: facts, answer checks and CSS scoping (no model needed)."""
from editor import design
from editor.facts import Facts


def facts(**kw) -> Facts:
    f = Facts(text="", elements=[{"id": "T1", "kind": "text", "bbox": [40, 100, 120, 110], "text": "Job Number"}],
              lengths={0.0, 10.0, 12.5, 40.0, 351.0, 4.0, 1.0}, colors={"#DCE1E6", "#1F3A5F"},
              families={"noto sans", "liberation sans"}, words=["Job Number"], refs={})
    for k, v in kw.items():
        setattr(f, k, v)
    return f


GOOD = ('<style>.card{border:1pt solid #DCE1E6;border-radius:4pt;width:351pt;padding:10pt 12.5pt}'
        '.lbl{font-family:"Noto Sans",sans-serif;color:#1F3A5F;font-size:10pt}</style>'
        '<div class="card"><span class="lbl">Job Number</span></div>')


def test_good_answer_passes_and_css_is_scoped():
    c = design.check_answer(GOOD, facts(), "p1-s2", False)
    assert c.ok, c.reasons
    assert '[data-sec="p1-s2"] .card {' in c.css and '[data-sec="p1-s2"] .lbl {' in c.css
    assert 'class="card"' in c.html and not c.unmeasured_lengths


def test_invented_colour_and_font_fail():
    bad = GOOD.replace("#1F3A5F", "#FF0000").replace('"Noto Sans"', "Comic Sans MS")
    c = design.check_answer(bad, facts(), "p1-s1", False)
    assert not c.ok
    assert any("colours" in r for r in c.reasons) and any("fonts" in r for r in c.reasons)


def test_invented_text_fails():
    c = design.check_answer(GOOD.replace("Job Number", "Job Number Total"), facts(), "p1-s1", False)
    assert not c.ok and "total" in c.invented


def test_unmeasured_length_is_a_note_not_a_failure():
    c = design.check_answer(GOOD.replace("width:351pt", "width:300pt"), facts(), "p1-s1", False)
    assert c.ok and c.unmeasured_lengths == ["width: 300pt"]


def test_unsafe_css_is_removed():
    nasty = ('<style>@import url(x.css);.a{background:url(http://x/y.png);position:fixed;color:#1F3A5F}'
             'body .b{font-size:10pt}</style><div class="a b" style="position:absolute;width:40pt">Job Number</div>')
    c = design.check_answer(nasty, facts(), "p1-s1", False)
    assert "url(" not in c.css and "fixed" not in c.css and "@import" not in c.css
    assert '[data-sec="p1-s1"] .b {' in c.css            # "body" is replaced by the section scope
    assert "absolute" not in c.html and "width: 40pt" in c.html


def test_frame_keeps_measured_size():
    h = design.frame_html("<p>x</p>", '[data-sec="s"] p { color: #000 }', (36, 120, 576, 260), 100)
    assert "margin-top: 20.0pt" in h and "height: 140.0pt" in h and "<style>" in h
