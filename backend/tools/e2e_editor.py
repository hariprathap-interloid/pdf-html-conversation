"""End-to-end check of the editor, the way a person uses it (headless browser, JavaScript on):

  start the server (temporary workspace + template library)
  -> upload a PDF and sample data -> click a text block -> make it a Field -> type a data path
  -> Preview -> Save template -> render the saved folder with the CLI -> the mapped value is in the PDF

Usage: python backend/tools/e2e_editor.py [pdf] [--keep] [--headed]
Prints a JSON report; exit code 0 when every step passed.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
DEFAULT_PDF = ROOT.parent / "tests" / "fixtures" / "inspection_report.pdf"
MARK = "E2E-MAPPED-7731"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run(pdf: Path = DEFAULT_PDF, headed: bool = False, keep: bool = False) -> dict:
    from playwright.sync_api import sync_playwright

    work = Path(tempfile.mkdtemp(prefix="studio-e2e-"))
    (work / "ws").mkdir()
    (work / "tpl").mkdir()
    data_file = work / "data.json"
    data_file.write_text(json.dumps({"job": {"ref": MARK, "total": 1234.5}, "items": [{"name": "a"}]}), encoding="utf-8")
    port = _free_port()
    env = {**os.environ, "PYTHONPATH": str(BACKEND), "STUDIO_WORKSPACE": str(work / "ws"),
           "STUDIO_TEMPLATES": str(work / "tpl")}
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "studio.server:app", "--host", "127.0.0.1",
                               "--port", str(port)], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    base = f"http://127.0.0.1:{port}"
    steps: list[dict] = []

    def step(name, ok, **info):
        steps.append({"step": name, "ok": bool(ok), **info})
        if not ok:
            raise AssertionError(f"{name}: {info}")

    try:
        for _ in range(100):
            try:
                if httpx.get(f"{base}/api/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.2)
        else:
            raise RuntimeError("server did not start: " + server.stderr.read().decode(errors="replace")[-2000:])
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=not headed)
            page = browser.new_page(viewport={"width": 1600, "height": 1000})
            page.on("dialog", lambda d: d.accept("e2e-template") if d.type == "prompt" else d.accept())
            page.goto(base + "/")
            page.set_input_files('[data-testid="upload"] input[type=file] >> nth=0', str(pdf))
            page.set_input_files('[data-testid="upload"] input[type=file] >> nth=1', str(data_file))
            page.get_by_role("button", name="Create template").click()
            page.wait_for_url("**/#/p/*", timeout=120_000)
            pid = page.url.rsplit("/", 1)[-1]
            step("upload", len(pid) == 32, project=pid)

            proj = httpx.get(f"{base}/api/projects/{pid}").json()
            texts = [b for b in proj["layout"]["blocks"] if b["page"] == 1 and b["kind"] == "text" and b["role"] == "body"]
            step("auto layout found text", texts, blocks=len(proj["layout"]["blocks"]))
            target = max(texts, key=lambda b: (b["bbox"][2] - b["bbox"][0]) * (b["bbox"][3] - b["bbox"][1]))
            ov = page.locator('[data-testid="page-overlay"]')
            ov.wait_for()
            box = ov.bounding_box()
            pw_, ph_ = proj["layout"]["pages"][0]["width"], proj["layout"]["pages"][0]["height"]
            cx = box["x"] + (target["bbox"][0] + target["bbox"][2]) / 2 / pw_ * box["width"]
            cy = box["y"] + (target["bbox"][1] + target["bbox"][3]) / 2 / ph_ * box["height"]
            page.mouse.click(cx, cy)
            page.locator('[data-testid="inspector"]').wait_for()
            step("select block", target["id"] in page.locator('[data-testid="inspector"] h3').inner_text(), block=target["id"])

            page.select_option('[data-testid="kind"]', "field")
            page.fill('[data-testid="field-path"]', "job.ref")
            page.get_by_test_id("preview").click()
            page.locator('[data-testid="preview-image"]').wait_for(timeout=120_000)
            saved = httpx.get(f"{base}/api/projects/{pid}").json()["layout"]
            mapped = next(b for b in saved["blocks"] if b["id"] == target["id"])
            step("mapped and saved", mapped["kind"] == "field" and mapped["field"]["path"] == "job.ref")
            preview_pdf = httpx.get(f"{base}/api/projects/{pid}/preview.pdf").content
            step("preview shows the value", MARK in _pdf_text(preview_pdf))

            page.get_by_test_id("save-template").click()
            for _ in range(100):
                if (work / "tpl" / "e2e-template" / "template.html").is_file():
                    break
                time.sleep(0.2)
            step("template saved", (work / "tpl" / "e2e-template" / "template.html").is_file())
            browser.close()

        out_pdf = work / "cli.pdf"
        cli = subprocess.run([sys.executable, "-m", "studio", "render", str(work / "tpl" / "e2e-template"), str(data_file),
                              "-o", str(out_pdf)], cwd=ROOT, env=env, capture_output=True, text=True, timeout=180)
        step("CLI renders the saved template", cli.returncode == 0 and out_pdf.is_file(), stderr=cli.stderr[-800:])
        step("CLI output has the mapped value", MARK in _pdf_text(out_pdf.read_bytes()))
        return {"ok": True, "steps": steps, "workdir": str(work)}
    except AssertionError as e:
        return {"ok": False, "steps": steps, "error": str(e), "workdir": str(work)}
    finally:
        server.terminate()
        try:
            server.wait(timeout=20)
        except subprocess.TimeoutExpired:
            server.kill()
        if not keep:
            import shutil

            shutil.rmtree(work, ignore_errors=True)


def _pdf_text(raw: bytes) -> str:
    sys.path.insert(0, str(BACKEND))
    from studio.render import pdf_page_texts

    return "\n".join(pdf_page_texts(raw))


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    report = run(Path(args[0]) if args else DEFAULT_PDF, headed="--headed" in sys.argv, keep="--keep" in sys.argv)
    print(json.dumps(report, indent=1))
    sys.exit(0 if report["ok"] else 1)
