"""Fast unit tests: paths, formats, charts data, binder, image guards. No browser needed."""
import base64
import io
import re

import pytest
from PIL import Image

from studio import charts
from studio.binder import TemplateError, bind, css_string
from studio.formats import FormatError, format_value
from studio.images import ImageConfig, ImageFetcher
from studio.paths import MISSING, PathError, Scope, parse, resolve

DATA = {"a": {"b": [10, 20, {"c": "x"}]}, "k.dot": 1, "items": [{"n": 1}, {"n": 2}], "nul": None, "cur": "EUR"}


# ------------------------------------------------------------------ paths
@pytest.mark.parametrize("path,expected", [
    ("a.b[0]", 10), ("a.b[-1].c", "x"), ('["k.dot"]', 1), ("$.a.b[1]", 20),
    ("a.b[9]", MISSING), ("a.zz", MISSING), ("a.b.c", MISSING), ("nul", None), ("$", DATA),
])
def test_resolve(path, expected):
    assert resolve(path, Scope(DATA)) == expected or resolve(path, Scope(DATA)) is expected


def test_relative_and_specials():
    s = Scope(DATA).child({"n": 5}, 2)
    assert resolve("n", s) == 5 and resolve("$.cur", s) == "EUR"
    assert resolve("@index", s) == 2 and resolve("@number", s) == 3 and resolve(".", s) == {"n": 5}
    assert resolve("@index", Scope(DATA)) is MISSING


@pytest.mark.parametrize("bad", ["", "a..b", "a[x]", "a[1", ".a", "a.", '["unterminated]'])
def test_bad_paths(bad):
    with pytest.raises(PathError):
        parse(bad)


# ------------------------------------------------------------------ formats
@pytest.mark.parametrize("value,fmt,kw,out", [
    (1234567, "number", {}, "1,234,567"), (1234.5, "number", {"decimals": 1}, "1,234.5"),
    ("2,500", "number", {}, "2,500"), (-1234.5, "currency", {"currency": "EUR"}, "-€1,234.50"),
    (6200000, "currency", {"decimals": 0}, "$6,200,000"), (0.0715, "percent", {"decimals": 2}, "7.15%"),
    (15, "percent", {"percent_scale": "whole"}, "15.0%"), (1250000, "number", {"use_compact": True}, "1.2M"),
    ("2026-06-04", "date", {"date_format": "%d %b %Y"}, "04 Jun 2026"), (True, "text", {}, "Yes"),
    (12.0, "text", {}, "12"), (99, "currency", {"currency": "XYZ"}, "XYZ 99.00"),
])
def test_format(value, fmt, kw, out):
    assert format_value(value, fmt, **kw) == (out, None)


def test_format_bad_data_warns_not_raises():
    text, warn = format_value("abc", "currency")
    assert text == "abc" and "not a number" in warn
    text, warn = format_value("June 4", "date")
    assert text == "June 4" and "ISO" in warn


def test_format_bad_option_raises():
    with pytest.raises(FormatError):
        format_value(1, "money")


# ------------------------------------------------------------------ charts (data side)
def test_chart_both_shapes_and_nulls():
    d = {"rows": [{"y": 2025, "v": 3}, {"y": 2023, "v": None}, {"y": 2024, "v": 2}],
         "arr": {"years": ["2021", "2022", "2023"], "s": [1, None, 3]}}
    cats, series, warns = charts.normalize(
        {"data": {"rows": "rows", "category": "y", "sort": "asc"}, "series": [{"field": "v"}]}, Scope(d))
    assert cats == ["2023", "2024", "2025"] and series[0]["values"] == [None, 2.0, 3.0]
    assert any(w[0] == "chart-null-category" for w in warns)
    cats, series, warns = charts.normalize(
        {"data": {"category": "arr.years"}, "series": [{"path": "arr.s", "name": "S"}]}, Scope(d))
    assert series[0]["values"] == [1.0, None, 3.0] and series[0]["name"] == "S"


def test_chart_renders_svg_for_every_type():
    d = {"c": ["A", "B", "C"], "x": [1, 2, None], "y": [3, None, 5]}
    for t in charts.CHART_TYPES:
        res = charts.render_chart(
            '{"type": "%s", "data": {"category": "c"}, "series": [{"path": "x"}, {"path": "y", "axis": "%s"}]}'
            % (t, "right" if t == "bar+line" else "left"), Scope(d), {})
        assert res.svg and res.svg.startswith("<svg") and 'viewBox="' in res.svg, t


def test_chart_style_from_css_and_bad_config():
    st = charts.style_from_css(":root{--chart-1:#111;--chart-2:#222;--chart-grid-dash:2 3;--chart-label-size:8px}")
    assert st["colors"] == ["#111", "#222"] and st["gridDash"] == [2.0, 3.0] and st["labelSize"] == 8.0
    with pytest.raises(charts.ChartConfigError):
        charts.render_chart('{"type": "pie", "data": {"category": "c"}, "series": [{"path": "c"}]}', Scope({"c": [1]}), {})


def test_chart_missing_data_is_warning_not_error():
    res = charts.render_chart('{"data": {"category": "nope"}, "series": [{"path": "nope2"}]}', Scope({}), {})
    assert res.svg is None and res.warnings


# ------------------------------------------------------------------ binder
def _bind(html, data, **kw):
    return bind(f"<!DOCTYPE html><html><head><style>p{{}}</style></head><body>{html}</body></html>", data, **kw)


def test_values_are_escaped():
    r = _bind('<p data-field="x"></p><img data-image="u" alt="">', {"x": '<script>alert(1)</script>"&', "u": None})
    assert "<script>alert" not in r.html and "&lt;script&gt;" in r.html


def test_repeat_nested_empty_missing_and_self():
    data = {"rows": [{"n": "a", "v": [1, 2]}, {"n": "b", "v": [3]}], "none": [], "years": [2024, 2025]}
    r = _bind('<table><tr><th data-repeat="years" data-repeat-self><span data-field="."></span></th></tr>'
              '<tbody data-repeat="rows"><tr><td data-field="n"></td>'
              '<td data-repeat="v" data-repeat-self data-field="." data-format="number"></td></tr></tbody></table>'
              '<ul data-repeat="none" data-empty="Nothing"><li>x</li></ul>'
              '<ul data-repeat="missing"><li>x</li></ul>', data)
    h = r.html
    assert h.count("<th") == 2 and ">2024<" in h and ">2025<" in h
    assert re.findall(r"<td[^>]*>(\w)</td>", h) == ["a", "1", "2", "b", "3"]
    assert "Nothing" in h
    assert [w.code for w in r.warnings] == ["missing-path"]


def test_missing_vs_null_vs_optional():
    r = _bind('<p data-field="gone"></p><p data-field="nul" data-empty="—"></p><p data-field="gone2" data-optional></p>',
              {"nul": None})
    levels = {(w.code, w.level) for w in r.warnings}
    assert ("missing-path", "warning") in levels and ("null-value", "info") in levels and ("missing-path", "info") in levels
    assert "—" in r.html


def test_template_errors_raise():
    with pytest.raises(TemplateError):
        _bind('<p data-field="a..b"></p>', {})
    with pytest.raises(TemplateError):
        _bind('<p data-field="x" data-format="money"></p>', {"x": 1})
    with pytest.raises(TemplateError):
        _bind("<div data-chart='{not json'></div>", {})


def test_regions_become_page_css_with_css_escaping():
    r = _bind('<footer data-region="footer"><span data-slot="left" data-field="name"></span>'
              '<span data-slot="right">Page <span data-page-number="page" data-pad="2"></span> of '
              '<span data-page-number="pages"></span></span></footer>'
              '<header data-region="header" data-page="cover"><span data-slot="center">X</span></header>'
              '<section data-page="cover">c</section>', {"name": 'Acme "Ltd" \\ }{ evil'})
    assert "@bottom-left" in r.html and 'content: "Acme \\"Ltd\\" \\\\ }{ evil"' in r.html
    assert 'counter(page, decimal-leading-zero)' in r.html and "counter(pages)" in r.html
    assert "@page cover" in r.html and '[data-page="cover"] { page: cover; }' in r.html
    assert "data-region" not in r.html.split("</style>")[-1]


def test_css_string():
    assert css_string('a"b\\c\nd') == '"a\\"b\\\\c\\a d"'


def test_sanitizer_and_toc_and_debug_markers():
    r = _bind('<script>x()</script><a href="javascript:x()" onclick="y()">l</a>'
              '<span data-toc-target="#s"></span><section id="s"></section>'
              '<div data-repeat="items"><p data-field="n"></p></div>', DATA, debug_markers=True)
    assert "<script" not in r.html and "javascript:" not in r.html and "onclick" not in r.html
    assert r.toc_targets == ["s"] and ">000<" in r.html
    assert "[[S1]]" in r.html and "[[E2]]" in r.html


def test_slot_tokens_never_collide():
    # 12 images + charts: token 1 must not match inside token 10/11 (regression: a photo pasted into a chart)
    png = Image.new("RGB", (4, 4), "red")
    buf = io.BytesIO()
    png.save(buf, "PNG")
    uri = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    data = {"p": [{"u": uri}] * 12, "c": ["a", "b"], "v": [1, 2]}
    with ImageFetcher() as f:
        r = _bind('<div data-repeat="p"><img data-image="u"></div>'
                  """<div data-chart='{"data": {"category": "c"}, "series": [{"path": "v"}]}'></div>""", data, fetcher=f)
    assert r.html.count("data:image/jpeg;base64,") == 12
    assert "studio-slot-" not in r.html
    chart_div = r.html.split("data-chart=")[1]
    assert chart_div.split(">", 1)[1].lstrip().startswith("<svg")


# ------------------------------------------------------------------ image guards (no network needed)
@pytest.mark.parametrize("url,needle", [
    ("http://127.0.0.1/x.png", "non-public"), ("http://localhost/x.png", "non-public"),
    ("http://10.1.2.3/x.png", "non-public"), ("http://169.254.169.254/latest", "non-public"),
    ("http://[::1]/x.png", "non-public"), ("file:///C:/Windows/win.ini", "scheme"),
    ("ftp://x/y.png", "scheme"), ("data:text/html,<b>x</b>", "not an image"),
    ("data:image/png;base64,AAAA", "decodable"),
    ("data:image/svg+xml;base64," + base64.b64encode(b"<svg onload='x'/>").decode(), "SVG"),
])
def test_image_guards(url, needle):
    with ImageFetcher() as f:
        res = f.get(url)
    assert res.data_uri is None and needle in res.error


def test_image_allow_list_and_downscale():
    with ImageFetcher(ImageConfig(allow_domains=("example.org",))) as f:
        assert "allow-list" in f.get("https://evil.example.com/a.png").error
    big = Image.new("RGB", (3000, 1500), "blue")
    buf = io.BytesIO()
    big.save(buf, "PNG")
    with ImageFetcher(ImageConfig(max_edge_px=600)) as f:
        res = f.get("data:image/png;base64," + base64.b64encode(buf.getvalue()).decode())
    assert res.data_uri.startswith("data:image/jpeg") and (res.width, res.height) == (600, 300)
