"""The checks every AI answer goes through, and the document surgery."""
from editor import convert, docops
from editor.sanitize import clean_document


def test_compact_html_does_not_glue_words():
    # neighbouring cells must not merge into one "invented" word ("04client")
    c = convert.check("<table><tr><td>2026-06-04</td><td>Client</td></tr></table>", ["2026-06-04", "Client"], {}, False)
    assert c.ok, c.reasons
    assert c.invented == []


def test_invented_text_fails():
    c = convert.check("<p>Total due</p><p>approved by the director yesterday</p>", ["Total due"], {}, False)
    assert not c.ok
    assert "director" in c.invented


def test_a_changed_number_fails():
    # one invented + one dropped token: a percentage threshold would let this through
    src = ["Oven inspection", "1", "180.00", "Total", "309.00"]
    c = convert.check("<p>Oven inspection</p><p>1</p><p>180.00</p><p>Total</p><p>390.00</p>", src, {}, False)
    assert not c.ok and "390" in c.invented
    assert any("numbers" in r and "309" in r for r in c.reasons)
    c = convert.check("<p>Oven inspection 1 180.00 Total 309.00</p>", src, {}, False)
    assert c.ok, c.reasons


def test_a_single_added_word_fails():
    c = convert.check("<p>Payment not received</p>", ["Payment received"], {}, False)
    assert not c.ok and c.invented == ["not"]


def test_dropped_number_is_a_note_for_agent_edits_only():
    src = ["Due 2 April", "Terms 30 days"]
    assert not convert.check("<p>Due 2 April</p><p>Terms days</p>", src, {}, False).ok
    assert convert.check("<p>Due 2 April</p><p>Terms days</p>", src, {}, False, allow_removal=True).ok


def test_dropped_text_fails_but_is_a_note_for_agent_edits():
    words = ["Alpha beta gamma delta epsilon zeta eta theta"]
    assert not convert.check("<p>Alpha</p>", words, {}, False).ok
    c = convert.check("<p>Alpha</p>", words, {}, False, allow_removal=True)
    assert c.ok and any("left out" in n for n in c.notes)


def test_instruction_words_are_allowed_not_required():
    c = convert.check("<table><tr><td>Job</td><td>42</td></tr></table>", ["Job 42"], {}, False,
                      allow_removal=True, also_allowed=["put this in a table please"])
    assert c.ok and not c.notes


def test_pictures_must_survive():
    c = convert.check("<p>Logo</p>", ["Logo"], {"r7": "assets/crops/x.png"}, False)
    assert not c.ok and c.missing_refs == ["r7"]
    c = convert.check('<p>Logo</p><img data-ref="r7"><img data-ref="r9">', ["Logo"], {"r7": "a"}, False)
    assert not c.ok and any("do not exist" in r for r in c.reasons)


def test_truncated_and_empty_fail():
    assert not convert.check("<p>a</p>", ["a"], {}, True).ok
    assert not convert.check("Sure, here you go", ["a b c"], {}, False).ok


def test_sanitize_keeps_vocabulary_only():
    html, removed = convert.sanitize('```html\n<div class="cols-2 evil" style="x" onclick="y"><script>z</script>'
                                     '<a href="http://x">t</a></div>\n```')
    assert 'class="cols-2"' in html and "evil" not in html and "style" not in html and "onclick" not in html
    assert "<script" not in html and "href" not in html
    assert "<script>" in removed


def test_clean_document_strips_active_content():
    doc = ('<!DOCTYPE html><html><head><style>@import url(http://x/a.css); p{color:red}</style></head>'
           '<body><p onclick="x()" contenteditable="true">hi</p><script>alert(1)</script>'
           '<img src="http://evil/x.png"><img src="assets/crops/a.png"><iframe src="x"></iframe></body></html>')
    clean, removed = clean_document(doc)
    for bad in ("onclick", "<script", "@import", "http://evil", "<iframe", "contenteditable"):
        assert bad not in clean, bad
    assert "assets/crops/a.png" in clean and "color:red" in clean.replace(" ", "")


DOC = ('<!DOCTYPE html><html><head></head><body><section class="page" data-page="p1">'
       '<div class="sec" data-sec="p1-s1" data-src="code"><p>one</p></div>'
       '<div class="sec" data-sec="p1-s2" data-src="code"><p>two</p></div>'
       '<div class="sec" data-sec="p1-s3" data-src="code"><p>three</p></div></section></body></html>')


def test_replace_unit_and_back():
    out, ok = docops.replace_unit(DOC, ["p1-s1", "p1-s2"], "p1-all", "<h1>one two</h1>", "ai")
    assert ok
    secs = docops.sections_of(out)
    assert list(secs) == ["p1-all", "p1-s3"] and secs["p1-all"]["src"] == "ai"
    back, ok = docops.replace_unit(out, ["p1-all"], None,
                                   docops.section_wrapper("p1-s1", "<p>one</p>", "code")
                                   + docops.section_wrapper("p1-s2", "<p>two</p>", "code"), "code")
    assert ok and list(docops.sections_of(back)) == ["p1-s1", "p1-s2", "p1-s3"]
    assert docops.replace_unit(DOC, ["nope"], "x", "<p/>", "ai") == (DOC, False)


def test_for_prompt_strips_picture_details():
    assert docops.for_prompt('<img src="assets/a.png" data-ref="r1" style="width: 9pt">') == '<img data-ref="r1">'
