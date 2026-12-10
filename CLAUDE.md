# HTML Template Studio

The successor to `../pdf-mapping-wizard`. It turns a client's PDF (invoices, reports) into a reusable **HTML/CSS template**. A person confirms and improves the template once per document type. After that, every document is the template plus mapped JSON data, printed to PDF. Layout is the print engine's job: tables, galleries and sections flow onto as many pages as they need.

**Status (2026-12-10): Phases 0, 1 and 2 (prototype) are done.** The engine is Chrome. The generic backend works, and the **template editor** (FastAPI + React) builds a template from any PDF without code. 134 tests pass, including a browser end-to-end test. **Next:** user feedback on the editor prototype, then Phase 3 (AI assist).

## Start here (next session)

1. Read **`docs/template-spec.md`**. It is the template contract that the editor (Phase 2) and the AI (Phase 3) must produce.
2. Run the tests: `.venv\Scripts\python -m pytest backend\tests -q` (about 2 min; needs Chromium: `python -m playwright install chromium`, and `frontend\dist` for the browser test).
3. Run the editor: **`start.cmd`** (or `scripts\start.ps1 [-Rebuild] [-Port 8000]`) → http://127.0.0.1:8000. It installs missing packages, builds the frontend if needed, and serves API + editor on one port. Projects go to `workspace\` (gitignored); saved templates to `templates\<slug>\`. Frontend dev: `npm --prefix frontend run dev` (:5173, proxies `/api` to :8000).
4. CLI (`$env:PYTHONPATH="backend"` first):
   - `python -m studio render templates\invoice [data.json] -o out.pdf --html out.html [--debug-markers]`
   - `python -m studio check out.pdf --page-pattern "Page\s*(\d+)\s*of\s*(\d+)"`
   - `python -m studio analyze any.pdf -o facts.json [--pages 1-3]`
5. Keep this file up to date as decisions are made. It is the project's memory between sessions.

## Code map (Phase 1)

| Path | What it does |
|---|---|
| `backend/studio/paths.py` | Data path grammar: `a.b[0]`, `["k.dot"]`, `$.root`, `.`, `@index` / `@number`. `MISSING` is distinct from `null`. |
| `backend/studio/formats.py` | Locale-neutral text, number, currency, percent, date and compact formats. Bad data gives a warning, never an exception. |
| `backend/studio/binder.py` | Template + data → `(html, warnings, toc_targets)`. Covers repeat / repeat-self, image, chart, regions → `@page` margin-box CSS (values CSS-escaped), named pages, sanitizer, and debug markers. |
| `backend/studio/charts.py` | `data-chart` JSON → normalized series (rows or parallel arrays) → Vega-Lite → SVG. Style comes from config `style`, then template `--chart-*` CSS variables, then neutral defaults. |
| `backend/studio/images.py` | Server-side fetch with an SSRF guard on every redirect hop, allow-list, byte and pixel caps, Pillow decode check, downscale and re-encode, memory and disk cache. |
| `backend/studio/render.py` | Persistent Chromium; JavaScript off; every request routed (only the page and the template's `assets/`); two-pass TOC (`@@T<n>@@` markers, absolutely positioned). |
| `backend/studio/verify.py` | Generic PDF checks: repeated items never split (debug markers), and page numbers right on every page. |
| `backend/studio/analyze.py` | Generic facts for any PDF: page size, rotation, crop box, text lines, fonts mapped to open families, a pixel-based palette, candidate boxes, and **chart type detected from the drawings** (bar, grouped-bar, stacked-bar, hbar, line, bar+line). Broken files give a clean `AnalyzeError`. |
| `backend/tools/chart_roundtrip.py` | Renders every chart type in 3 containers (filled box, bordered box, none), then analyses the PDF: **18/18 detected correctly**. Run by the tests. |
| `backend/studio/pipeline.py` | `Template.load(dir)` + `generate(template, data, renderer=…)`. |
| `templates/invoice/`, `templates/commercial-evaluation/` | Hand-built **test-case** templates: `template.html`, `sample.json`, `assets/fonts`. |

## Code map (Phase 2: editor)

| Path | What it does |
|---|---|
| `backend/studio/autolayout.py` | Any PDF → first `layout.json` with no AI. Words → segments → paragraphs; boxes/rules/marks from drawings (fill colour checked against rendered pixels); images, rotated text and small vector art → static crops; detected charts → crops that remember `detected.chart` + `style` (box grown over touching parts and tick labels); repeated top/bottom text → header/footer; "Page 3 of 12" → `{page}`/`{pages}` tokens. Coordinates = visible page (crop box subtracted; pdfplumber already applies `/Rotate`). `suggest_table()` proposes columns from the text inside a box. |
| `backend/studio/codegen.py` | `layout.json` → `template.html` (the spec's contract). Each source page → `<section>` with its own named page (size, margins, background). Recursive XY-cut: bands by y, CSS-grid columns by x, overlaps layered in one grid cell; offsets are margins; containers are `display: flow-root`. Pictures/charts/tables/galleries absorb blocks inside them; boxes hold them. Static text keeps the original line pitch and does not wrap. Unfinished mappings give warnings, never a `TemplateError`. |
| `backend/studio/project.py` | `Store`: projects in `workspace/<uuid>/` (original, page PNGs, layout, data, build, preview); crops as transparent PNGs; `preview()`; `save_template()` → `templates/<slug>/` with `layout.json`, `sample.json`, `source/original.pdf`, `template.json` (version bumps on overwrite); `create_from_template()` reopens one. |
| `backend/studio/server.py` | FastAPI on one port: `/api/projects` (upload PDF + JSON), layout/data PUT, preview, suggest-table, save-template, templates; serves `frontend/dist`. Chrome lives on **one worker thread** (Playwright sync API can't run in the event loop). |
| `frontend/src/` | React + TS + Vite prototype. `Editor.tsx` (pages, original with overlays, rendered preview, Inspector/Data/Issues tabs, autosave, undo/redo, Ctrl+Enter preview), `PageCanvas.tsx` (SVG overlay in pt: click, draw, drag, resize), `Inspector.tsx` (kind, region role + slot, Static/Mapped image/Generated chart switch, field formats, table columns + "suggest", chart series, gallery, box/line style, page break/margins), `DataTree.tsx` (sample JSON → click to fill a path; relative paths inside lists). |
| `backend/tools/e2e_editor.py` | Browser end to end: upload → click block → Field + path → Preview → Save → CLI render has the value. Run by the tests. |

**Phase 2 lessons:**
- **CSS margin collapsing** moved boxes down by their first child's offset (a full-height sidebar grew past the page). Every band/column/layer/box is `display: flow-root`.
- Substitute fonts are wider, so static lines wrapped and pages doubled. Static text is `nowrap` with the original line pitch, and fonts fall back to **metric-compatible** system fonts (Liberation Sans → Arial, Liberation Serif → Times New Roman, Carlito → Calibri …).
- Translucent shadows and pattern fills are reported by pdfplumber as solid colours (a dark panel behind white cards). Box fills are checked against the rendered pixels; paint order decides when the same panel is drawn twice.
- Text inside a panel (a title band) stays in the body even when it repeats; only page numbers always move to the margin box. Items level with the footer (a rule, a note) join the footer.
- The bottom margin only decides where content breaks, so it is as small as the footer allows.
- A detected chart's box is grown over touching drawings and tick labels (a missed series still belongs to the picture), never over larger text, and trimmed past a title at its edge. Test: no chart picture swallows a title or body text on any test PDF.
- Picture crops are transparent PNGs, so overlapping pictures never hide each other.
- Page counts after auto-layout: inspection report 3→3, rotated 3→3, scanned 3→3, W-9 6→6, client report **16→18** (pages 1 and 9 overflow slightly; the user fixes those in the editor).

**Phase 1 lessons:**
- Large generated content (SVG, data URIs) goes into the HTML through closed tokens (`studio-slot-<nonce>-<n>-end`), swapped in one regex pass after serialization. Plain `-1`/`-10` tokens collided and pasted a 219 KB photo into a chart, which made Chrome take 65 s per print.
- `lxml` lower-cases SVG attributes (`viewBox`), so SVG never goes through the parser.
- The client PDF draws dashed lines, gridlines and markers as hundreds of tiny **filled** shapes. Chart detection handles both strokes and filled pieces.
- `pdfplumber` doesn't expose transparency, so the palette comes from rendered pixels.
- **Chart detection works at page level, not per box** (the first per-box version was fitted to the client PDF and scored 0/18 on the round trip).
  - Bars: same colour, shared baseline or left edge, regular pitch, no text inside, plus varied lengths or axis/grid evidence.
  - Lines: stroked polylines, or 2D clusters of small filled pieces (flat rows of pieces are gridlines).
  - Verified: round trip 18/18; client page 6 = 4 line, page 7 = line, bar+line, line, bar+line; our own report 9/9; **zero false charts** on the form, inspection report and invoices.
  - Each chart also gets a `style` (bar colours, bar width, line colour/width/dash, grid colour, label font/size/colour). The round trip checks the **type** only; style values are not yet compared against the source.
  - Limits: pie/area/scatter are not detected; raster charts need the vision model or the user.
- TOC targets that are never found print "–" and give a `toc-target-missing` warning. Header/footer images paint in margin boxes (tested). Chart labels use the template's font: `@font-face` aliases are resolved to the TTF's real family name.
- **Open:** images are fetched one at a time (30 hanging URLs × timeout). Add a total time budget or parallel fetching in Phase 4.
- **Open (Phase 2 prototype):** auto-layout does not detect tables or galleries (the user marks them; columns are suggested); small accents (legend swatches, thin card outlines) can be lost; no multi-select or snapping in the editor; the e2e test covers one path (field), not every inspector control.

## Why this exists (decisions already made)

- The old app stamped values onto the original PDF. Growing tables meant cutting the page into horizontal slices and moving them. That failed in two ways:
  - The system could not know what was a header and what was a footer.
  - With side-by-side content, a growing right-hand table moved or covered the left-hand one, because a slice is full width.
  
  HTML fixes both: structure is explicit, and each column is its own box.
- **No PyMuPDF.** Its AGPL license does not allow closed-source commercial use without a paid license. Use only permissive libraries (see Stack).
- **HTML only.** There is no PDF overlay engine in this project. It may be merged next to the old app later.
- **AI is an assistant, not the renderer.** A local model, on a separate PC on the LAN, proposes structure and edits. Deterministic code generates the HTML and renders the PDF, so the same template and data always produce the same output.

## Workflow (planned steps)

1. **Upload** the client PDF.
2. **Analyse**: text with boxes, fonts, colours, lines and rects, images, page images (permissive libraries only).
3. **Template generation**:
   - The AI proposes regions and components; the user confirms or corrects them.
   - Code generates the HTML/CSS.
   - A refine loop shows the original page and the rendered template side by side, with a visual difference score.
4. **Mapping**: bind each component to a JSON path from the data source.
5. **Preview**: render with sample data; report warnings (missing values, broken images).
6. **Generate**: HTML → PDF.

A template is built **once per document type** (a few types: invoices and reports) and kept in a template library with versions.

## Template model: typed components

A template is plain HTML. The AI must not write template-language code (Jinja and similar). Dynamic parts are declared with data attributes and bound on the server, which HTML-escapes every value.

| Component | Purpose | Notes |
|---|---|---|
| `field` | a text value | format: text, number, currency, date, percent |
| `image` | a mapped image URL (e.g. the client's line graph, which **they supply as an image**) | keeps the template's box; fit contain/cover; placeholder plus warning when the URL fails |
| `repeat-table` | a table with one row per item | `<thead>` repeats on every page; rows never split; zebra striping uses `:nth-child` |
| `repeat-cards` | a card gallery (photo + label), e.g. `photos.gallery[]` (12 items) | CSS grid with the original's columns; cards never split; flows onto new pages |
| `chart` | a chart **generated from mapped data** (the client's bar charts) | see Charts |
| `page-number` | "Page X of Y" | see Page numbering |
| `region` | header, footer or body, plus "starts a new page" | removes all guessing about headers and footers |
| `static` | logos and decoration | cropped from the original as images |

In the template step, every visual region has a switch: **Static / Mapped image / Generated chart**. The client's rule is "line graph = mapped image, bar chart = generated", so this is a per-template choice, not code.

## Charts

- **Design comes from the uploaded PDF.**
  - When the original chart is vector, read its bar fill colours, axis and gridline strokes, label font and size, bar width and gap, legend position and the chart box size from the PDF's drawings and text.
  - When it is a raster image, the AI (vision) or the user picks them.
  - Store this as the chart component's `style`, so a generated chart looks like the original.
- **Render as SVG on the server at generation time.** No chart JavaScript runs in the print step. The leading option is a Vega-Lite spec rendered with `vl-convert` (BSD, no browser needed). The alternative is ECharts with server-side SVG rendering.
- **Support both data shapes** found in the client data:
  - rows: `assessed_values[]` with `.year`, `.land`, `.improved`, `.total`
  - parallel arrays: `market.rent.years[]` with `market.rent.asking[]` and `market.rent.effective[]`

  The mapping UI picks categories and series; both shapes are normalized underneath.
- Variants to support: simple, grouped, stacked and horizontal bars; line. Confirm the exact list with the client.

## Page numbering (required)

- **Every page** of the output gets a number, both pages that existed in the original and pages created when content flows.
- Numbers are **never baked into the template**. "Page 3 of 12" in the original becomes a `page-number` component, and the renderer computes it after layout. That way the numbers stay right however far tables and galleries flow.
- CSS: `counter(page)` / `counter(pages)` in `@page` margin boxes. Table-of-contents page references use `target-counter()`. WeasyPrint supports all of this. Chrome's support for margin boxes needs checking in the Phase 0 spike, and its `footerTemplate` fallback offers limited styling.

## Data and images

- The reference client data is `../pdf-mapping-wizard/backend/mocks/commercial_evaluation.json` (+ `.schema.json`), a commercial real-estate evaluation report with fields, `photos.gallery[]`, `maps.*.url`, `assessed_values[]` and `market.*` series.
- Mapped image URLs are downloaded **on the server**, with a timeout, size limit, cache and an optional domain allow-list, then embedded in the HTML. The print engine never fetches URLs itself. That keeps output reliable and stops template data from making the server call internal addresses.

## Local AI model (LAN, no deployment)

- It runs on a separate Windows PC, served through an **OpenAI-compatible HTTP API**: Ollama, LM Studio, llama.cpp `llama-server` or vLLM.
- The server must listen on the LAN (e.g. `OLLAMA_HOST=0.0.0.0`), and the port must be allowed through Windows Firewall. Give the PC a fixed IP.
- App config: `MODEL_BASE_URL` (e.g. `http://192.168.1.50:11434/v1`) and `MODEL_NAME`. Keep it on the LAN only. These servers have no authentication by default.
- Use the model for **short, structured JSON**: regions, component types, chart type and series, and small edit instructions. Don't use it to write whole pages of HTML. A vision model (one that can see page images) is preferred for spotting charts and galleries. Whether one is possible depends on the PC's VRAM.
- `docs/model-pc-setup-prompt.md` is the prompt for Claude on the model PC. **Status: done.** Its full report is in **`docs/model-pc-report.md`** (benchmarks, endpoint tests, vision verdict).
  - Ollama 0.40.21, reachable from this PC: `curl.exe http://192.168.1.28:11434/api/tags` lists both models.
  - Server environment: `OLLAMA_CONTEXT_LENGTH=8192`, `NUM_PARALLEL=1`, `MAX_LOADED_MODELS=1`, `KEEP_ALIVE=30m`.
  - Ollama starts only when ADMIN signs in on that PC: after a reboot it is down until someone logs in.
- **Settings to code against:**
  ```
  MODEL_BASE_URL=http://192.168.1.28:11434/v1
  MODEL_NAME=qwen3:8b                 # 8.2B Q4_K_M, 6.7 GB loaded
  MODEL_VISION_NAME=qwen2.5vl:7b      # 8.3B Q4_K_M; optional classification only (see below)
  ```
- **Design constraints for the model client** (from the report):
  - **Thinking off.**
    - On `/v1`: `"reasoning_effort": "none"`. On `/api/chat`: `"think": false`.
    - **`/no_think` in the prompt does NOT work** on this Ollama.
    - With thinking on: 48.8 s for a tiny answer, or no answer at all.
  - **Force JSON:** `response_format: {"type":"json_object"}` on `/v1`, `"format": "json"` on `/api/chat`. Still parse and validate; on failure retry once, then fall back.
  - **Context is 8,192 tokens, prompt plus output.**
    - Keep prompts under ~6,000 tokens. Coordinate-heavy text is ~4–5 tokens per word.
    - An over-long prompt is silently cut **from the start**, so repeat the instructions at the end and chunk big pages.
  - **Speed:**
    - Prompt reading ~120–150 tok/s (a 5k-token prompt takes ~40 s to the first token).
    - Output **5–8 tok/s**.
    - Use **streaming** with progress in the UI, and cap the output.
  - **One request at a time:** queue requests in the app.
  - **Model switch:** only one model fits in RAM; switching costs ≥7 s, so group vision requests together. The PC's RAM is nearly full (15.3/15.5 GB).
  - **Let the model classify; compute numbers in code.** On the report's table test it found the columns but miscounted rows and swallowed the footer.
  - **Vision:** it gets the type right (title, table, bar chart) but its bounding boxes are wrong, and a page takes ~38–50 s.
    - Use it only for optional questions like "what chart type is this region?".
    - Never use it for coordinates. Text plus structure through `qwen3:8b` is the main path.
- `scripts/pc-info.ps1` prints that PC's hardware (OS, CPU, RAM, GPU/VRAM, disk, LAN IP, installed model servers, open ports). It only reads and prints.
- **The model PC (measured 2026-12-10):**
  - Windows 11 Pro, Ryzen 7 9700X (8 cores / 16 threads), **16 GB RAM**.
  - **No discrete GPU** (only the graphics built into the CPU), so inference runs on the **CPU only**.
  - 65 GB free on C:, LAN IP 192.168.1.28 (Wi-Fi). Ollama on port 11434.
  - Still to do by hand: a DHCP reservation for .28 in the router.
- **What that hardware means:**
  - Realistic models are 3–8B parameters at 4-bit: about 8–15 tokens/s of output. Reading a long prompt can take 30–90 s; a vision page can take minutes.
  - So AI jobs run in the **background with progress shown**, one page or region at a time, with condensed input and short JSON output.
  - The code-based template generator must work well **without** AI.
  - Upgrade paths: 32 GB RAM (12–14B models), or a 12–16 GB GPU (about 5–10× faster, vision becomes practical).
- **Setup on that PC:**
  - Install Ollama, then run `setx OLLAMA_HOST "0.0.0.0" /M` and add a firewall rule for TCP 11434 limited to `LocalSubnet`.
  - Pull e.g. `qwen3:8b` (text) and `qwen2.5vl:7b` (vision).
  - Reserve the IP in the router (DHCP reservation). Never forward the port to the internet.

## Stack (permissive licenses only)

| Need | Candidate | License |
|---|---|---|
| PDF text, boxes, lines, rects | `pdfplumber` / `pdfminer.six` | MIT |
| Page images, text | `pypdfium2` (PDFium) | Apache-2.0 / BSD |
| PDF structure (if needed) | `pikepdf` | MPL-2.0 |
| HTML → PDF | **Playwright + Chromium: chosen in Phase 0.** Named pages give running heads; a two-pass render gives TOC numbers. WeasyPrint was tested and rejected: it needs MSYS2/Pango on Windows, and flex columns break across pages. | Apache-2.0 |
| Charts | Vega-Lite + `vl-convert` | BSD-3 |
| Backend / frontend | FastAPI; React + TypeScript + Vite (as in the old app) | MIT |

- **Fonts:** don't reuse fonts embedded in the client's PDF without checking their licenses. Default to the closest open font (Inter, Noto, Roboto, Liberation). The client report uses Noto Sans and Noto Mono, which are open, so ship them with the app.
- **Template CSS rule:** use CSS grid for side-by-side columns. It fragments correctly in both engines, so templates stay portable.

## Phases

| Phase | Goal | Done when |
|---|---|---|
| 0. Spikes | Render-engine test page: 80-row table, 12-card gallery, bar chart styled like the client's, side-by-side boxes where only one grows, "Page X of Y" on all pages, forced section page breaks. Run on WeasyPrint and on Chrome. Then ask the local model to describe one client report page. | **Done 2026-12-10:** Chrome chosen; the model labels code-found regions (chart type comes from code) |
| 1. Template + renderer, no AI | component model, binder, SVG charts, image fetching, HTML → PDF; hand-build the invoice and client report templates; generic PDF analysis | **Done 2026-12-10:** both templates render correctly with sample, small, large, null and hostile data (84 tests) |
| 2. Template step (editor) | original next to the render; click a region and set its component type, binding, region role and the Static/Image/Chart switch | **Prototype done 2026-12-10:** upload → auto-layout → edit → preview → save → CLI renders the saved template (tested in a browser) |
| 3. AI assist | the model proposes structure as JSON, code generates HTML, refine loop with a visual difference score | less time per new document type |
| 4. Mapping → Preview → Generate | reuse the old app's mapping ideas on components; template library with versions | full workflow end to end |

Phase 1 comes before AI on purpose: if hand-made templates can't produce a good client report, no model will fix that.

## Phase 0 findings (2026-12-10, done)

Spike code lives in `spikes/phase0/` (venv at `.venv`, Python 3.14; `spikes/phase0/requirements.txt`):
`build_page.py` (one test HTML from the client data, plus `out/manifest.json`) → `render.py` (Chrome + WeasyPrint, timings, PNG previews) → `inspect_pdf.py` (PASS/FAIL from PDF text, not by eye) → `model_probe.py` (dry-run by default; `--run` calls the LAN model).

- **Client report** = `../jobs/143802b24c9d415c8cb86825a2c6c3cf/original.pdf` (16 pages, Letter).
  - Page 5: 4×3 photo gallery.
  - Page 6: line charts.
  - Page 7: bar charts (orange bars + dashed black line on a right axis).
  - Theme read from its drawings: accent `#C1652B`, ink `#191D21`, grid `#DCE1E6` (dashed), greys `#69727B` / `#98A1AA`.
  - Fonts: **Noto Sans + Noto Mono** (open, OFL). Downloaded to `spikes/phase0/fonts/`.
  - Footer style: `PAGE 06 / 16`.
  - Its bars are drawn as **paths, not rects**; the chart-style reader must look at curves.
- **Chrome (Playwright, Chromium 159): all layout checks PASS, 11 pages in 1.6 s.**
  - Margin boxes, and `counter(page)` / `counter(pages)` including `decimal-leading-zero`, work on every page, overflow pages included.
  - `<thead>` repeats; rows and cards never split.
  - Side-by-side, both grid and flex: the left box stays and the right table continues in the same column on the next page.
  - Needs `prefer_css_page_size=True, print_background=True`.
  - **Not supported:** `target-counter()` (TOC page numbers) and `string-set` / `string()` (running section names).
  - **Running section names work through named pages** (`#sec { page: sec }` plus `@page sec { @bottom-center { content: "…" } }`): 5/5 sections, on every page of the section.
  - **TOC numbers** need a two-pass render: render, read the heading pages from the PDF, inject the numbers, render again (~1 s per pass).
- **WeasyPrint 70: 12 pages in 2.1 s. Every check passes except the flex side-by-side.**
  - Install on Windows: `pip install weasyprint` alone fails at import (`libgobject-2.0-0`).
  - Needs MSYS2, installed by the user in an admin terminal. My silent winget install died with `0xC000013A` (UAC).
  - Then `pacman -S mingw-w64-ucrt-x86_64-pango`, and set `WEASYPRINT_DLL_DIRECTORIES=C:\msys64\ucrt64\bin` before importing. This extra native dependency counts against WeasyPrint for deployment.
  - **Supports what Chrome lacks:** `target-counter()` gives correct TOC numbers, and `string-set` puts running section names in the footer on 5/5 pages.
  - **Flex fragmentation is broken:**
    - The whole flex container was pushed to the next page, leaving the heading alone.
    - On the overflow page the right table **spread to full width at the left margin** (x=59 instead of 283), the same failure class as the old app.
    - The grid version is correct. **So templates use CSS grid, never flex, for side-by-side columns.**
- **Charts:**
  - `vl-convert` renders Vega-Lite to SVG with no browser, styled like the client: dual-axis bar+line, grouped bars, dashed grid, mono labels.
  - Both data shapes are normalized (`series_from_rows` / `series_from_arrays`). A null becomes a gap, never a zero.
- **Images:** fetched on the server (timeout 6 s, 5 MB cap), embedded as data URIs. Failed URLs become placeholders plus warnings.
- **Local model on client page 7** (`model_probe.py`, results in `spikes/phase0/out/probe_p7_*.json`):
  - **Layout mode** (the model returns the whole page with boxes), 3,242 prompt tokens:
    - Native `/api/chat` timed out at 180 s twice.
    - `/v1` answered once, in **174 s**, and stopped at the 1,011-token output cap.
    - The answer was **wrong**: two charts were called `repeat-table`, and the HBU box was called a bar+line chart. **Rejected.**
  - **Classify mode** (code finds the region boxes from filled rects; the model only labels them), 887 prompt and ~195 output tokens:
    - **30–36 s**, valid JSON on both `/api/chat` (`think:false`, `format:json`) and `/v1` (`reasoning_effort:none`, `json_object`).
    - Component type correct: 4/4 charts, and the 2 HBU boxes recognised as non-charts.
    - **Chart type 0/4 correct.** Series mostly right; one chart lost 2 of its 3 series.
  - **So: code finds boxes and detects chart type** (filled accent paths = bars, stroked polylines = lines, both = bar+line). **The model labels region roles and names.**
  - Token estimate: coordinate text is ~1.5 characters per token (I had guessed 4).

## Open questions

- Measured tokens/s on the model PC after Ollama is set up (`ollama run <model> --verbose`).
- Exact chart variants the client needs (grouped? stacked? horizontal?).
- Sections that must start on a new page, and whether a table of contents is needed.
- What should happen when two side-by-side tables **both** overflow a page: continue each independently, stack them, or cap the rows?

## Working conventions

- **Generic, never fitted to one PDF (user rule, 2026-12-10).** Users upload different PDFs, so every piece of code works dynamically:
  - analysis, theme, fonts, colours, regions, chart style, binder, charts, images and renderer.
  - The client report and the invoice are **test cases**, not targets. No client-specific constants (colours, fonts, paths, page sizes) in code: they come from the analysed PDF, the template, or its data.
  - Test on several different PDFs, including broken ones (scanned, rotated, cropped, encrypted, corrupt, not a PDF; fixtures in `../tests/fixtures/` and `../tests/real/`).

- Implement fully. **Never leave TODO(human) or "Learn by Doing" handoffs.**
- Don't modify `../pdf-mapping-wizard/`: it is the old app and a reference only.
- Commit only when asked.
