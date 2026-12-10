"""Browser test of the AI paths against a fake model (tests/fake_ollama.py). The server must be running.

python tests/e2e_ai.py <base-url> <pdf> <screenshot-dir>
Starts its own fake model, points the server at it through the UI, and puts the old settings back at the end.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_ollama import FAKE, serve  # noqa: E402


def main(base: str, pdf: Path, shots: Path) -> int:
    shots.mkdir(parents=True, exist_ok=True)
    FAKE.mode = "good"
    fake = serve()
    fake_url = f"http://127.0.0.1:{fake.server_address[1]}"
    errors: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1500, "height": 950})
        page.on("console", lambda m: m.type == "error" and errors.append(m.text))
        page.on("pageerror", lambda e: errors.append(str(e)))
        old = page.request.get(base + "/api/settings").json()

        def step(name):
            print("ok  ", name, flush=True)

        try:
            page.goto(base)
            page.set_input_files("input[type=file]", str(pdf))
            page.get_by_text("Continue to conversion").click()
            page.get_by_text("AI: section by section").click()
            box = page.locator("div.rounded-lg", has=page.get_by_text("Local model", exact=True))
            box.locator("input").nth(0).fill(fake_url)
            box.locator("input").nth(1).fill("fake:1b")
            page.get_by_role("button", name="Test connection").click()
            expect(page.get_by_text("connected")).to_be_visible()
            step("model settings + test connection")

            page.get_by_role("button", name="Start conversion").click()
            expect(page.get_by_text("AI finished")).to_be_visible(timeout=120_000)
            chips = page.get_by_text("AI version", exact=True)
            expect(chips.first).to_be_visible()
            n_ai = chips.count()
            page.screenshot(path=shots / "ai-1-monitor.png")
            step(f"AI conversion monitored: {n_ai} part(s) rewritten")

            page.get_by_role("button", name="Answer").first.click()
            expect(page.get_by_text("passed the checks")).to_be_visible()
            expect(page.get_by_text("What the model wrote")).to_be_visible()
            page.get_by_role("button", name="Close").click()
            step("the model's answer can be inspected")

            page.get_by_role("button", name="Use code").first.click()
            expect(page.get_by_text("code version", exact=True).first).to_be_visible(timeout=10_000)
            assert page.get_by_text("AI version", exact=True).count() == n_ai - 1
            step("Use code switches a part back (and the list updates)")

            page.get_by_role("button", name="Open editor →").click()
            expect(page.frame_locator("iframe[title=editor]").locator("section.page").first).to_be_visible()
            sel = page.locator("select").filter(has_text="click in the document")
            sel.select_option(index=1)
            page.get_by_text("Tidy up: clean semantic HTML, same text").click()
            page.get_by_role("button", name="Ask the agent").click()
            expect(page.get_by_text("Proposal ready")).to_be_visible(timeout=60_000)
            page.get_by_role("button", name="Compare").click()
            expect(page.get_by_text("before and after")).to_be_visible()
            for i in (0, 1):
                fr = page.frame_locator("iframe[title=document]").nth(i)
                expect(fr.locator("[data-editor-hl]")).to_be_visible(timeout=10_000)
                box = fr.locator("[data-editor-hl]").bounding_box()
                assert box and box["height"] > 5, box
            page.screenshot(path=shots / "ai-2-compare.png")
            page.get_by_role("button", name="Close").click()
            page.get_by_role("button", name="Accept", exact=True).click()
            expect(page.get_by_text("Proposal ready")).to_have_count(0, timeout=10_000)
            sel.select_option(index=1)
            expect(page.get_by_role("button", name="Use code version")).to_be_visible()
            page.screenshot(path=shots / "ai-3-accepted.png")
            step("agent: proposal, compare, accept")
        finally:
            page.request.put(base + "/api/settings", data=old)
            browser.close()
            fake.shutdown()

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
