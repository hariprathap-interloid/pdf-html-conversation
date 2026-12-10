"""Command line.

  python -m studio render  <template-dir> [data.json] [-o out.pdf] [--html out.html] [--debug-markers]
  python -m studio check   <file.pdf> [--items N] [--page-pattern REGEX]
  python -m studio analyze <file.pdf> [-o facts.json] [--pages 1-3]

render uses the template's sample.json when no data file is given.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _render(a) -> int:
    from .images import ImageConfig, ImageFetcher
    from .pipeline import Template, generate
    from .render import ChromeRenderer

    tpl = Template.load(a.template)
    data_path = Path(a.data) if a.data else tpl.sample_path
    data = json.loads(data_path.read_text(encoding="utf-8"))
    cache = Path(a.cache) if a.cache else None
    with ChromeRenderer() as r, ImageFetcher(ImageConfig(cache_dir=cache)) as f:
        res = generate(tpl, data, renderer=r, fetcher=f, debug_markers=a.debug_markers)
    out = Path(a.output or (tpl.dir.name + ".pdf"))
    out.write_bytes(res.render.pdf)
    if a.html:
        Path(a.html).write_text(res.bound.html, encoding="utf-8")
    print(f"{out}  {res.render.pages} pages  {res.render.seconds}s  passes={res.render.passes}"
          + (f"  toc={res.render.toc_pages}" if res.render.toc_pages else ""))
    for w in res.warnings:
        print(f"  {w.level:7s} {w.code:22s} {w.path}  {w.message}")
    for b in res.render.blocked_requests:
        print(f"  blocked  {b}")
    return 0


def _check(a) -> int:
    from .verify import check_pdf
    rep = check_pdf(Path(a.pdf).read_bytes(), expect_items=a.items, page_number_pattern=a.page_pattern)
    print(f"{'OK' if rep.ok else 'FAIL'}  {rep.pages} pages, {rep.items} marked items")
    for p in rep.problems:
        print("  ", p)
    return 0 if rep.ok else 1


def _analyze(a) -> int:
    from .analyze import AnalyzeError, analyze_pdf
    try:
        facts = analyze_pdf(Path(a.pdf), pages=a.pages)
    except AnalyzeError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    text = json.dumps(facts, indent=2, ensure_ascii=False)
    if a.output:
        Path(a.output).write_text(text, encoding="utf-8")
        print(f"wrote {a.output}")
    else:
        print(text)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="studio")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("render")
    r.add_argument("template")
    r.add_argument("data", nargs="?")
    r.add_argument("-o", "--output")
    r.add_argument("--html")
    r.add_argument("--cache", help="image cache folder")
    r.add_argument("--debug-markers", action="store_true")
    r.set_defaults(fn=_render)
    c = sub.add_parser("check")
    c.add_argument("pdf")
    c.add_argument("--items", type=int)
    c.add_argument("--page-pattern")
    c.set_defaults(fn=_check)
    z = sub.add_parser("analyze")
    z.add_argument("pdf")
    z.add_argument("-o", "--output")
    z.add_argument("--pages")
    z.set_defaults(fn=_analyze)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
