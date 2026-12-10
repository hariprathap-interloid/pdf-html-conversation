"""Try the AI design mode headless: facts -> model writes HTML+CSS -> checks -> Chrome -> measured report.

python tools/design_try.py <pdf> <out-dir> [--page 1] [--sections all|1,3] [--rounds 1]
                           [--model qwen2.5-coder:14b] [--url http://127.0.0.1:11434] [--section-tokens 300]

--rounds N: after the first answer, N automatic repair rounds that send every measured difference back
(in the app the user chooses the differences and may add a prompt; here all are sent).
Writes doc-r<round>.html / html-r<round>.pdf, report.json, s<id>-r<round>.png overlays.
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1]))

import pypdfium2 as pdfium  # noqa: E402

from editor import convert, design, measure  # noqa: E402
from editor.facts import section_facts  # noqa: E402
from editor.ollama import CONTEXT, ModelSettings, chat, estimate_tokens  # noqa: E402
from editor.store import Store  # noqa: E402


def arg(name, default):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default


def main():
    pdf_path = Path(sys.argv[1]).resolve()
    out = Path(sys.argv[2]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    page_no = int(arg("--page", 1))
    rounds = int(arg("--rounds", 1))
    settings = ModelSettings(url=arg("--url", "http://127.0.0.1:11434"), model=arg("--model", "qwen2.5-coder:14b"),
                             num_ctx=int(arg("--ctx", CONTEXT)))
    from engine.autolayout import auto_layout

    work = Path(tempfile.mkdtemp(prefix="design_"))
    st = Store(work)
    pid = st.create(pdf_path.read_bytes(), pdf_path.name)["id"]
    d = st.dir(pid)
    layout = auto_layout(d / "original.pdf")
    pdf = pdfium.PdfDocument(str(d / "original.pdf"))
    draft = convert.code_draft(layout, st.crop_src(pid, pdf), section_tokens=int(arg("--section-tokens", 300)))
    fonts = d / "files" / "assets" / "fonts"
    fonts.mkdir(parents=True, exist_ok=True)
    for f in draft.fonts:
        shutil.copy2(f, fonts / f.name)
    page = next(p for p in draft.pages if p["number"] == page_no)
    m = [float(v) for v in page.get("margin") or [36, 36, 36, 36]]
    sids = draft.page_order.get(page_no, [])
    pick = arg("--sections", "all")
    if pick != "all":
        sids = [sids[int(i) - 1] for i in pick.split(",")]
    order = draft.page_order[page_no]
    units = {}
    for sid in sids:
        sec = draft.sections[sid]
        i = order.index(sid)
        cursor = draft.sections[order[i - 1]].bottom if i else m[0]
        frame = (m[3], sec.top, float(page["width"]) - m[1], sec.bottom)
        facts = section_facts(sec.blocks, page, frame, d / "original.pdf", st.crop_src(pid, pdf))
        if not facts.words and not facts.refs:
            continue
        units[sid] = {"frame": frame, "cursor": cursor, "facts": facts, "blocks": sec.blocks, "history": []}
    print(f"{pdf_path.name} p{page_no}: {len(units)} section(s) for the model {settings.model}", flush=True)
    bodies: dict[str, tuple[str, str]] = {}
    report = {"pdf": pdf_path.name, "page": page_no, "model": settings.model, "rounds": []}
    for rnd in range(rounds + 1):
        t_round = time.time()
        for sid, u in units.items():
            prev = u["history"][-1] if u["history"] else None
            if prev and not prev.get("report", {}).get("diffs") and prev["ok"]:
                continue                       # nothing left to fix
            previous = design.previous_for_prompt(prev["css"], prev["inner"], sid) if prev and prev["inner"] else ""
            diffs = (prev or {}).get("report", {}).get("diffs", []) + (prev or {}).get("reasons", [])
            system, user = design.build_prompt(u["facts"], previous, diffs)
            prompt_tok = estimate_tokens(system) + estimate_tokens(user)
            expect = design.expected_tokens(u["facts"])
            budget = max(0, min(int(expect * 1.7) + 200, settings.num_ctx - prompt_tok - 64))
            if budget < 200:
                print(f"  {sid}: prompt too long ({prompt_tok} tokens)", flush=True)
                continue
            res = chat(settings, system, user, max_output=budget)
            chk = design.check_answer(res.text, u["facts"], sid, res.truncated)
            inner = convert.place_pictures(chk.html, u["facts"].refs, u["blocks"]) if chk.html else ""
            if inner:
                bodies[sid] = (design.frame_html(inner, chk.css, u["frame"], u["cursor"]), "ai")
            u["history"].append({"round": rnd, "ok": chk.ok, "reasons": chk.reasons, "notes": chk.notes,
                                 "css": chk.css, "inner": inner, "answer": res.text,
                                 "prompt_tokens": res.prompt_tokens, "est_prompt": prompt_tok,
                                 "output_tokens": res.output_tokens, "expect": expect, "budget": budget,
                                 "seconds": res.seconds, "done": res.done_reason,
                                 "unmeasured": len(chk.unmeasured_lengths)})
            print(f"  r{rnd} {sid}: {res.output_tokens} tok (expected {expect}) in {res.seconds:.0f}s, "
                  f"{'ok' if chk.ok else 'FAILED: ' + '; '.join(chk.reasons)}"
                  f"{'; ' + str(len(chk.unmeasured_lengths)) + ' unmeasured lengths' if chk.unmeasured_lengths else ''}",
                  flush=True)
        doc = convert.assemble(draft, bodies, pdf_path.stem)
        (out / f"doc-r{rnd}.html").write_text(doc, encoding="utf-8")
        printed = measure.render_pdf(doc, d / "files" / "assets")
        (out / f"html-r{rnd}.pdf").write_bytes(printed)
        summary = []
        for sid, u in units.items():
            if not u["history"]:
                continue
            h = u["history"][-1]
            rep = measure.section_report(d / "original.pdf", printed, page_no - 1, u["frame"], u["facts"].elements,
                                         out / f"{sid}-r{rnd}.png")
            h["report"] = rep
            summary.append({"sid": sid, "ok": h["ok"], "words": rep["words"], "missing": rep["words_missing"],
                            "word_median": rep["word_median_pt"], "words_off": rep["words_off"],
                            "shapes": f"{rep['shapes_ok']}/{rep['shapes']}", "fill": rep["fill_diff"],
                            "diffs": rep["diffs_total"], "seconds": h["seconds"], "tokens": h["output_tokens"]})
            print(f"  r{rnd} {sid}: words {rep['words_matched']}/{rep['words']} median {rep['word_median_pt']}pt, "
                  f"{rep['words_off']} off >0.75pt; shapes ok {rep['shapes_ok']}/{rep['shapes']}; "
                  f"fill {rep['fill_diff']}; {rep['diffs_total']} difference(s)", flush=True)
            for dd in rep["diffs"][:6]:
                print(f"      - {dd}", flush=True)
        report["rounds"].append({"round": rnd, "seconds": round(time.time() - t_round), "sections": summary})
    report["units"] = {sid: {"facts": u["facts"].text, "history": u["history"]} for sid, u in units.items()}
    (out / "report.json").write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    pdf.close()
    shutil.rmtree(work, ignore_errors=True)
    print("saved", out)


if __name__ == "__main__":
    main()
