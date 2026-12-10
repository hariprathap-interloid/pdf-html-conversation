"""Measure the live model on real pages: full-page and section mode.

python pdf-html-editor/backend/tools/measure.py <pdf> <page> [--sections N] [--model qwen3:8b]
Prints prompt/output tokens, seconds, done_reason and the validation result per request.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1]))            # pdf-html-editor/backend


from engine.autolayout import auto_layout  # noqa: E402

from editor import convert, ollama  # noqa: E402


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    pdf, page_no = Path(args[0]), int(args[1])
    n_sections = int(sys.argv[sys.argv.index("--sections") + 1]) if "--sections" in sys.argv else 1
    settings = ollama.ModelSettings(model=sys.argv[sys.argv.index("--model") + 1] if "--model" in sys.argv else ollama.DEFAULT_MODEL)
    lay = auto_layout(pdf)
    draft = convert.code_draft(lay, lambda b: f"assets/crops/{convert.crop_name(b)}", pages=[page_no])
    page = next(p for p in lay["pages"] if p["number"] == page_no)
    sids = draft.page_order[page_no]
    report = {"pdf": pdf.name, "page": page_no, "sections": len(sids), "runs": []}
    plans = [("page", [b for s in sids for b in draft.sections[s].blocks])]
    plans += [(f"section {sid}", draft.sections[sid].blocks) for sid in sids[:n_sections]]
    for name, blocks in plans:
        items, words, refs = convert.describe(blocks, page, lambda b: "x.png")
        system, user = convert.build_prompt(items, page)
        est, expect, budget = convert.output_budget(system, user, blocks)
        run = {"run": name, "chars": len(system) + len(user), "est_prompt_tokens": est, "expected_output": expect, "max_output": budget}
        if budget < 200:
            run["skipped"] = "does not fit in the context"
            report["runs"].append(run)
            print(json.dumps(run))
            continue
        t0 = time.time()
        last = [0.0]

        def tick(n, _text):
            if time.time() - last[0] > 15:
                last[0] = time.time()
                print(f"  ... {n} chunks, {time.time() - t0:.0f}s", flush=True)

        res = ollama.chat(settings, system, user, max_output=budget, on_token=tick)
        chk = convert.check(res.text, words, refs, res.truncated)
        run.update(prompt_tokens=res.prompt_tokens, output_tokens=res.output_tokens, seconds=res.seconds,
                   load_seconds=res.load_seconds, done_reason=res.done_reason,
                   chars_per_token=round((len(system) + len(user)) / max(1, res.prompt_tokens), 2),
                   tok_per_s=round(res.output_tokens / max(0.1, res.seconds - res.load_seconds), 1),
                   ok=chk.ok, reasons=chk.reasons, invented=chk.invented[:15], html=chk.html[:400])
        report["runs"].append(run)
        print(json.dumps(run, indent=1), flush=True)
    out = HERE.parent / f"measure_{pdf.stem}_p{page_no}.json"
    out.write_text(json.dumps(report, indent=1), encoding="utf-8")
    print("saved", out)


if __name__ == "__main__":
    main()
