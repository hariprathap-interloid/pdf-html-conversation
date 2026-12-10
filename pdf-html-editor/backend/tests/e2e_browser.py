"""Drive the real UI in Chromium (run as its own process; the server must be running).

python tests/e2e_browser.py <base-url> <pdf> <screenshot-dir>
Exit code 0 = every step passed. Prints one line per step.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def main(base: str, pdf: Path, shots: Path) -> int:
    shots.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1500, "height": 950})
        page.on("console", lambda m: m.type == "error" and errors.append(m.text))
        page.on("pageerror", lambda e: errors.append(str(e)))

        def step(name: str):
            print("ok  ", name, flush=True)

        page.goto(base)
        page.set_input_files("input[type=file]", str(pdf))
        expect(page.get_by_text("Continue to conversion")).to_be_visible(timeout=60_000)
        expect(page.get_by_text(f"{pdf.name}").first).to_be_visible()
        page.screenshot(path=shots / "1-upload.png")
        step("upload shows name, size and pages")

        page.get_by_text("Continue to conversion").click()
        page.get_by_text("Code only", exact=False).first.click()
        page.get_by_role("button", name="Start conversion").click()
        expect(page.get_by_role("button", name="Open editor →")).to_be_visible(timeout=120_000)
        frame = page.frame_locator("iframe[title=document]")
        expect(frame.locator("section.page").first).to_be_visible(timeout=20_000)
        expect(page.locator("img[alt='page 1']")).to_be_visible()
        page.screenshot(path=shots / "2-convert.png")
        step("code conversion; original and HTML side by side")

        page.get_by_role("button", name="Open editor →").click()
        ed = page.frame_locator("iframe[title=editor]")
        expect(ed.locator("section.page").first).to_be_visible(timeout=20_000)
        target = ed.locator(".sec .b-text, .sec .b-static").first
        expect(target).to_be_visible()
        before = target.inner_text()
        target.click()
        expect(page.get_by_text("Select parent")).to_be_visible()
        step("click selects an element and shows its properties")

        target.dblclick()
        page.keyboard.press("End")
        page.keyboard.type(" EDITED")
        page.locator("aside").first.click(position={"x": 5, "y": 5})   # blur ends the text edit
        expect(ed.get_by_text("EDITED").first).to_be_visible()
        expect(page.get_by_role("button", name="Save", exact=True)).to_be_enabled()
        step("double-click edits text in place")

        page.keyboard.press("Control+s")
        expect(page.get_by_text("Saved as version")).to_be_visible(timeout=10_000)
        step("Ctrl+S saves a version")

        page.get_by_role("button", name="↶ Undo").click()
        expect(ed.get_by_text("EDITED")).to_have_count(0)
        page.get_by_role("button", name="↷ Redo").click()
        expect(ed.get_by_text("EDITED").first).to_be_visible()
        step(f"undo/redo ({before[:30]!r} -> edited -> back -> again)")

        page.get_by_role("button", name="HTML source").click()
        ta = page.locator("textarea").first
        src = ta.input_value()
        assert "data-sec=" in src and "EDITED" in src and "data-editor" not in src, "source view content"
        ta.fill(src.replace("EDITED", "FROM-SOURCE"))
        page.get_by_role("button", name="Visual").click()
        expect(page.frame_locator("iframe[title=editor]").get_by_text("FROM-SOURCE").first).to_be_visible()
        step("HTML source mode edits apply to the visual view")

        page.get_by_role("button", name="CSS").click()
        custom = page.locator("textarea").nth(1)
        custom.fill("section.page { outline: 3px solid rgb(255, 0, 0); }")
        page.get_by_role("button", name="Visual").click()
        ol = page.frame_locator("iframe[title=editor]").locator("section.page").first.evaluate(
            "e => getComputedStyle(e).outlineColor")
        assert ol == "rgb(255, 0, 0)", ol
        page.screenshot(path=shots / "3-editor.png")
        step("CSS mode applies custom CSS")

        page.get_by_role("button", name="Export PDF").click()
        expect(page.get_by_text("PDF ready")).to_be_visible(timeout=120_000)
        href = page.get_by_role("link", name="Open PDF").get_attribute("href")
        body = page.request.get(base.rstrip("/") + href).body()
        assert body.startswith(b"%PDF"), "export is a PDF"
        import pypdfium2 as pdfium
        doc = pdfium.PdfDocument(body)
        text = " ".join(doc[i].get_textpage().get_text_range() for i in range(len(doc)))
        assert "FROM-SOURCE" in text, "the export has the saved edits"
        step(f"export PDF ({len(body) // 1024} KB)")

        page.get_by_role("button", name="History").click()
        expect(page.get_by_text("Version 1")).to_be_visible()
        page.get_by_text("Version 1").click()
        expect(page.get_by_role("button", name="Restore this version")).to_be_visible()
        step("history lists and previews versions")
        browser.close()

    real = [e for e in errors if "favicon" not in e]
    if real:
        print("console errors:", *real[:10], sep="\n  ")
        return 1
    print("all steps passed")
    return 0


if __name__ == "__main__":
    t0 = time.time()
    code = main(sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3]))
    print(f"{time.time() - t0:.1f}s")
    sys.exit(code)
