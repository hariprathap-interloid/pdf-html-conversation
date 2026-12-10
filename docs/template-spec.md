# Template specification (v1)

A template is **plain HTML + CSS** with `data-*` attributes that mark the dynamic parts. There is no template language: no Jinja, no `{{ }}`, and no script. The binder reads the attributes, fills in the data, escapes every value, and produces static HTML for Chrome to print.

The same code handles every template. Nothing in the binder or renderer knows about a particular client, PDF, colour or font. Those live in the template.

## 1. Template folder

```
templates/<template-id>/
  template.html      the page (required)
  template.json      metadata: {"name", "version", "description"} (optional)
  sample.json        sample data for preview and tests (optional)
  assets/            fonts, logos and static images, referenced as "assets/…"
```

- **Assets** are the only local files the page may load: fonts through `@font-face url("assets/…")` and static images through `<img src="assets/…">`.
- The renderer blocks every other request (network, `file:`, other folders).
- Mapped images (`data-image`) are fetched by the server and embedded. Chrome never fetches them.

## 2. Data paths

A path selects a value in the JSON data.

| Syntax | Meaning | Example |
|---|---|---|
| `a.b.c` | object keys | `client.name` |
| `a[0]` | array index (negative counts from the end) | `photos.gallery[0].url` |
| `a["key with.dots"]` | quoted key | `totals["sub.total"]` |
| *(inside a repeat)* `x.y` | relative to the current item | `qty` |
| `$.a.b` | from the root, also inside a repeat | `$.currency` |
| `@index` / `@number` | 0-based / 1-based position in the current repeat | `@number` |
| `.` | the current item itself (e.g. an array of strings) | `.` |

If a path doesn't resolve (a missing key, an index out of range, or indexing into a non-object), it is **missing**. That is not the same as a value that is `null`.

## 3. Components

### `data-field`: a text value

```html
<span data-field="invoice.total" data-format="currency" data-currency="EUR" data-decimals="2"></span>
```

The element's content is replaced by the formatted value, as text, escaped.

| Attribute | Values | Default |
|---|---|---|
| `data-format` | `text`, `number`, `currency`, `percent`, `date` | `text` |
| `data-decimals` | integer | number: as given; currency: 2; percent: 1 |
| `data-currency` | ISO code or symbol (`USD`, `EUR`, `INR`, `$`) | `USD` |
| `data-currency-field` | a path to the currency code in the data (e.g. `$.invoice.currency`); overrides `data-currency` when present | — |
| `data-percent-scale` | `fraction` (0.153 → 15.3%) or `whole` (15.3 → 15.3%) | `fraction` |
| `data-date-format` | strftime pattern | `%Y-%m-%d` |
| `data-compact` | `true`: 1.2M / 340k | `false` |
| `data-empty` | text to show for missing or null | empty |
| `data-optional` | (no value) a missing path is reported as `info`, not `warning` | — |

Formatting is locale-neutral: `,` groups thousands and `.` marks decimals. If a value can't be formatted the way the format asks (e.g. `"abc"` as a currency), it is shown as plain text and a warning is added.

### `data-image`: a mapped image

```html
<img data-image="photos.gallery[0].url" data-fit="cover" alt="">
```

- The URL is fetched on the server with checks:
  - timeout and size cap
  - private, loopback and link-local addresses blocked on every redirect
  - optional domain allow-list
  - the bytes must decode as an image
- The image is downscaled to the size the page needs and embedded as a data URI.
- `data-fit`: `contain` (default) or `cover`.
- If the image fails, the `<img>` keeps its box and gets the `data-image-failed` attribute, so the template's CSS can style the placeholder. The base stylesheet gives it a neutral hatched fill. A warning is added.
- The value may also be a `data:` URI. That is used directly after the same checks.

### `data-repeat`: one copy per array item (tables, card galleries, lists)

```html
<table>
  <thead><tr><th>Item</th><th>Qty</th></tr></thead>
  <tbody data-repeat="items">
    <tr><td data-field="description"></td><td data-field="qty" data-format="number"></td></tr>
  </tbody>
</table>

<div class="gallery" data-repeat="photos.gallery">
  <figure class="card"><img data-image="url" data-fit="cover"><figcaption data-field="label"></figcaption></figure>
</div>
```

- **All child elements** of the repeat element make up the item template. They are copied once per item, in order.
- With **`data-repeat-self`** the element **itself** is copied once per item, as siblings. Use it for table cells, e.g. one `<th>` per year: `<th data-repeat="years" data-repeat-self><span data-field="."></span></th>`.
- Inside, paths are relative to the item. Repeats can be nested.
- **Layout guarantees**, added by the base stylesheet:
  - each copied item has `break-inside: avoid`, so rows and cards are never split
  - `<thead>` repeats on every page
- An **empty array** renders nothing. If the element has `data-empty="…"`, a single item with that text is shown instead. A warning is added only when the path is **missing**.
- A value that is not an array (an object or a scalar) is treated as a one-item list, and a warning is added.

### `data-chart`: a chart generated from data

```html
<div data-chart='{
  "type": "bar+line",
  "data": {"category": "market.transactions.years"},
  "series": [
    {"path": "market.transactions.volume", "name": "Volume", "mark": "bar", "axis": "left", "format": "currency-compact"},
    {"path": "market.transactions.median_price", "name": "Median", "mark": "line", "axis": "right", "dash": true}
  ],
  "width": 520, "height": 160
}'></div>
```

**Types:** `bar`, `grouped-bar`, `stacked-bar`, `hbar`, `line`, `bar+line`. Each series can set its own `mark` (`bar`/`line`) and `axis` (`left`/`right`).

**Data shapes.** Both are normalized to the same internal form.

| Shape | `data` | `series[].…` |
|---|---|---|
| parallel arrays | `{"category": "<path to array>"}` | `"path": "<path to array>"` |
| rows | `{"rows": "<path to array of objects>", "category": "<key in each row>"}` | `"field": "<key in each row>"` |

**Rules:**
- `data.sort`: `asc` or `desc` sorts the categories (numerically when every category is a number). If it's absent, the data's order is kept.
- A line series can set `"gaps": "connect"` to draw across nulls. The default, `"break"`, leaves the line broken.
- A `null` or missing value is a **gap** (no bar, a break in the line), never zero.
- A category where every value is `null` keeps its empty slot.
- Value formats are `number`, `currency`, `currency-compact`, `percent` and `compact`. They take `decimals` and `currency` like `data-field` does.

**Style** comes from the optional `"style"` object. Any key that isn't set falls back to the template's CSS custom properties, then to neutral defaults.

| `style` key | CSS custom property fallback |
|---|---|
| `colors` (list) | `--chart-1` … `--chart-8` |
| `font`, `labelFont` | `--chart-font`, `--chart-label-font` |
| `labelSize`, `labelColor` | `--chart-label-size`, `--chart-label-color` |
| `gridColor`, `gridDash` | `--chart-grid-color`, `--chart-grid-dash` |
| `barGap` (0–1) | `--chart-bar-gap` |
| `lineWidth`, `pointShape` | `--chart-line-width` |

The chart is rendered to **SVG on the server** and replaces the element's content. The element keeps its own box, so no chart JavaScript runs at print time. If the data is missing, the element stays empty with its size kept, and a warning is added.

### `data-region`: page header and footer (margin boxes)

```html
<header data-region="header">
  <span data-slot="left"><img src="assets/logo.png"></span>
  <span data-slot="right" data-field="client.name"></span>
</header>
<footer data-region="footer">
  <span data-slot="center" data-field="job.number"></span>
  <span data-slot="right">Page <span data-page-number="page"></span> of <span data-page-number="pages"></span></span>
</footer>
```

These elements **aren't printed in the page body**. The binder turns them into `@page` margin-box CSS, so they appear on **every** page, including pages created by overflow.

- **Slots:** `left`, `center`, `right`. They map to `@top-left`, `@top-center`, `@top-right`, or to the `@bottom-…` boxes for a footer.
- **What a slot can hold:** text, `data-field`, `data-page-number="page|pages"` (with optional `data-pad="2"` for 01/02…), **or** one `<img>` (static or `data-image`).
- **Styling:** each slot's `style="…"` (font, colour, size) is copied into its margin box. Use the `font-*`, `color` and `letter-spacing` properties there.
- **Section-specific regions:** add `data-page="<name>"` to apply a region only to pages of that name. Body content picks a page name with `data-page` (see `data-section`).
- **Escaping:** bound values are CSS-escaped (quotes, backslashes, newlines) before they go into `content: "…"`.

### `data-section`: page flow

```html
<section data-section data-break="before" data-page="market">…</section>
```

| Attribute | Effect |
|---|---|
| `data-break` | `before` (start on a new page), `after`, or `avoid` (keep together if possible) |
| `data-page` | named page: picks the regions with the same `data-page`, e.g. a section name in the footer |

### `data-toc-target`: a page number for the table of contents

```html
<a href="#market">Market Analysis</a> <span data-toc-target="#market"></span>
```

This is filled with the page the target starts on. The renderer makes two passes: render, read where the targets landed, fill in the numbers, render again.

### Static content

Any HTML without `data-*` is printed as written. Logos and decoration cut from the original PDF are `<img src="assets/…">`.

## 4. Warnings

Binding never fails because of the data. It returns `(html, warnings)`, and each warning has:

```json
{"level": "warning|info", "code": "missing-path|null-value|format-failed|image-failed|not-an-array|chart-no-data|…",
 "path": "photos.gallery[3].url", "component": "image", "message": "…"}
```

| Situation | Level | Result |
|---|---|---|
| missing path | warning | `data-empty` text, or empty |
| `null` value | info | `data-empty` text, or empty |
| image fetch or decode failure | warning | box kept, hatched placeholder |
| value can't be formatted | warning | raw text |
| non-array where a repeat expects an array | warning | treated as one item |

A **template** error, such as invalid chart JSON or an unknown format, is raised as an error. It's the template author's bug, not a data problem.

## 5. Security

- Every bound value is inserted as text or as an attribute value through the HTML serializer, so it is escaped. Values never become markup.
- Values inside margin-box `content:` strings are CSS-escaped.
- `data-image` URLs must be `http(s)` or `data:image/*`. The fetch rules are listed under `data-image` above.
- At print time Chrome may load only `data:` URIs and the template's own `assets/` folder. Every other request is aborted.
- Templates may not contain `<script>`, `on*` attributes or `javascript:` URLs. The binder strips them and adds a warning.
