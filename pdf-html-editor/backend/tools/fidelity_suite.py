"""Run tools/fidelity.py over several PDFs and print one summary row per PDF.
python tools/fidelity_suite.py <out-dir> <pdf> [<pdf> ...]"""
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
out = Path(sys.argv[1])
rows = []
for pdf in sys.argv[2:]:
    d = out / Path(pdf).stem
    subprocess.run([sys.executable, str(HERE / "fidelity.py"), pdf, str(d)], capture_output=True, text=True)
    try:
        rep = json.loads((d / "report.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        rows.append((Path(pdf).stem, "FAILED")); continue
    pp = [p for p in rep["pages"] if p.get("view") == "pdf"]
    sc = [p for p in rep["pages"] if p.get("view") == "screen"]
    words = sum(p["words"] for p in pp) or 1
    rows.append((Path(pdf).stem, f"pages {rep['pages_original']}->{rep['pages_html']}",
                 f"missing {sum(len(p['missing']) for p in pp)}",
                 f"med {max((p['move_median_pt'] or 0) for p in pp):.2f}pt",
                 f">0.5pt {sum(p['over_0_5pt'] for p in pp) / words:.0%}",
                 f">2pt {sum(p['over_2pt'] for p in pp) / words:.0%}",
                 f"fill pdf {max(p['fill_diff'] for p in pp):.3f}",
                 f"fill screen {max((p['fill_diff'] for p in sc), default=0):.3f}",
                 f"edges med {max((p.get('edge_median_pt') or 0) for p in pp):.2f}pt",
                 f">1pt {sum(p.get('edges_over_1pt', 0) for p in pp)}/{sum(p.get('edges_matched', 0) for p in pp)}",
                 f"align max {rep.get('align', {}).get('shift_max_pt', 0)}pt",
                 f">1pt {rep.get('align', {}).get('shifts_over_1pt', 0)}"))
for r in rows:
    print("  ".join(str(c).ljust(14) for c in r))
