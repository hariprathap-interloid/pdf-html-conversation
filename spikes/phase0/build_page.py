"""Phase 0 spike: build ONE test HTML page from the client data, shared by both render engines.

Covers: 80-row repeat table, 12-card gallery, generated charts styled like the client's PDF
(page 7), side-by-side boxes where only the right one grows (grid and flex variants),
"PAGE X / Y" in @page margin boxes, forced section page breaks, and a TOC that uses
target-counter(). Writes out/test.html and out/manifest.json (what inspect_pdf.py checks).

Run:  .venv\\Scripts\\python spikes\\phase0\\build_page.py
"""
from __future__ import annotations

import base64
import html
import json
from pathlib import Path

import httpx
import vl_convert as vlc

HERE = Path(__file__).resolve().parent
OUT = HERE / "out"
FONTS = HERE / "fonts"
DATA = HERE.parents[2] / "pdf-mapping-wizard" / "backend" / "mocks" / "commercial_evaluation.json"

# Theme read from the client PDF (page 7 drawings and fonts), see CLAUDE.md "Phase 0 findings".
ACCENT = "#C1652B"
INK = "#191D21"
GRID = "#DCE1E6"
GREY_DARK = "#69727B"
GREY = "#98A1AA"
SANS = "Noto Sans"
MONO = "Noto Sans Mono"

TABLE_ROWS = 80
SIDE_ROWS = 45
IMG_TIMEOUT_S = 6.0
IMG_MAX_BYTES = 5_000_000


def esc(v) -> str:
    return html.escape("" if v is None else str(v))


def money(v, decimals: int = 0) -> str:
    return "—" if v is None else f"${v:,.{decimals}f}"


# ---------------------------------------------------------------- images (fetched on the server)

def fetch_image(url: str) -> tuple[str | None, str | None]:
    """Download an image with a timeout and size cap; return (data URI, None) or (None, reason)."""
    try:
        with httpx.stream("GET", url, timeout=IMG_TIMEOUT_S, follow_redirects=True) as r:
            r.raise_for_status()
            ctype = r.headers.get("content-type", "").split(";")[0].strip()
            if not ctype.startswith("image/"):
                return None, f"not an image ({ctype or 'no content-type'})"
            buf = bytearray()
            for chunk in r.iter_bytes():
                buf += chunk
                if len(buf) > IMG_MAX_BYTES:
                    return None, f"larger than {IMG_MAX_BYTES} bytes"
        return f"data:{ctype};base64,{base64.b64encode(bytes(buf)).decode()}", None
    except httpx.HTTPError as e:
        return None, f"{type(e).__name__}: {e}".strip()[:160]


# ---------------------------------------------------------------- chart data: both client shapes

def series_from_rows(rows: list[dict], category: str, fields: list[str]):
    """Shape 1, rows: assessed_values[] with .year/.land/.improved/.total."""
    cats = [str(r.get(category)) for r in rows]
    return cats, {f: [r.get(f) for r in rows] for f in fields}


def series_from_arrays(obj: dict, category: str, fields: list[str]):
    """Shape 2, parallel arrays: market.transactions.years[] + .volume[] + .median_price[]."""
    cats = [str(c) for c in obj[category]]
    return cats, {f: list(obj[f]) + [None] * (len(cats) - len(obj[f])) for f in fields}


def wide_records(cats, series):
    """One record per category; a null stays null (a gap), never zero."""
    return [{"cat": c, **{f: vals[i] for f, vals in series.items()}} for i, c in enumerate(cats)]


def long_records(cats, series, labels):
    return [{"cat": c, "series": labels[f], "value": vals[i]}
            for f, vals in series.items() for i, c in enumerate(cats)]


def _axis(**over):
    a = {"title": None, "domain": False, "ticks": False, "labelFont": MONO, "labelFontSize": 7,
         "labelColor": GREY, "labelPadding": 6, "grid": True, "gridColor": GRID,
         "gridDash": [2, 2], "gridWidth": 0.8, "tickCount": 5}
    a.update(over)
    return a


def _base(width, height, cats, records):
    return {
        "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
        "width": width, "height": height, "background": None,
        "config": {"view": {"stroke": None}, "font": SANS},
        "data": {"values": records},
        "encoding": {"x": {"field": "cat", "type": "ordinal", "sort": cats,
                           "scale": {"domain": cats},
                           "axis": _axis(grid=False, labelAngle=0, domain=True, domainColor=GRID)}},
    }


def combo_bar_line_svg(cats, series, bar_field, line_field, width, height) -> str:
    """Client page 7 'Transaction Volume & Median Price': orange bars + dashed black line, dual axis."""
    spec = _base(width, height, cats, wide_records(cats, series))
    spec["encoding"]["x"]["scale"].update(paddingInner=0.42, paddingOuter=0.2)
    spec["layer"] = [
        {"mark": {"type": "bar", "color": ACCENT},
         "encoding": {"y": {"field": bar_field, "type": "quantitative",
                            "axis": _axis(labelExpr="'$' + format(datum.value / 1e6, '.0f') + 'M'")}}},
        {"mark": {"type": "line", "color": INK, "strokeDash": [3, 3], "strokeWidth": 1.2,
                  "invalid": "break-paths-show-domains",
                  "point": {"shape": "square", "size": 16, "filled": True, "color": INK}},
         "encoding": {"y": {"field": line_field, "type": "quantitative", "scale": {"zero": False},
                            "axis": _axis(orient="right", grid=False,
                                          labelExpr="'$' + format(datum.value / 1e6, '.1f') + 'M'")}}},
    ]
    spec["resolve"] = {"scale": {"y": "independent"}}
    return vlc.vegalite_to_svg(vl_spec=spec)


def grouped_bar_svg(cats, series, labels, colors, width, height) -> str:
    """Grouped bars (assessed land vs improved). 2022 is all null in the client data -> empty slot."""
    spec = _base(width, height, cats, long_records(cats, series, labels))
    spec["encoding"]["x"]["scale"].update(paddingInner=0.3, paddingOuter=0.15)
    spec["mark"] = {"type": "bar"}
    spec["encoding"].update({
        "xOffset": {"field": "series", "sort": list(labels.values())},
        "y": {"field": "value", "type": "quantitative",
              "axis": _axis(labelExpr="'$' + format(datum.value / 1e3, ',.0f') + 'k'")},
        "color": {"field": "series", "legend": None,
                  "scale": {"domain": list(labels.values()), "range": colors}},
    })
    return vlc.vegalite_to_svg(vl_spec=spec)


def legend(items) -> str:
    return "".join(f'<span class="lg"><i style="background:{c}"></i>{esc(t)}</span>' for t, c in items)


# ---------------------------------------------------------------- page pieces

def rent_rows(roll: list[dict], n: int, prefix: str) -> list[dict]:
    rows = []
    for i in range(n):
        r = roll[i % len(roll)]
        rows.append({"id": f"{prefix}{i + 1:02d}", "unit": 100 + i + 1, **r})
    return rows


def rent_table(rows: list[dict], compact: bool = False) -> str:
    head = ("<tr><th>ID</th><th>Unit</th><th>Type</th><th>BR/BA</th><th>SF</th>"
            "<th>Status</th><th>Rent/mo</th><th>Annual</th><th>Key</th></tr>")
    if compact:
        head = "<tr><th>ID</th><th>Unit</th><th>BR/BA</th><th>Rent/mo</th><th>Key</th></tr>"
    body = []
    for r in rows:
        brba = f"{r.get('br')}/{r.get('ba')}"
        if compact:
            cells = [r["id"], r["unit"], brba, money(r.get("rent_month")), "#" + r["id"]]
        else:
            cells = [r["id"], r["unit"], r.get("lease_type"), brba, f"{r.get('unit_sf'):,}",
                     r.get("status"), money(r.get("rent_month")), money(r.get("annual")), "#" + r["id"]]
        body.append("<tr>" + "".join(f"<td>{esc(c)}</td>" for c in cells) + "</tr>")
    return (f'<table class="rt{" compact" if compact else ""}"><thead>{head}</thead>'
            f'<tbody>{"".join(body)}</tbody></table>')


def gallery(cards: list[dict], warnings: list[str]) -> str:
    out = []
    for i, c in enumerate(cards, 1):
        cid = f"C{i:02d}"
        uri, err = fetch_image(c["url"])
        if uri:
            media = f'<img src="{uri}" alt="">'
        else:
            warnings.append(f"gallery {cid} '{c['label']}': image failed ({err}) -> placeholder")
            media = '<div class="ph">image unavailable</div>'
        out.append(f'<div class="card"><span class="cid">{cid}</span>{media}'
                   f'<div class="cap">{esc(c["label"])} <span class="cend">#{cid}</span></div></div>')
    return f'<div class="gallery">{"".join(out)}</div>'


def side_by_side(variant: str, d: dict, roll: list[dict]) -> str:
    """Left summary box stays; right table overflows onto the next page."""
    v = d["valuation"] if isinstance(d.get("valuation"), dict) else {}
    facts = [(k.replace("_", " ").title(), v[k]) for k in list(v)[:6] if not isinstance(v[k], (dict, list))]
    lines = "".join(f"<div class='kv'><span>{esc(k)}</span><b>{esc(val)}</b></div>" for k, val in facts)
    left = (f'<div class="left box"><div class="mk">LEFT-{variant}-TOP</div>'
            f'<h3>Valuation summary</h3>{lines}<div class="mk">LEFT-{variant}-END</div></div>')
    right = f'<div class="right">{rent_table(rent_rows(roll, SIDE_ROWS, variant), compact=True)}</div>'
    return f'<div class="sbs sbs-{"grid" if variant == "G" else "flex"}">{left}{right}</div>'


def section(sid: str, eyebrow: str, title: str, body: str) -> str:
    return (f'<section class="sec" id="{sid}"><h2 class="h2" data-eyebrow="{esc(eyebrow)}">{esc(title)}</h2>'
            f'<div class="eyebrow">{esc(eyebrow)}</div>{body}</section>')


CSS = f"""
@font-face {{ font-family: "{SANS}"; src: url("../fonts/NotoSans-Regular.ttf"); font-weight: 400; }}
@font-face {{ font-family: "{SANS}"; src: url("../fonts/NotoSans-Bold.ttf"); font-weight: 700; }}
@font-face {{ font-family: "{MONO}"; src: url("../fonts/NotoSansMono-Regular.ttf"); font-weight: 400; }}
@font-face {{ font-family: "{MONO}"; src: url("../fonts/NotoSansMono-Bold.ttf"); font-weight: 700; }}

@page {{
  size: Letter;
  margin: 0.85in 0.75in 0.75in 0.75in;
  @top-left {{ content: "ABC VALUATIONS"; font: 700 8pt "{SANS}"; letter-spacing: .12em; color: {INK}; }}
  @top-right {{ content: "4810 SAN SIMEON DR / ABC260541"; font: 6.5pt "{MONO}"; color: {GREY}; }}
  @bottom-left {{ content: "ABC VALUATIONS"; font: 6.5pt "{MONO}"; color: {GREY}; }}
  @bottom-center {{ content: string(section); font: 6.5pt "{MONO}"; color: #C9CED3; }}
  @bottom-right {{ content: "PAGE " counter(page, decimal-leading-zero) " / " counter(pages, decimal-leading-zero);
                   font: 6.5pt "{MONO}"; color: {GREY_DARK}; }}
}}
* {{ box-sizing: border-box; }}
html {{ font: 8.5pt/1.4 "{SANS}"; color: {INK}; -webkit-print-color-adjust: exact; print-color-adjust: exact; }}
body {{ margin: 0; }}
h1 {{ font-size: 20pt; margin: 0 0 4pt; }}
.h2 {{ font-size: 16pt; margin: 0; padding-bottom: 4pt; border-bottom: 1.2pt solid {INK};
       string-set: section attr(data-eyebrow); }}
.eyebrow {{ font: 6.5pt "{MONO}"; letter-spacing: .14em; color: {ACCENT}; margin: 4pt 0 10pt; }}
.sec {{ break-before: page; }}
.toc ul {{ list-style: none; padding: 0; margin: 12pt 0; }}
.toc li {{ display: flex; align-items: baseline; gap: 4pt; margin: 4pt 0; }}
.toc li a {{ color: {INK}; text-decoration: none; }}
.toc li .dots {{ flex: 1; border-bottom: 0.8pt dotted {GREY}; }}
.toc li .pg::after {{ content: target-counter(attr(data-ref url), page); }}
.note {{ color: {GREY_DARK}; font-size: 7.5pt; }}

table.rt {{ width: 100%; border-collapse: collapse; font-size: 7.5pt; }}
table.rt thead {{ display: table-header-group; }}
table.rt th {{ font: 700 6.5pt "{MONO}"; letter-spacing: .06em; text-align: left; color: #fff;
              background: {INK}; padding: 4pt 5pt; }}
table.rt td {{ padding: 3pt 5pt; border-bottom: 0.6pt solid {GRID}; }}
table.rt tr {{ break-inside: avoid; }}
table.rt tbody tr:nth-child(even) td {{ background: #F4F6F8; }}
table.rt td:first-child {{ font-family: "{MONO}"; color: {ACCENT}; }}
table.rt td:last-child {{ font-family: "{MONO}"; color: {GREY}; font-size: 6.5pt; }}

.gallery {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 9pt; }}
.card {{ position: relative; height: 3.05in; border-radius: 4pt; overflow: hidden; break-inside: avoid;
         border: 0.8pt solid {GRID}; border-top: 2pt solid {ACCENT}; background: #EEF0F3; }}
.card img {{ width: 100%; height: 100%; object-fit: cover; display: block; }}
.card .ph {{ height: 100%; display: flex; align-items: center; justify-content: center; font: 6.5pt "{MONO}";
             color: {GREY}; background: repeating-linear-gradient(135deg, #E8EBEE 0 8pt, #F1F3F5 8pt 16pt); }}
.card .cid {{ position: absolute; top: 4pt; left: 6pt; font: 6pt "{MONO}"; color: {GREY_DARK}; }}
.card .cap {{ position: absolute; left: 0; right: 0; bottom: 0; padding: 14pt 8pt 6pt; color: #fff;
              font: 700 6.5pt "{MONO}"; letter-spacing: .06em; text-transform: uppercase;
              background: linear-gradient(transparent, rgba(25,29,33,.85)); }}
.card .cend {{ font-weight: 400; opacity: .6; text-transform: none; }}

.chart-card {{ border: 0.8pt solid {GRID}; border-radius: 4pt; padding: 14pt 16pt 10pt; margin-bottom: 14pt;
               break-inside: avoid; }}
.chart-card h3 {{ margin: 0; font-size: 10pt; }}
.chart-card .unit {{ float: right; font: 6pt "{MONO}"; color: #3B5B8C; letter-spacing: .08em; }}
.lg {{ font: 6pt "{MONO}"; color: {GREY_DARK}; margin-right: 12pt; letter-spacing: .06em; }}
.lg i {{ display: inline-block; width: 9pt; height: 2.5pt; margin-right: 4pt; vertical-align: middle; }}
.chart-card svg {{ display: block; margin-top: 6pt; max-width: 100%; height: auto; }}

.sbs {{ gap: 14pt; align-items: start; }}
.sbs-grid {{ display: grid; grid-template-columns: 2fr 3fr; }}
.sbs-flex {{ display: flex; align-items: flex-start; }}
.sbs-flex > .left {{ flex: 2; }} .sbs-flex > .right {{ flex: 3; }}
.box {{ border: 0.8pt solid {GRID}; border-left: 2.5pt solid {ACCENT}; border-radius: 4pt; padding: 10pt; }}
.box h3 {{ margin: 0 0 6pt; font-size: 10pt; }}
.kv {{ display: flex; justify-content: space-between; gap: 8pt; padding: 3pt 0; border-bottom: 0.6pt solid {GRID}; }}
.kv span {{ color: {GREY_DARK}; }}
.mk {{ font: 6pt "{MONO}"; color: {GREY}; }}
"""


def build() -> dict:
    d = json.loads(DATA.read_text(encoding="utf-8"))
    vlc.register_font_directory(str(FONTS))
    OUT.mkdir(exist_ok=True)
    warnings: list[str] = []
    roll = d["rent_roll"]

    cats_t, ser_t = series_from_arrays(d["market"]["transactions"], "years", ["volume", "median_price"])
    combo = combo_bar_line_svg(cats_t, ser_t, "volume", "median_price", 600, 150)
    cats_a, ser_a = series_from_rows(d["assessed_values"][::-1], "year", ["land", "improved"])
    grouped = grouped_bar_svg(cats_a, ser_a, {"land": "Land", "improved": "Improved"},
                              [ACCENT, GREY_DARK], 600, 150)
    for c, vals in zip(cats_a, zip(*ser_a.values())):
        if all(v is None for v in vals):
            warnings.append(f"assessed_values {c}: all values null -> empty slot in chart, not zero")

    sections = [
        ("s-rent", "PART V · INCOME CAPITALIZATION", "Rent Roll (80 rows)",
         '<p class="note">80 rows: the header repeats on every page; rows never split.</p>'
         + rent_table(rent_rows(roll, TABLE_ROWS, "R"))),
        ("s-photos", "PART II · PROPERTY ANALYSIS", "Subject Photographs",
         '<p class="note">12 cards, 4 columns; cards never split; the gallery flows to a new page.</p>'
         + gallery(d["photos"]["gallery"], warnings)),
        ("s-charts", "PART III · MARKET ANALYSIS", "Regional Transaction History",
         '<div class="chart-card"><span class="unit">VOLUME $M · MEDIAN $M</span>'
         '<h3>Transaction Volume &amp; Median Price — 10-Year</h3>'
         + legend([("VOLUME ($M)", ACCENT), ("MEDIAN PRICE ($M)", INK)]) + combo + "</div>"
         '<div class="chart-card"><span class="unit">USD</span><h3>Assessed Values — Land vs Improved</h3>'
         + legend([("LAND", ACCENT), ("IMPROVED", GREY_DARK)]) + grouped + "</div>"),
        ("s-grid", "SPIKE · SIDE BY SIDE", "Side by Side — CSS Grid", side_by_side("G", d, roll)),
        ("s-flex", "SPIKE · SIDE BY SIDE", "Side by Side — Flexbox", side_by_side("F", d, roll)),
    ]
    toc = "".join(f'<li><a href="#{sid}">{esc(t)}</a><span class="dots"></span>'
                  f'<span class="pg" data-ref="#{sid}"></span></li>' for sid, _, t, _ in sections)
    body = (f'<div class="toc"><h1>Phase 0 Render Spike</h1>'
            f'<div class="eyebrow">TABLE OF CONTENTS · target-counter() test</div><ul>{toc}</ul>'
            f'<p class="note">Built from commercial_evaluation.json. Every page carries "PAGE X / Y".</p></div>'
            + "".join(section(*s) for s in sections))
    # Running section name via NAMED PAGES (works in Chrome, which lacks string-set): each section
    # gets its own @page whose footer centre carries the section's name on all of its pages.
    # This overrides the string(section) footer, whose WeasyPrint result is recorded in CLAUDE.md.
    named = "".join(
        f'#{sid} {{ page: {sid}; }} @page {sid} {{ @bottom-center {{ content: "{eb}"; '
        f'font: 6.5pt "{MONO}"; color: #B5BCC3; letter-spacing: .1em; }} }}'
        for sid, eb, _, _ in sections)
    doc = (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Phase 0 spike</title>'
           f'<style>{CSS}{named}</style></head><body>{body}</body></html>')
    (OUT / "test.html").write_text(doc, encoding="utf-8")

    manifest = {
        "table_rows": [f"R{i:02d}" for i in range(1, TABLE_ROWS + 1)],
        "table_header_token": "Rent/mo",
        "cards": [f"C{i:02d}" for i in range(1, len(d["photos"]["gallery"]) + 1)],
        "sections": [{"id": sid, "title": t, "eyebrow": eb} for sid, eb, t, _ in sections],
        "side_by_side": {v: [f"{v}{i:02d}" for i in range(1, SIDE_ROWS + 1)] for v in ("G", "F")},
        "warnings": warnings,
    }
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


if __name__ == "__main__":
    m = build()
    print(f"wrote {OUT / 'test.html'}")
    for w in m["warnings"]:
        print("WARN", w)
