"""Command line: python -m app.convert <pdf | --sample> [--model NAME] [--parts p1-2,p1-3] [--prepare-only]"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from . import pipeline
from .pipeline import PROJECTS, ROOT, Project


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf", nargs="?")
    ap.add_argument("--sample", action="store_true")
    ap.add_argument("--model")
    ap.add_argument("--parts")
    ap.add_argument("--prepare-only", action="store_true")
    a = ap.parse_args()
    if a.model:
        pipeline.save_settings({"model": a.model})
    if a.sample:
        out = PROJECTS / "_samples" / f"inspection-{int(time.time())}.pdf"
        subprocess.run([sys.executable, "-m", "app.sample", str(out)], cwd=ROOT, check=True)
        src = out
    else:
        src = Path(a.pdf)
    p = Project.create(src.name, src.read_bytes())
    w = pipeline.Worker()
    w._projects[p.id] = p
    w.submit_sync("prepare", p.id)
    print("project:", p.dir)
    if a.prepare_only:
        return
    ids = a.parts.split(",") if a.parts else [x["id"] for x in p.state["parts"] if x["kind"] == "content"]
    for i in ids:
        w.submit_sync("part", p.id, part_id=i)
    for x in p.state["parts"]:
        cur = x["attempts"][x["current"]] if x["current"] is not None else {}
        print(x["id"], x["status"], json.dumps({k: cur.get("compare", {}).get(k) for k in ("layout", "ink_off")}))
    print("document:", p.dir / "document.html")


if __name__ == "__main__":
    main()
