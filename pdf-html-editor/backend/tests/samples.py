"""Sample PDFs made here, for tests only (no files from elsewhere).

report   2 pages: title, label/value pairs, a table, paragraphs, a footer with page numbers
invoice  1 page: two columns, a coloured band, a totals table
scanned  2 pages that are only pictures of text (nothing for the text extractor)
"""
from __future__ import annotations

from pathlib import Path

REPORT = """<!DOCTYPE html><html><head><meta charset="utf-8"><style>
@page { size: A4; margin: 18mm 16mm 20mm;
  @bottom-center { content: "Page " counter(page) " of " counter(pages); font: 8pt sans-serif; color: #555; } }
body { font-family: sans-serif; font-size: 10pt; color: #1b1b1b; }
h1 { font-size: 20pt; color: #0b5394; margin: 0 0 4pt; } h2 { font-size: 13pt; margin: 14pt 0 6pt; }
.kv { display: grid; grid-template-columns: 40mm 1fr; gap: 3pt 8pt; }
.kv b { color: #444; }
table { border-collapse: collapse; width: 100%; } th, td { border: .5pt solid #999; padding: 3pt 5pt; text-align: left; }
th { background: #e8eef6; }
.next { break-before: page; }
</style></head><body>
<h1>Quarterly Maintenance Review</h1>
<div>Harlow Facilities Group · Operations Department</div>
<h2>Summary</h2>
<div class="kv"><b>Reference</b><span>QMR-2291</span><b>Period</b><span>April to June</span>
<b>Prepared by</b><span>T. Andersen</span><b>Sites covered</b><span>Seven</span></div>
<h2>Work orders</h2>
<table><thead><tr><th>Site</th><th>Opened</th><th>Closed</th><th>Average days</th></tr></thead><tbody>
<tr><td>North depot</td><td>42</td><td>39</td><td>3.4</td></tr>
<tr><td>Riverside office</td><td>18</td><td>18</td><td>1.9</td></tr>
<tr><td>Western yard</td><td>27</td><td>22</td><td>5.1</td></tr>
</tbody></table>
<p>Most requests concerned lighting and ventilation. Response times improved at every site except the western yard,
where two contractors were replaced during the quarter.</p>
<div class="next"><h2>Recommendations</h2>
<p>Schedule the ventilation survey before the summer peak. Keep the spare parts list for the western yard under weekly review.</p>
<p>Signed for the operations team, T. Andersen.</p></div>
</body></html>"""

INVOICE = """<!DOCTYPE html><html><head><meta charset="utf-8"><style>
@page { size: Letter; margin: 0.6in; }
body { font-family: serif; font-size: 11pt; color: #222; }
.band { background: #7a1f5c; color: #fff; padding: 10pt 14pt; font-size: 18pt; font-weight: bold; }
.cols { display: grid; grid-template-columns: 1fr 1fr; gap: 20pt; margin: 14pt 0; }
table { border-collapse: collapse; width: 100%; } td, th { padding: 4pt 6pt; border-bottom: .75pt solid #ccc; }
td.n, th.n { text-align: right; }
</style></head><body>
<div class="band">INVOICE 5530</div>
<div class="cols"><div><b>Bill to</b><br>Meridian Bakery<br>9 Copper Lane<br>Dunmore</div>
<div><b>Issued</b> 3 March<br><b>Due</b> 2 April<br><b>Terms</b> 30 days</div></div>
<table><tr><th>Item</th><th class="n">Qty</th><th class="n">Price</th><th class="n">Amount</th></tr>
<tr><td>Oven inspection</td><td class="n">1</td><td class="n">180.00</td><td class="n">180.00</td></tr>
<tr><td>Thermostat replacement</td><td class="n">2</td><td class="n">64.50</td><td class="n">129.00</td></tr>
<tr><td><b>Total</b></td><td></td><td></td><td class="n"><b>309.00</b></td></tr></table>
</body></html>"""


TRACKING = """<!DOCTYPE html><html><head><meta charset="utf-8"><style>
@page { size: A4; margin: 20mm; } body { font-family: sans-serif; font-size: 12pt; }
p { margin: 0 0 14pt; } .mono { font-family: monospace; font-size: 9pt; }
</style></head><body>
<p style="letter-spacing: 0">Normal spacing line for calibration</p>
<p style="letter-spacing: 2pt">WIDE TRACKED HEADING</p>
<p style="letter-spacing: -1pt">Tight negative tracking here</p>
<p class="mono" style="letter-spacing: 0.5pt">MONO LABEL WITH HALF POINT</p>
<p class="mono">MONO LABEL WITHOUT TRACKING</p>
</body></html>"""
TRACKING_EXPECT = [0.0, 2.0, -1.0, 0.5, 0.0]   # letter-spacing of each line above, in pt


# A footer whose text sits outside the body's left/right edges, and cards with soft drop shadows
# (Chrome prints a blurred box-shadow as a bigger dark rect under the card, through a soft mask).
CARDS = """<!DOCTYPE html><html><head><meta charset="utf-8"><style>
@page { size: A4; margin: 60pt 60pt 60pt 60pt;
  @bottom-left { content: "Confidential sample footer"; font: 8pt sans-serif; margin-left: -30pt; }
  @bottom-right { content: "Page " counter(page); font: 8pt sans-serif; white-space: nowrap; margin-right: -30pt; } }
body { font-family: sans-serif; font-size: 10pt; margin: 0; }
.card { border: 1pt solid #DDE3E8; border-radius: 4pt; padding: 10pt 12pt; margin: 0 0 24pt;
  box-shadow: 0 4pt 14pt rgba(20, 28, 28, .14); background: #fff; }
h1 { font-size: 20pt; margin: 0 0 18pt; }
</style></head><body>
<h1>Shadowed cards</h1>
<div class="card"><b>Client</b><br>Harbour Supply Co, Unit 4 Dock Road</div>
<div class="card"><b>Property</b><br>Warehouse, 2,400 square metres, built 1998</div>
<div class="card" style="page-break-before: always"><b>Notes</b><br>Second page card</div>
</body></html>"""
CARDS_FOOTER = ("Confidential", "Page")


def make_cards(path: Path) -> Path:
    return _print(CARDS, path)


def make_tracking(path: Path) -> Path:
    return _print(TRACKING, path)


def make_report(path: Path) -> Path:
    return _print(REPORT, path)


def make_invoice(path: Path) -> Path:
    return _print(INVOICE, path)


def make_scanned(path: Path) -> Path:
    from PIL import Image, ImageDraw

    pages = []
    for n in (1, 2):
        img = Image.new("RGB", (1240, 1754), "white")
        d = ImageDraw.Draw(img)
        d.rectangle((90, 90, 1150, 200), outline="black", width=3)
        for i, line in enumerate([f"Scanned page {n}", "Delivery note 7781", "Received in good condition"]):
            d.text((110, 110 + i * 30), line, fill="black")
        pages.append(img)
    pages[0].save(path, "PDF", resolution=150, save_all=True, append_images=pages[1:])
    return path


def _print(html: str, path: Path) -> Path:
    from engine.render import ChromeRenderer

    with ChromeRenderer() as r:
        path.write_bytes(r.render(html).pdf)
    return path


if __name__ == "__main__":
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    out = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    out.mkdir(parents=True, exist_ok=True)
    for name, fn in (("report", make_report), ("invoice", make_invoice), ("scanned", make_scanned),
                     ("tracking", make_tracking), ("cards", make_cards)):
        print(fn(out / f"{name}.pdf"))
