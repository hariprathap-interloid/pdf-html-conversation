import type { ReactNode } from "react";
import type { BBox, Block, ChartCfg, Column, FieldCfg, Kind, PageInfo, Role, Series } from "./types";
import { relativeTo } from "./DataTree";

// Right-hand panel: everything a block can be, without writing HTML.
// Path inputs have a "pick" button: the next click in the Data tree fills them.

export type PickFn = (apply: ((path: string) => void) | null, label?: string) => void;

const KINDS: [Kind, string][] = [
  ["text", "Static text"], ["field", "Field (mapped value)"], ["crop", "Static picture"],
  ["image", "Mapped image"], ["chart", "Generated chart"], ["table", "Table (repeat rows)"],
  ["cards", "Gallery (repeat cards)"], ["box", "Box / panel"], ["rule", "Line"],
];
const ROLES: [Role, string][] = [["body", "Body"], ["header", "Header (every page)"], ["footer", "Footer (every page)"], ["hidden", "Hidden"]];
const FORMATS = ["text", "number", "currency", "percent", "date"] as const;
const CHART_TYPES = ["bar", "grouped-bar", "stacked-bar", "hbar", "line", "bar+line"];
const SERIES_FORMATS = ["", "number", "currency", "currency-compact", "percent", "compact"];

function Row({ label, children, hint }: { label: string; children: ReactNode; hint?: string }) {
  return (
    <label className="row" title={hint}>
      <span>{label}</span>
      <div>{children}</div>
    </label>
  );
}

function Txt({ value, onChange, placeholder, testid }: { value?: string | number; onChange: (v: string) => void; placeholder?: string; testid?: string }) {
  return <input type="text" value={value ?? ""} placeholder={placeholder} data-testid={testid} onChange={(e) => onChange(e.target.value)} />;
}

function Num({ value, onChange, step = 1 }: { value?: number | string; onChange: (v: number | undefined) => void; step?: number }) {
  return (
    <input type="number" step={step} value={value ?? ""}
      onChange={(e) => onChange(e.target.value === "" ? undefined : Number(e.target.value))} />
  );
}

function Color({ value, onChange }: { value?: string | null; onChange: (v: string | undefined) => void }) {
  return (
    <span className="color">
      <input type="color" value={value && /^#[0-9a-f]{6}$/i.test(value) ? value : "#ffffff"} onChange={(e) => onChange(e.target.value.toUpperCase())} />
      <input type="text" value={value ?? ""} placeholder="none" onChange={(e) => onChange(e.target.value || undefined)} />
    </span>
  );
}

function Sel<T extends string>({ value, options, onChange, testid }: { value?: T; options: readonly (readonly [T, string])[] | readonly T[]; onChange: (v: T) => void; testid?: string }) {
  const opts = (options as readonly unknown[]).map((o) => (Array.isArray(o) ? o : [o, o || "—"])) as [T, string][];
  return (
    <select value={value ?? ""} data-testid={testid} onChange={(e) => onChange(e.target.value as T)}>
      {opts.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
    </select>
  );
}

export function PathInput({ value, onChange, pick, base, label, testid }: {
  value?: string; onChange: (v: string) => void; pick: PickFn; base?: string; label: string; testid?: string;
}) {
  return (
    <span className="path">
      <input type="text" value={value ?? ""} placeholder="data path, e.g. client.name" data-testid={testid}
        onChange={(e) => onChange(e.target.value)} />
      <button type="button" className="pick" title="pick from the Data tree"
        onClick={() => pick((p) => onChange(relativeTo(base, p)), label)}>pick</button>
    </span>
  );
}

function FieldEditor({ f, set, pick, base, testid }: { f: FieldCfg; set: (f: FieldCfg) => void; pick: PickFn; base?: string; testid?: string }) {
  const u = (patch: Partial<FieldCfg>) => set({ ...f, ...patch });
  return (
    <>
      <Row label="Data path"><PathInput value={f.path} onChange={(path) => u({ path })} pick={pick} base={base} label="field" testid={testid} /></Row>
      <Row label="Format"><Sel value={f.format ?? "text"} options={FORMATS} onChange={(format) => u({ format })} testid="field-format" /></Row>
      {f.format && f.format !== "text" && f.format !== "date" && (
        <Row label="Decimals"><Num value={f.decimals} onChange={(decimals) => u({ decimals })} /></Row>
      )}
      {f.format === "currency" && (
        <>
          <Row label="Currency" hint="ISO code or symbol"><Txt value={f.currency} onChange={(currency) => u({ currency })} placeholder="USD" /></Row>
          <Row label="Currency from data"><PathInput value={f.currency_field} onChange={(currency_field) => u({ currency_field })} pick={pick} label="currency" /></Row>
        </>
      )}
      {f.format === "percent" && (
        <Row label="Value is"><Sel value={f.percent_scale ?? "fraction"} options={[["fraction", "a fraction (0.15)"], ["whole", "a whole number (15)"]] as const} onChange={(percent_scale) => u({ percent_scale })} /></Row>
      )}
      {f.format === "date" && <Row label="Date pattern" hint="strftime"><Txt value={f.date_format} onChange={(date_format) => u({ date_format })} placeholder="%Y-%m-%d" /></Row>}
      {(f.format === "number" || f.format === "currency") && (
        <Row label="Compact (1.2M)"><input type="checkbox" checked={!!f.compact} onChange={(e) => u({ compact: e.target.checked })} /></Row>
      )}
      <Row label="Prefix / suffix">
        <span className="pair"><Txt value={f.prefix} onChange={(prefix) => u({ prefix })} placeholder="before" /><Txt value={f.suffix} onChange={(suffix) => u({ suffix })} placeholder="after" /></span>
      </Row>
      <Row label="If empty"><Txt value={f.empty} onChange={(empty) => u({ empty })} placeholder="(nothing)" /></Row>
      <Row label="Optional" hint="a missing value is info, not a warning"><input type="checkbox" checked={!!f.optional} onChange={(e) => u({ optional: e.target.checked })} /></Row>
    </>
  );
}

function TextStyleEditor({ b, set }: { b: Block; set: (b: Block) => void }) {
  const s = b.style ?? {};
  const u = (patch: object) => set({ ...b, style: { ...s, ...patch } });
  return (
    <details className="group">
      <summary>Text style</summary>
      <Row label="Font"><Txt value={s.font} onChange={(font) => u({ font })} placeholder="inherits" /></Row>
      <Row label="Size (pt)"><Num value={s.size} step={0.5} onChange={(size) => u({ size })} /></Row>
      <Row label="Bold / italic">
        <span className="pair">
          <input type="checkbox" checked={(s.weight ?? 400) >= 600} onChange={(e) => u({ weight: e.target.checked ? 700 : 400 })} />
          <input type="checkbox" checked={!!s.italic} onChange={(e) => u({ italic: e.target.checked })} />
        </span>
      </Row>
      <Row label="Colour"><Color value={s.color} onChange={(color) => u({ color })} /></Row>
      <Row label="Align"><Sel value={s.align ?? "left"} options={["left", "center", "right", "justify"] as const} onChange={(align) => u({ align })} /></Row>
    </details>
  );
}

function SeriesEditor({ cfg, set, pick }: { cfg: ChartCfg; set: (c: ChartCfg) => void; pick: PickFn }) {
  const rows = !!cfg.data?.rows;
  const series = cfg.series ?? [];
  const us = (i: number, patch: Partial<Series>) => set({ ...cfg, series: series.map((s, j) => (j === i ? { ...s, ...patch } : s)) });
  return (
    <>
      <Row label="Data shape">
        <Sel value={rows ? "rows" : "arrays"} options={[["arrays", "parallel arrays"], ["rows", "list of rows"]] as const}
          onChange={(v) => set({ ...cfg, data: v === "rows" ? { rows: "", category: "" } : { category: "" }, series: series.map((s) => ({ ...s, path: undefined, field: undefined })) })} />
      </Row>
      {rows ? (
        <>
          <Row label="Rows (list)"><PathInput value={cfg.data?.rows} onChange={(r) => set({ ...cfg, data: { ...cfg.data, rows: r } })} pick={pick} label="chart rows" /></Row>
          <Row label="Category key"><PathInput value={cfg.data?.category} base={cfg.data?.rows} onChange={(c) => set({ ...cfg, data: { ...cfg.data, category: c } })} pick={pick} label="category key" /></Row>
        </>
      ) : (
        <Row label="Categories"><PathInput value={cfg.data?.category} onChange={(c) => set({ ...cfg, data: { ...cfg.data, category: c } })} pick={pick} label="categories" testid="chart-category" /></Row>
      )}
      <Row label="Sort"><Sel value={cfg.data?.sort ?? ""} options={[["", "as in data"], ["asc", "ascending"], ["desc", "descending"]] as const} onChange={(v) => set({ ...cfg, data: { ...cfg.data, sort: (v || undefined) as "asc" | "desc" | undefined } })} /></Row>
      {series.map((s, i) => (
        <fieldset key={i} className="sub">
          <legend>Series {i + 1} <button type="button" className="link danger" onClick={() => set({ ...cfg, series: series.filter((_, j) => j !== i) })}>remove</button></legend>
          <Row label="Name"><Txt value={s.name} onChange={(name) => us(i, { name })} /></Row>
          <Row label={rows ? "Value key" : "Values"}>
            <PathInput value={rows ? s.field : s.path} base={rows ? cfg.data?.rows : undefined}
              onChange={(v) => us(i, rows ? { field: v } : { path: v })} pick={pick} label={`series ${i + 1}`} testid={`series-${i}`} />
          </Row>
          {cfg.type === "bar+line" && <Row label="Mark"><Sel value={s.mark ?? "bar"} options={["bar", "line"] as const} onChange={(mark) => us(i, { mark })} /></Row>}
          <Row label="Axis"><Sel value={s.axis ?? "left"} options={["left", "right"] as const} onChange={(axis) => us(i, { axis })} /></Row>
          <Row label="Format"><Sel value={s.format ?? ""} options={SERIES_FORMATS} onChange={(format) => us(i, { format: format || undefined })} /></Row>
          <Row label="Dashed"><input type="checkbox" checked={!!s.dash} onChange={(e) => us(i, { dash: e.target.checked })} /></Row>
        </fieldset>
      ))}
      <button type="button" onClick={() => set({ ...cfg, series: [...series, { name: `Series ${series.length + 1}` }] })}>+ series</button>
    </>
  );
}

function ColumnsEditor({ b, set, pick, suggest }: { b: Block; set: (b: Block) => void; pick: PickFn; suggest: () => void }) {
  const t = b.table ?? {};
  const cols = t.columns ?? [];
  const ut = (patch: object) => set({ ...b, table: { ...t, ...patch } });
  const uc = (i: number, c: Column) => ut({ columns: cols.map((x, j) => (j === i ? c : x)) });
  const s = b.style ?? {};
  const us = (patch: object) => set({ ...b, style: { ...s, ...patch } });
  return (
    <>
      <Row label="Rows (list)"><PathInput value={t.path} onChange={(path) => ut({ path })} pick={pick} label="table rows" testid="table-path" /></Row>
      <Row label="If no rows"><Txt value={t.empty} onChange={(empty) => ut({ empty })} placeholder="(nothing)" /></Row>
      <div className="btns">
        <button type="button" onClick={suggest} data-testid="suggest-columns">Suggest columns from the original</button>
        <button type="button" onClick={() => ut({ columns: [...cols, { label: `Column ${cols.length + 1}`, width: 60 }] })}>+ column</button>
      </div>
      {cols.map((c, i) => (
        <fieldset key={i} className="sub">
          <legend>
            {c.label || `Column ${i + 1}`}{" "}
            <button type="button" className="link" disabled={i === 0} onClick={() => { const n = [...cols]; [n[i - 1], n[i]] = [n[i], n[i - 1]]; ut({ columns: n }); }}>↑</button>
            <button type="button" className="link danger" onClick={() => ut({ columns: cols.filter((_, j) => j !== i) })}>remove</button>
          </legend>
          <Row label="Header"><Txt value={c.label} onChange={(label) => uc(i, { ...c, label })} /></Row>
          <Row label="Width (pt)"><Num value={c.width} onChange={(width) => uc(i, { ...c, width })} /></Row>
          <Row label="Align"><Sel value={c.align ?? "left"} options={["left", "center", "right"] as const} onChange={(align) => uc(i, { ...c, align })} /></Row>
          <FieldEditor f={c} set={(f) => uc(i, { ...c, ...f })} pick={pick} base={t.path} testid={`col-${i}`} />
        </fieldset>
      ))}
      <details className="group">
        <summary>Table style</summary>
        <Row label="Header fill"><Color value={s.header_bg} onChange={(header_bg) => us({ header_bg })} /></Row>
        <Row label="Header text"><Color value={s.header_color} onChange={(header_color) => us({ header_color })} /></Row>
        <Row label="Zebra rows"><Color value={s.zebra} onChange={(zebra) => us({ zebra })} /></Row>
        <Row label="Row lines"><Color value={s.rule_color} onChange={(rule_color) => us({ rule_color })} /></Row>
      </details>
    </>
  );
}

function seedChart(b: Block): ChartCfg {
  if (b.chart?.series?.length) return b.chart;
  const det = b.detected;
  const st = (det?.style ?? {}) as Record<string, unknown>;
  const style: Record<string, unknown> = {};
  const colors = [...((st.bar_colors as (string | null)[]) ?? []), ...((st.line_styles as { color?: string | null }[]) ?? []).map((l) => l.color)]
    .filter((c): c is string => typeof c === "string" && /^#[0-9a-f]{6}$/i.test(c));
  if (colors.length) style.colors = colors;
  if (st.grid_color) style.gridColor = st.grid_color;
  if (st.label_font) style.labelFont = st.label_font;
  if (st.label_size) style.labelSize = st.label_size;
  if (st.label_color) style.labelColor = st.label_color;
  const type = det?.chart ?? "bar";
  const series: Series[] = type === "bar+line"
    ? [{ name: "Bars", mark: "bar", axis: "left" }, { name: "Line", mark: "line", axis: "right", dash: true }]
    : [{ name: "Series 1" }];
  return { type, data: { category: "" }, series, style };
}

export default function Inspector({ block, page, set, remove, duplicate, pick, suggestTable, setPage }: {
  block: Block | null; page: PageInfo | undefined; set: (b: Block) => void; remove: () => void; duplicate: () => void;
  pick: PickFn; suggestTable: () => void; setPage: (p: PageInfo) => void;
}) {
  if (!block) {
    if (!page) return null;
    const m = page.margin ?? [36, 36, 36, 36];
    return (
      <div className="inspector">
        <h3>Page {page.number}</h3>
        <p className="muted">Click a block on the page to edit it, or choose <b>Draw</b> to add one.</p>
        <Row label="Starts a new page"><input type="checkbox" checked={page.break_before !== false && page.number > 1} disabled={page.number === 1}
          onChange={(e) => setPage({ ...page, break_before: e.target.checked })} /></Row>
        <Row label="Margins (pt)" hint="top right bottom left">
          <span className="quad">{m.map((v, i) => (
            <Num key={i} value={v} onChange={(x) => { const n = [...m] as [number, number, number, number]; n[i] = x ?? 0; setPage({ ...page, margin: n }); }} />
          ))}</span>
        </Row>
        <Row label="Background"><Color value={page.background} onChange={(background) => setPage({ ...page, background })} /></Row>
      </div>
    );
  }
  const b = block;
  const u = (patch: Partial<Block>) => set({ ...b, ...patch });
  const picture = b.kind === "crop" || b.kind === "image" || b.kind === "chart";
  const changeKind = (kind: Kind) => {
    const next: Block = { ...b, kind };
    if (kind === "chart") next.chart = seedChart(b);
    if (kind === "field" && !b.field) next.field = { placeholder: b.text };
    if (kind === "table" && !b.table) next.table = { columns: [] };
    if (kind === "cards" && !b.cards) next.cards = { columns: 3, image_height: 120, fit: "cover" };
    if (kind === "text" && b.text === undefined) next.text = b.field?.placeholder ?? "";
    set(next);
  };
  return (
    <div className="inspector" data-testid="inspector">
      <h3>
        {b.id} <span className="muted">· page {b.page}</span>
        <span className="actions">
          <button type="button" className="link" onClick={duplicate}>duplicate</button>
          <button type="button" className="link danger" onClick={remove} data-testid="delete-block">delete</button>
        </span>
      </h3>
      {b.note && <p className="note">{b.note}{b.detected ? ` · ${b.detected.bars ?? 0} bars, ${b.detected.lines ?? 0} lines` : ""}</p>}
      {picture && (
        <div className="switch" role="radiogroup" data-testid="picture-switch">
          {([["crop", "Static"], ["image", "Mapped image"], ["chart", "Generated chart"]] as [Kind, string][]).map(([k, l]) => (
            <button key={k} type="button" className={b.kind === k ? "on" : ""} onClick={() => changeKind(k)}>{l}</button>
          ))}
        </div>
      )}
      <Row label="Component"><Sel<Kind> value={b.kind} options={KINDS} onChange={changeKind} testid="kind" /></Row>
      <Row label="Region"><Sel<Role> value={b.role} options={ROLES} onChange={(role) => u({ role, slot: role === "header" || role === "footer" ? b.slot ?? "center" : b.slot })} testid="role" /></Row>
      {(b.role === "header" || b.role === "footer") && (
        <Row label="Position"><Sel value={b.slot ?? "center"} options={["left", "center", "right"] as const} onChange={(slot) => u({ slot })} /></Row>
      )}

      {b.kind === "text" && (
        <>
          <Row label="Text" hint="{page} and {pages} print the page number (header/footer only); {page:2} pads to 01">
            <textarea rows={3} value={b.text ?? ""} onChange={(e) => u({ text: e.target.value })} data-testid="text" />
          </Row>
          <TextStyleEditor b={b} set={set} />
        </>
      )}
      {b.kind === "field" && (
        <>
          <FieldEditor f={b.field ?? {}} set={(field) => u({ field })} pick={pick} testid="field-path" />
          <TextStyleEditor b={b} set={set} />
        </>
      )}
      {b.kind === "image" && (
        <>
          <Row label="Image URL path"><PathInput value={b.image?.path} onChange={(path) => u({ image: { ...b.image, path } })} pick={pick} label="image" testid="image-path" /></Row>
          <Row label="Fit"><Sel value={b.image?.fit ?? "contain"} options={["contain", "cover"] as const} onChange={(fit) => u({ image: { ...b.image, fit } })} /></Row>
        </>
      )}
      {b.kind === "chart" && (
        <>
          <Row label="Chart type"><Sel value={b.chart?.type ?? "bar"} options={CHART_TYPES} onChange={(type) => u({ chart: { ...(b.chart ?? {}), type } })} testid="chart-type" /></Row>
          <SeriesEditor cfg={b.chart ?? seedChart(b)} set={(chart) => u({ chart })} pick={pick} />
          {b.chart?.style && Object.keys(b.chart.style).length > 0 && (
            <p className="muted small">Style taken from the original: {JSON.stringify(b.chart.style).slice(0, 160)}</p>
          )}
        </>
      )}
      {b.kind === "table" && <ColumnsEditor b={b} set={set} pick={pick} suggest={suggestTable} />}
      {b.kind === "cards" && (
        <>
          <Row label="Items (list)"><PathInput value={b.cards?.path} onChange={(path) => u({ cards: { ...b.cards, path } })} pick={pick} label="gallery" testid="cards-path" /></Row>
          <Row label="Image URL"><PathInput value={b.cards?.image_path} base={b.cards?.path} onChange={(image_path) => u({ cards: { ...b.cards, image_path } })} pick={pick} label="card image" /></Row>
          <Row label="Label"><PathInput value={b.cards?.label_path} base={b.cards?.path} onChange={(label_path) => u({ cards: { ...b.cards, label_path } })} pick={pick} label="card label" /></Row>
          <Row label="Columns"><Num value={b.cards?.columns} onChange={(columns) => u({ cards: { ...b.cards, columns } })} /></Row>
          <Row label="Image height (pt)"><Num value={b.cards?.image_height} onChange={(image_height) => u({ cards: { ...b.cards, image_height } })} /></Row>
          <Row label="Fit"><Sel value={b.cards?.fit ?? "cover"} options={["cover", "contain"] as const} onChange={(fit) => u({ cards: { ...b.cards, fit } })} /></Row>
          <Row label="If no items"><Txt value={b.cards?.empty} onChange={(empty) => u({ cards: { ...b.cards, empty } })} /></Row>
          <TextStyleEditor b={b} set={set} />
        </>
      )}
      {b.kind === "box" && (
        <>
          <Row label="Fill"><Color value={b.style?.bg} onChange={(bg) => u({ style: { ...b.style, bg } })} /></Row>
          <Row label="Border"><Color value={b.style?.border_color} onChange={(border_color) => u({ style: { ...b.style, border_color } })} /></Row>
          <Row label="Border width"><Num value={b.style?.border_width} step={0.25} onChange={(border_width) => u({ style: { ...b.style, border_width } })} /></Row>
          <Row label="Corner radius"><Num value={b.style?.radius} onChange={(radius) => u({ style: { ...b.style, radius } })} /></Row>
        </>
      )}
      {b.kind === "rule" && (
        <>
          <Row label="Colour"><Color value={b.style?.color} onChange={(color) => u({ style: { ...b.style, color } })} /></Row>
          <Row label="Thickness"><Num value={b.style?.thickness} step={0.25} onChange={(thickness) => u({ style: { ...b.style, thickness } })} /></Row>
        </>
      )}
      <details className="group">
        <summary>Position (pt)</summary>
        <span className="quad">{b.bbox.map((v, i) => (
          <Num key={i} value={v} step={0.5} onChange={(x) => { const n = [...b.bbox] as BBox; n[i] = x ?? 0; u({ bbox: n }); }} />
        ))}</span>
        <Row label="Link id" hint="for a table of contents: #id"><Txt value={b.anchor} onChange={(anchor) => u({ anchor: anchor || undefined })} /></Row>
      </details>
    </div>
  );
}
