"""Phase 0 spike: render out/test.html with Chrome (Playwright) and WeasyPrint, time both,
and save PNG previews of every page.

WeasyPrint needs Pango on Windows. Point it at the DLLs before running, e.g.
    $env:WEASYPRINT_DLL_DIRECTORIES = "C:\\msys64\\ucrt64\\bin"
If Pango is missing, the WeasyPrint run is reported as unavailable; Chrome still runs.

Run:  .venv\\Scripts\\python spikes\\phase0\\render.py [--engine chrome|weasyprint|all]
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import pypdfium2 as pdfium

HERE = Path(__file__).resolve().parent
OUT = HERE / "out"
HTML_FILE = OUT / "test.html"


def render_chrome(pdf_path: Path) -> dict:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        version = browser.version
        page = browser.new_page()
        page.goto(HTML_FILE.as_uri(), wait_until="load")
        page.evaluate("() => document.fonts.ready.then(() => true)")
        page.pdf(path=str(pdf_path), prefer_css_page_size=True, print_background=True)
        browser.close()
    return {"engine_version": f"Chromium {version}"}


def render_weasyprint(pdf_path: Path) -> dict:
    try:
        import weasyprint  # raises OSError when the Pango/GTK DLLs are not found
    except Exception as e:  # noqa: BLE001 - any import failure means "engine unavailable"
        raise RuntimeError(f"WeasyPrint unavailable: {str(e).splitlines()[0][:200]}") from None
    weasyprint.HTML(filename=str(HTML_FILE)).write_pdf(str(pdf_path))
    return {"engine_version": f"WeasyPrint {weasyprint.__version__}"}


ENGINES = {"chrome": render_chrome, "weasyprint": render_weasyprint}


def previews(pdf_path: Path, engine: str) -> int:
    png_dir = OUT / "png"
    png_dir.mkdir(exist_ok=True)
    for old in png_dir.glob(f"{engine}_p*.png"):
        old.unlink()
    doc = pdfium.PdfDocument(str(pdf_path))
    for i, page in enumerate(doc, 1):
        page.render(scale=1.2).to_pil().save(png_dir / f"{engine}_p{i:02d}.png")
    n = len(doc)
    doc.close()
    return n


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", choices=[*ENGINES, "all"], default="all")
    args = ap.parse_args()
    if not HTML_FILE.exists():
        raise SystemExit("out/test.html missing: run build_page.py first")

    results = {}
    for name in (ENGINES if args.engine == "all" else [args.engine]):
        pdf_path = OUT / f"{name}.pdf"
        t0 = time.perf_counter()
        try:
            info = ENGINES[name](pdf_path)
        except RuntimeError as e:
            results[name] = {"ok": False, "error": str(e)}
            print(f"{name:11s} SKIPPED  {e}")
            continue
        secs = time.perf_counter() - t0
        pages = previews(pdf_path, name)
        results[name] = {"ok": True, "seconds": round(secs, 2), "pages": pages,
                         "bytes": pdf_path.stat().st_size, **info}
        print(f"{name:11s} {secs:6.2f}s  {pages} pages  {pdf_path.stat().st_size:,} bytes  {info['engine_version']}")
    (OUT / "render_results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
