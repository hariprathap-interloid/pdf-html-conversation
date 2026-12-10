# AI design mode: proposed approach (for review)

Status: proposal, December 2026. Nothing in this document has been built yet.

## Goal
Turn any digital PDF into an HTML design that matches the PDF within one screen pixel (0.75 pt), with a local AI model on the user's laptop.
The text will later be replaced by API data, so the HTML needs real structure (rows, tables, cards), not loose positioned pieces.

## What we learned from the first test
The model (`qwen2.5-coder:14b`, CPU) was given measured facts and asked to write the HTML **and the CSS**.

| Result (inspection report, page 1) | First answer | After one repair round |
|---|---|---|
| Median word offset (target ≤ 0.75 pt) | 9–43 pt | 43–44 pt |
| Boxes and lines in the right place | 2 of 10 | 0 of 10 |
| Time | 14 min | 13 min |

- It invented no text, colours or fonts: the checks worked.
- It got the **structure** wrong: label and value were stacked instead of side by side, and vertical gaps were left out.
- It could not use the measured differences to correct itself.
- About 900 output tokens per section went into CSS numbers: style that the PDF already gives us exactly.

**Conclusion:** the model should not spend tokens writing style.

## Proposed approach: the AI decides the structure, never the style

| Who | Does what |
|---|---|
| **PDF measurement** | Every element's position, size, font, colour, border, corner radius and background: exact, from the PDF. |
| **AI model** | Only the structure: which elements form a row, a table (columns and rows), a card, a list or a heading; which text is a label and which is a value. |
| **Code generator** | Builds the HTML from the AI's structure, with CSS written only from the measured values. |
| **User** | Sees the measured report, corrects the structure with a prompt or in the editor, and accepts. |

### 1. What the model sees
A short list of element ids, kinds and positions, with a few words of each text. No style details.

```
T5 text x=40 y=101 w=65 h=10 "Job Number:"
T6 text x=160 y=101 w=49 h=10 "SV260541"
L7 line x=158 y=113 w=242
B10 box x=40 y=110 w=515 h=90 (contains T11)
```

### 2. What the model answers
Only ids and structure words, as compact JSON:

```json
{"groups": [
  {"type": "header-bar", "items": ["B1"]},
  {"type": "rows", "label-value": [["T5","T6"], ["T8","T9"], ["T11","T12"]]},
  {"type": "table", "columns": 3, "header": ["T30","T31","T32"], "rows": [["T33","T34","T35"]]},
  {"type": "card", "box": "B10", "items": ["T11"]}
], "roles": {"T3": "title", "T6": "value", "T9": "value"}}
```

- About **100–300 tokens per section**, against 900–2,300 now. That's roughly 30–80 seconds per section on the laptop.
- The model never writes text, so it **cannot invent content**.

### 3. Checks on the answer (automatic)
- Every id exists, and is used at most once.
- The geometry agrees with the answer:
  - row items really sit side by side;
  - table cells line up in columns;
  - card items lie inside their box.
- If a group fails, it is ignored and that part falls back to plain measured placement. The user sees which group failed and why.

### 4. Building the HTML
- **Rows** become flex rows, **tables** become `<table>`, **cards** become a `div` with the measured background, border and radius, and **lists** become `<ul>`.
- Every width, gap, padding, font, colour and radius comes from the measurement.
- Text is placed on the PDF's baselines with the existing Chrome-measured alignment step.

### 5. The measured report and the user's controls
- After each section the user sees:
  - the scores: word offset, boxes in place, fill difference;
  - the list of differences;
  - an overlay image (cyan = only in the PDF, red = only in the HTML).
- The user can:
  - **accept** the section;
  - **write a prompt** ("this is a table with 4 columns", "these two cards are one row"), which asks the model again for the **structure only**;
  - **fix it by hand**: select elements → "make row / table / card".
- Repair rounds only run when the user asks.

## What carries over from what's built
- Kept:
  - the facts reader ([backend/editor/facts.py](../backend/editor/facts.py)), simplified for the model;
  - the measuring ([backend/editor/measure.py](../backend/editor/measure.py));
  - the content checks;
  - the per-section frame.
- Dropped: the prompt that makes the model write CSS ([backend/editor/design.py](../backend/editor/design.py) and [backend/tools/design_try.py](../backend/tools/design_try.py)). Remove it, or keep it as a record, as the reviewers decide.
- Note: the code generator builds CSS from measurements, which is also what Code only mode does. Code only stays frozen. The new generator takes its layout from the AI's structure, not from position rules.

## Prototype plan
1. A structure prompt plus the JSON check, tested headless on 6+ different digital PDFs. These are made by our sample generator plus the user's own uploads.
2. A generator that turns the structure into HTML/CSS, with the same measurement as above.
3. A Convert-step option "AI design (prototype)" with the review screen: report, overlay, prompt, accept.
4. Attempts saved per project, so they survive a restart.

## Success criteria for the prototype

| Measure | Target |
|---|---|
| Median word offset | ≤ 0.75 pt |
| Missing text or pictures | none |
| Boxes and lines within 0.75 pt | ≥ 95 % |
| Tables recognised as tables | most of them, and fixable with one prompt |
| Time per page on the laptop | ≤ 3 minutes |

## Open questions for the reviewers
1. Is it acceptable that the AI decides the structure and roles but never writes CSS values?
2. Should the CSS-writing experiment code be removed now, or kept as a record?
3. Which real PDFs should be in the test set?
