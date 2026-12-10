"""Phase 0 spike: check a rendered PDF against out/manifest.json and print PASS/FAIL/INFO.

Checks (all read from the PDF text with pdfplumber, not by eye):
  page-numbers   every page's footer reads "PAGE i / N" with N = real page count
  thead-repeat   the table header is on every page the 80-row table spans
  rows-intact    each row's first cell (R01) and last cell (#R01) are on the same page, once
  cards-intact   each card's top marker (C01) and caption marker (#C01) are on the same page, once
  section-break  each section heading is the topmost body text on its page
  side-by-side   left box on one page; right table overflows to the next page in the same column,
                 never left of the left box
  toc            TOC numbers from target-counter() equal the real heading pages      (INFO if absent)
  running-head   section name appears in the footer centre (named pages)          (INFO)

Run:  .venv\\Scripts\\python spikes\\phase0\\inspect_pdf.py [chrome|weasyprint ...]
"""
from __future__ import annotations

import json
import logging
import re
import sys
from collections import defaultdict
from pathlib import Path

import pdfplumber

logging.disable(logging.WARNING)
HERE = Path(__file__).resolve().parent
OUT = HERE / "out"
TOP_ZONE = 0.85 * 72   # @page top margin in pt: margin-box header lives above this
BOTTOM_ZONE = 0.75 * 72


class Report:
    def __init__(self, engine: str):
        self.engine, self.lines, self.fails = engine, [], 0

    def add(self, status: str, name: str, detail: str = ""):
        self.fails += status == "FAIL"
        self.lines.append((status, name, detail))
        print(f"  {status:4s}  {name:14s} {detail}")


def load(pdf_path: Path):
    with pdfplumber.open(pdf_path) as pdf:
        pages = []
        for p in pdf.pages:
            words = p.extract_words(keep_blank_chars=False, use_text_flow=False)
            pages.append({"h": p.height, "w": p.width, "words": words})
    return pages


def body_words(pg):
    return [w for w in pg["words"] if TOP_ZONE - 2 < w["top"] < pg["h"] - BOTTOM_ZONE]


def token_pages(pages):
    """token -> list of (page_no, word) for every exact word occurrence."""
    idx = defaultdict(list)
    for n, pg in enumerate(pages, 1):
        for w in pg["words"]:
            idx[w["text"]].append((n, w))
    return idx


def lines_of(words, tol=2.0):
    rows = defaultdict(list)
    for w in words:
        rows[round(w["top"] / tol)].append(w)
    return [" ".join(x["text"] for x in sorted(r, key=lambda w: w["x0"])) for _, r in sorted(rows.items())]


def check(engine: str, manifest: dict) -> Report:
    pdf_path = OUT / f"{engine}.pdf"
    rep = Report(engine)
    print(f"\n== {engine} ({pdf_path.name})")
    if not pdf_path.exists():
        rep.add("FAIL", "render", "no PDF (engine skipped or failed)")
        return rep
    pages = load(pdf_path)
    total = len(pages)
    idx = token_pages(pages)

    # page numbers
    bad = []
    for n, pg in enumerate(pages, 1):
        foot = " ".join(lines_of([w for w in pg["words"] if w["top"] > pg["h"] - BOTTOM_ZONE]))
        m = re.search(r"PAGE\s+0*(\d+)\s*/\s*0*(\d+)", foot)
        if not m or (int(m[1]), int(m[2])) != (n, total):
            bad.append(f"p{n}: {foot[-30:]!r}")
    rep.add("FAIL" if bad else "PASS", "page-numbers", f"{total} pages" + (f"; bad: {bad[:3]}" if bad else ""))

    # rows intact + thead repeat
    def rows_check(ids, label):
        problems, spans = [], set()
        for rid in ids:
            a, b = idx.get(rid, []), idx.get("#" + rid, [])
            if len(a) != 1 or len(b) != 1:
                problems.append(f"{rid}: first×{len(a)} last×{len(b)}")
            elif a[0][0] != b[0][0]:
                problems.append(f"{rid}: split p{a[0][0]}/p{b[0][0]}")
            else:
                spans.add(a[0][0])
        rep.add("FAIL" if problems else "PASS", label, f"{len(ids)} rows on pages {sorted(spans)}"
                + (f"; {problems[:3]}" if problems else ""))
        return spans

    spans = rows_check(manifest["table_rows"], "rows-intact")
    head = manifest["table_header_token"].lower()
    missing = [p for p in sorted(spans) if not any(w["text"].lower() == head for w in pages[p - 1]["words"])]
    rep.add("FAIL" if missing or len(spans) < 2 else "PASS", "thead-repeat",
            f"header on {len(spans) - len(missing)}/{len(spans)} table pages" + (f"; missing p{missing}" if missing else ""))

    # cards intact
    problems, cpages = [], set()
    for cid in manifest["cards"]:
        a, b = idx.get(cid, []), idx.get("#" + cid, [])
        if len(a) != 1 or len(b) != 1:
            problems.append(f"{cid}: top×{len(a)} caption×{len(b)}")
        elif a[0][0] != b[0][0]:
            problems.append(f"{cid}: split p{a[0][0]}/p{b[0][0]}")
        else:
            cpages.add(a[0][0])
    rep.add("FAIL" if problems else "PASS", "cards-intact",
            f"{len(manifest['cards'])} cards on pages {sorted(cpages)}" + (f"; {problems[:3]}" if problems else ""))

    # section breaks: heading is topmost body text on its page
    heading_page, problems = {}, []
    for s in manifest["sections"]:
        first = s["title"].split()[0]
        found = None
        for n, pg in enumerate(pages, 1):
            if n == 1:  # page 1 is the TOC, which lists every title
                continue
            bw = body_words(pg)
            if bw and " ".join(lines_of(bw)).find(s["title"]) != -1:
                top = min(bw, key=lambda w: (round(w["top"]), w["x0"]))
                if top["text"] == first:
                    found = n
                    break
                problems.append(f"'{s['title']}' p{n} under '{top['text']}'")
                found = n
                break
        heading_page[s["id"]] = found
        if found is None:
            problems.append(f"'{s['title']}' not found")
    rep.add("FAIL" if problems else "PASS", "section-break",
            ", ".join(f"{k}→p{v}" for k, v in heading_page.items()) + (f"; {problems}" if problems else ""))

    # side by side
    for variant, ids in manifest["side_by_side"].items():
        top, end = idx.get(f"LEFT-{variant}-TOP", []), idx.get(f"LEFT-{variant}-END", [])
        name = f"sbs-{'grid' if variant == 'G' else 'flex'}"
        if len(top) != 1 or len(end) != 1 or top[0][0] != end[0][0]:
            rep.add("FAIL", name, f"left box markers top×{len(top)} end×{len(end)} (split or missing)")
            continue
        lp = top[0][0]
        firsts = [idx.get(r, [(None, None)])[0] for r in ids]
        pages_used = sorted({n for n, _ in firsts if n})
        xs = [w["x0"] for n, w in firsts if w]
        col = min(xs) if xs else 0.0
        # Left-box text = words in the box's vertical band that start left of the right column.
        band = [w for w in pages[lp - 1]["words"]
                if top[0][1]["top"] - 1 <= w["top"] <= end[0][1]["bottom"] + 1 and w["x0"] < col - 1]
        left_right = max((w["x1"] for w in band), default=0.0)
        rows_ok = rows_check(ids, f"{name}-rows")
        problems = []
        if not band:
            problems.append(f"no left-box text left of the right column on p{lp}")
        if pages_used[:1] != [lp] or len(pages_used) < 2:
            problems.append(f"right table pages {pages_used} (expected to start on p{lp} and overflow)")
        if left_right >= col:
            problems.append(f"left box text reaches x={left_right:.0f} ≥ right column x={col:.0f} (overlap)")
        if xs and max(xs) - min(xs) > 1.5:
            problems.append(f"right column x drifts {min(xs):.0f}..{max(xs):.0f} across pages")
        rep.add("FAIL" if problems or not rows_ok else "PASS", name,
                f"left box p{lp} (x≤{left_right:.0f}); right rows p{pages_used} at x={min(xs):.0f}"
                + (f"; {problems}" if problems else ""))

    # TOC via target-counter()
    toc_lines = lines_of(body_words(pages[0]))
    got, missing = {}, []
    for s in manifest["sections"]:
        line = next((l for l in toc_lines if l.startswith(s["title"])), "")
        m = re.search(r"(\d+)\s*$", line[len(s["title"]):])
        got[s["id"]] = int(m[1]) if m else None
    if all(v is None for v in got.values()):
        rep.add("INFO", "toc", "target-counter() rendered nothing (unsupported)")
    else:
        wrong = {k: (v, heading_page[k]) for k, v in got.items() if v != heading_page[k]}
        rep.add("FAIL" if wrong else "PASS", "toc", "TOC numbers match headings" if not wrong else f"toc≠actual {wrong}")

    # running head via string-set
    hits = 0
    for s in manifest["sections"]:
        p = heading_page.get(s["id"])
        if p:
            foot = " ".join(lines_of([w for w in pages[p - 1]["words"] if w["top"] > pages[p - 1]["h"] - BOTTOM_ZONE]))
            hits += s["eyebrow"].split()[0] in foot
    rep.add("INFO", "running-head", f"section name in footer (named pages) on {hits}/{len(manifest['sections'])} section pages")
    return rep


def main():
    manifest = json.loads((OUT / "manifest.json").read_text(encoding="utf-8"))
    engines = sys.argv[1:] or ["chrome", "weasyprint"]
    summary = {}
    for e in engines:
        r = check(e, manifest)
        summary[e] = {"fails": r.fails, "checks": [list(x) for x in r.lines]}
    (OUT / "inspect_results.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    print("\n" + "  ".join(f"{e}: {'OK' if s['fails'] == 0 else str(s['fails']) + ' FAIL'}" for e, s in summary.items()))


if __name__ == "__main__":
    main()
