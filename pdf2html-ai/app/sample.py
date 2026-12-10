"""Generate a test PDF (fictional content) with typical document design:
coloured header bar with a logo picture, label/value rows, a rounded card,
a table with a shaded header, a signature row and a footer.
"""
from __future__ import annotations

import base64
import io
from pathlib import Path

from PIL import Image, ImageDraw


def _logo() -> str:
    img = Image.new("RGB", (240, 80), "#ffffff")
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((4, 4, 76, 76), 14, fill="#f2a900")
    d.polygon([(22, 58), (40, 18), (58, 58)], fill="#ffffff")
    d.rectangle((90, 22, 230, 34), fill="#14365d")
    d.rectangle((90, 46, 190, 56), fill="#7a8ca3")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


HTML = """<!doctype html><html><head><meta charset="utf-8"><style>
@page{{size:A4;margin:0}}
body{{margin:0;font-family:Arial,Helvetica,sans-serif;color:#222;font-size:9.5pt}}
.sheet{{width:595pt;height:841pt;position:relative;box-sizing:border-box;padding:28pt 34pt}}
.bar{{background:#14365d;color:#fff;border-radius:6pt;padding:12pt 16pt;display:flex;align-items:center;justify-content:space-between}}
.bar img{{width:90pt;height:30pt;background:#fff;border-radius:3pt}}
.bar h1{{margin:0;font-size:17pt;letter-spacing:.5pt}}
.bar .ref{{font-size:8.5pt;color:#cfe0f5;text-align:right}}
.grid{{display:grid;grid-template-columns:1fr 1fr;column-gap:30pt;margin-top:20pt}}
.row{{display:flex;border-bottom:.75pt solid #c9d3df;padding:5pt 0}}
.row b{{width:95pt;color:#4a5a70;font-weight:700}}
h2{{font-size:11pt;color:#14365d;margin:22pt 0 8pt;text-transform:uppercase;letter-spacing:.4pt}}
.card{{border:1pt solid #f2a900;background:#fff8e6;border-radius:8pt;padding:10pt 14pt;line-height:1.45}}
table{{width:100%;border-collapse:collapse;margin-top:4pt}}
th{{background:#e8eef5;color:#14365d;text-align:left;padding:6pt 8pt;font-size:9pt;border-bottom:1.5pt solid #14365d}}
td{{padding:6pt 8pt;border-bottom:.75pt solid #dde3ea}}
td.n{{text-align:right}}
.ok{{color:#1b7f3b;font-weight:700}} .bad{{color:#b3261e;font-weight:700}}
.sign{{display:flex;gap:30pt;margin-top:34pt}}
.sign div{{flex:1;border-top:1pt solid #222;padding-top:5pt;font-size:8.5pt;color:#555}}
.foot{{position:absolute;left:34pt;right:34pt;bottom:22pt;display:flex;justify-content:space-between;font-size:7.5pt;color:#888;border-top:.75pt solid #ccc;padding-top:6pt}}
</style></head><body><div class="sheet">
<div class="bar"><img src="{logo}"><h1>EQUIPMENT INSPECTION REPORT</h1><div class="ref">Report No. NR-4471<br>Issued 14 March 2026</div></div>
<div class="grid">
 <div><div class="row"><b>Customer</b><span>Harbour Lane Foods Ltd</span></div>
      <div class="row"><b>Site</b><span>Unit 7, Kestrel Park</span></div>
      <div class="row"><b>Contact</b><span>M. Okafor</span></div></div>
 <div><div class="row"><b>Equipment</b><span>Cold room compressor</span></div>
      <div class="row"><b>Serial No.</b><span>CR-88213-B</span></div>
      <div class="row"><b>Inspector</b><span>T. Lindqvist</span></div></div>
</div>
<h2>Summary</h2>
<div class="card">The compressor runs within its rated range. Two door seals show wear and the condenser fins need cleaning. No refrigerant leak was found during the pressure test. A follow-up visit is advised within 60 days.</div>
<h2>Checks performed</h2>
<table><tr><th>Item</th><th>Method</th><th>Reading</th><th>Result</th></tr>
<tr><td>Suction pressure</td><td>Gauge set</td><td class="n">2.4 bar</td><td class="ok">Pass</td></tr>
<tr><td>Discharge pressure</td><td>Gauge set</td><td class="n">14.9 bar</td><td class="ok">Pass</td></tr>
<tr><td>Room temperature</td><td>Probe</td><td class="n">3.1 °C</td><td class="ok">Pass</td></tr>
<tr><td>Door seal, left</td><td>Visual</td><td class="n">Worn</td><td class="bad">Fail</td></tr>
<tr><td>Condenser fins</td><td>Visual</td><td class="n">Dusty</td><td class="bad">Fail</td></tr>
</table>
<div class="sign"><div>Inspector signature</div><div>Customer signature</div><div>Date</div></div>
<div class="foot"><span>Northridge Refrigeration Services</span><span>Page 1 of 1</span></div>
</div></body></html>"""


def make_sample(out_pdf: Path, renderer=None) -> Path:
    """Write the sample PDF. Uses the given Renderer's Chromium, or starts one."""
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    html_path = out_pdf.with_suffix(".source.html")
    html_path.write_text(HTML.format(logo=_logo()), encoding="utf-8")
    own = renderer is None
    if own:
        from .compare import Renderer
        renderer = Renderer(144)
    try:
        renderer.pdf(html_path, out_pdf)
    finally:
        if own:
            renderer.close()
    return out_pdf


if __name__ == "__main__":
    import sys
    print(make_sample(Path(sys.argv[1] if len(sys.argv) > 1 else "samples/inspection.pdf")))
