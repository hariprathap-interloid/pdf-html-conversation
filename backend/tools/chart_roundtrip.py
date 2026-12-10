"""Round trip: render every chart type in several containers with Chrome, then detect it back.

    python backend/tools/chart_roundtrip.py [out.pdf]

Prints a table of configured vs detected type. Used by tests/test_chart_roundtrip.py too.
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from studio.analyze import analyze_pdf  # noqa: E402
from studio.binder import bind  # noqa: E402
from studio.render import ChromeRenderer  # noqa: E402

DATA = {
    "cats": ["2019", "2020", "2021", "2022", "2023", "2024"],
    "a": [42, 55, 38, 61, 70, 66],
    "b": [20, 25, 30, 22, 28, 35],
    "c": [0.031, 0.035, 0.029, 0.041, 0.038, 0.036],
}
CASES = {
    "bar": [{"path": "a", "name": "A"}],
    "grouped-bar": [{"path": "a", "name": "A"}, {"path": "b", "name": "B"}],
    "stacked-bar": [{"path": "a", "name": "A"}, {"path": "b", "name": "B"}],
    "hbar": [{"path": "a", "name": "A"}],
    "line": [{"path": "a", "name": "A"}, {"path": "b", "name": "B"}],
    "bar+line": [{"path": "a", "name": "A", "mark": "bar"},
                 {"path": "c", "name": "C", "mark": "line", "axis": "right", "dash": True}],
}
CONTAINERS = {
    "filled": "background:#F7F8FA; border-radius:6px; padding:14px;",
    "bordered": "border:1px solid #CBD2D9; border-radius:8px; padding:14px;",
    "none": "padding:0;",
}


def build_html() -> tuple[str, list[tuple[str, str]]]:
    blocks, order = [], []
    for ctype, series in CASES.items():
        for cname, css in CONTAINERS.items():
            cfg = {"type": ctype, "data": {"category": "cats"}, "series": series, "width": 460, "height": 220}
            blocks.append(f'<section style="break-before:page"><h2>{ctype} / {cname}</h2>'
                          f'<div style="{css} width:520px">'
                          f"<div data-chart='{json.dumps(cfg)}'></div></div></section>")
            order.append((ctype, cname))
    html = ('<!DOCTYPE html><html><head><style>@page{size:Letter;margin:0.6in} body{font:10pt sans-serif}'
            'section:first-child{break-before:auto}</style></head><body>' + "".join(blocks) + "</body></html>")
    return bind(html, DATA).html, order


def run(out_pdf: Path | None = None, renderer: ChromeRenderer | None = None) -> list[dict]:
    html, order = build_html()
    if renderer is not None:
        pdf = renderer.render(html).pdf
    else:
        with ChromeRenderer() as r:
            pdf = r.render(html).pdf
    path = out_pdf or Path(tempfile.mkdtemp()) / "charts.pdf"
    path.write_bytes(pdf)
    facts = analyze_pdf(path)
    rows = []
    for (ctype, cname), page in zip(order, facts["pages"]):
        found = [c["type"] for c in page["charts"]]
        rows.append({"configured": ctype, "container": cname, "detected": found,
                     "ok": found == [ctype]})
    return rows


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    rows = run(out)
    for r in rows:
        print(f"{'OK  ' if r['ok'] else 'MISS'} {r['configured']:12s} {r['container']:9s} -> {r['detected']}")
    print(f"{sum(r['ok'] for r in rows)}/{len(rows)} correct")
