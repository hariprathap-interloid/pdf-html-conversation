import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "./api";
import DataTree from "./DataTree";
import Inspector, { type PickFn } from "./Inspector";
import PageCanvas, { KIND_COLOR } from "./PageCanvas";
import type { BBox, Block, Layout, PageInfo, PreviewResult, Project } from "./types";

const ALL_KINDS = ["text", "field", "image", "crop", "chart", "table", "cards", "box", "rule"];

export default function Editor({ id }: { id: string }) {
  const [project, setProject] = useState<Project | null>(null);
  const [layout, setLayout] = useState<Layout | null>(null);
  const [data, setData] = useState<unknown>(null);
  const [pageNo, setPageNo] = useState(1);
  const [selected, setSelected] = useState<string | null>(null);
  const [tool, setTool] = useState<"select" | "draw">("select");
  const [showKinds, setShowKinds] = useState(new Set(ALL_KINDS));
  const [side, setSide] = useState<"inspect" | "data" | "issues">("inspect");
  const [preview, setPreview] = useState<PreviewResult | null>(null);
  const [previewPage, setPreviewPage] = useState(1);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(true);
  const [pickLabel, setPickLabel] = useState<string | null>(null);
  const pickRef = useRef<((p: string) => void) | null>(null);
  const history = useRef<Layout[]>([]);
  const future = useRef<Layout[]>([]);
  const dragStart = useRef<Layout | null>(null);
  const [dataText, setDataText] = useState("");

  useEffect(() => {
    api.get(id).then((p) => {
      setProject(p);
      setLayout(p.layout);
      setData(p.data);
      setDataText(p.data == null ? "" : JSON.stringify(p.data, null, 2));
    }).catch((e) => setError(String(e.message || e)));
  }, [id]);

  // autosave (debounced)
  useEffect(() => {
    if (!layout || saved) return;
    const t = setTimeout(() => {
      api.saveLayout(id, layout).then(() => setSaved(true)).catch((e) => setError(`not saved: ${e.message}`));
    }, 700);
    return () => clearTimeout(t);
  }, [layout, saved, id]);

  const commit = useCallback((next: Layout, record = true) => {
    setLayout((prev) => {
      if (record && prev) {
        history.current.push(prev);
        if (history.current.length > 100) history.current.shift();
        future.current = [];
      }
      return next;
    });
    setSaved(false);
  }, []);

  const undo = useCallback(() => {
    const prev = history.current.pop();
    if (prev && layout) { future.current.push(layout); setLayout(prev); setSaved(false); }
  }, [layout]);
  const redo = useCallback(() => {
    const nxt = future.current.pop();
    if (nxt && layout) { history.current.push(layout); setLayout(nxt); setSaved(false); }
  }, [layout]);

  const page: PageInfo | undefined = layout?.pages.find((p) => p.number === pageNo);
  const pageBlocks = useMemo(() => layout?.blocks.filter((b) => b.page === pageNo) ?? [], [layout, pageNo]);
  const block = layout?.blocks.find((b) => b.id === selected) ?? null;

  const setBlock = (b: Block, record = true) => {
    if (!layout) return;
    commit({ ...layout, blocks: layout.blocks.map((x) => (x.id === b.id ? b : x)) }, record);
  };
  const newId = () => {
    let n = layout!.blocks.length + 1;
    const ids = new Set(layout!.blocks.map((b) => b.id));
    while (ids.has(`b${n}`)) n++;
    return `b${n}`;
  };
  const removeBlock = () => {
    if (!layout || !selected) return;
    commit({ ...layout, blocks: layout.blocks.filter((b) => b.id !== selected) });
    setSelected(null);
  };
  const duplicate = () => {
    if (!layout || !block) return;
    const nb: Block = { ...structuredClone(block), id: newId(), bbox: block.bbox.map((v, i) => v + (i % 2 ? 12 : 12)) as BBox };
    commit({ ...layout, blocks: [...layout.blocks, nb] });
    setSelected(nb.id);
  };
  const draw = (bbox: BBox) => {
    if (!layout) return;
    const nb: Block = { id: newId(), page: pageNo, kind: "field", role: "body", bbox, field: {} };
    commit({ ...layout, blocks: [...layout.blocks, nb] });
    setSelected(nb.id);
    setTool("select");
    setSide("inspect");
  };
  const setPage = (p: PageInfo) => layout && commit({ ...layout, pages: layout.pages.map((x) => (x.number === p.number ? p : x)) });

  const pick: PickFn = (apply, label) => {
    pickRef.current = apply;
    setPickLabel(apply ? label ?? "path" : null);
    if (apply) setSide("data");
  };
  const onPick = (path: string) => {
    if (pickRef.current) {
      pickRef.current(path);
      pickRef.current = null;
      setPickLabel(null);
      setSide("inspect");
    } else {
      navigator.clipboard?.writeText(path).catch(() => undefined);
    }
  };

  const runPreview = async () => {
    if (!layout) return;
    setBusy("Rendering preview…");
    setError("");
    try {
      const r = await api.preview(id, layout);
      setSaved(true);
      setPreview(r);
      setPreviewPage((n) => Math.min(Math.max(1, n), r.shown || 1));
    } catch (e) {
      setError(String((e as Error).message || e));
    } finally {
      setBusy("");
    }
  };

  const saveTemplate = async () => {
    const name = prompt("Template name (letters, digits, dashes):", project?.meta.name ?? "my-template");
    if (!name) return;
    setBusy("Saving template…");
    try {
      if (layout) await api.saveLayout(id, layout);
      let r;
      try {
        r = await api.saveTemplate(id, name);
      } catch (e) {
        if (!String((e as Error).message).includes("already exists") || !confirm(`${(e as Error).message}. Replace it with a new version?`)) throw e;
        r = await api.saveTemplate(id, name, true);
      }
      alert(`Saved: templates/${r.slug} (version ${r.version})\n\nRender it any time:\npython -m studio render templates\\${r.slug} -o out.pdf`);
    } catch (e) {
      setError(String((e as Error).message || e));
    } finally {
      setBusy("");
    }
  };

  const relayout = async () => {
    if (!confirm("Read the PDF again and replace all blocks? (Undo can bring them back.)")) return;
    setBusy("Reading the PDF…");
    try {
      const l = await api.relayout(id);
      commit(l);
      setSelected(null);
    } catch (e) {
      setError(String((e as Error).message || e));
    } finally {
      setBusy("");
    }
  };

  const suggestTable = async () => {
    if (!block || !layout) return;
    try {
      const r = await api.suggestTable(id, block.page, block.bbox);
      if (!r.columns.length) { setError("no text found inside this box to suggest columns from"); return; }
      setBlock({ ...block, table: { ...block.table, columns: r.columns } });
    } catch (e) {
      setError(String((e as Error).message || e));
    }
  };

  const saveData = async () => {
    try {
      const parsed = dataText.trim() ? JSON.parse(dataText) : null;
      await api.saveData(id, parsed);
      setData(parsed);
      setError("");
    } catch (e) {
      setError(`data: ${(e as Error).message}`);
    }
  };

  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      const typing = (e.target as HTMLElement)?.closest("input, textarea, select");
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z" && !typing) { e.preventDefault(); if (e.shiftKey) redo(); else undo(); }
      else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "y" && !typing) { e.preventDefault(); redo(); }
      else if ((e.key === "Delete" || e.key === "Backspace") && !typing && selected) { e.preventDefault(); removeBlock(); }
      else if (e.key === "Escape") { setSelected(null); setTool("select"); pick(null); }
      else if ((e.ctrlKey || e.metaKey) && e.key === "Enter") { e.preventDefault(); runPreview(); }
    };
    addEventListener("keydown", key);
    return () => removeEventListener("keydown", key);
  });

  if (error && !layout) return <div className="home"><div className="error">{error} — <a href="#/">back</a></div></div>;
  if (!project || !layout || !page) return <div className="loading">Loading…</div>;

  const issues = [...(layout.warnings ?? []).map((m) => ({ level: "layout", message: m })),
    ...(preview?.layout_warnings ?? []).map((m) => ({ level: "template", message: m })),
    ...(preview?.warnings ?? []).map((w) => ({ level: w.level, message: `${w.code}${w.path ? ` ${w.path}` : ""}: ${w.message}` }))];
  const counts = pageBlocks.reduce<Record<string, number>>((a, b) => ((a[b.kind] = (a[b.kind] ?? 0) + 1), a), {});

  return (
    <div className="editor">
      <header className="topbar">
        <a href="#/" className="brand">Template Studio</a>
        <span className="title">{project.meta.name}</span>
        <span className="muted small">{saved ? "saved" : "saving…"}</span>
        <div className="spacer" />
        <div className="seg">
          <button className={tool === "select" ? "on" : ""} onClick={() => setTool("select")} title="click blocks to edit; drag to move">Select</button>
          <button className={tool === "draw" ? "on" : ""} onClick={() => setTool("draw")} title="drag on the page to add a block" data-testid="tool-draw">Draw</button>
        </div>
        <button onClick={undo} disabled={!history.current.length} title="Ctrl+Z">Undo</button>
        <button onClick={redo} disabled={!future.current.length} title="Ctrl+Y">Redo</button>
        <button onClick={relayout}>Re-read PDF</button>
        <button className="primary" onClick={runPreview} disabled={!!busy} data-testid="preview" title="Ctrl+Enter">Preview</button>
        {preview && <a className="button" href={api.previewPdf(id, preview.stamp)} target="_blank" rel="noreferrer">PDF</a>}
        <a className="button" href={api.templateHtml(id)} target="_blank" rel="noreferrer" title="the generated template (after a preview)">HTML</a>
        <button className="primary" onClick={saveTemplate} disabled={!!busy} data-testid="save-template">Save template</button>
      </header>
      {(busy || error) && <div className={error ? "banner error" : "banner"}>{busy || error}{error && <button className="link" onClick={() => setError("")}>dismiss</button>}</div>}

      <div className="workspace">
        <nav className="pages">
          {layout.pages.map((p) => (
            <button key={p.number} className={p.number === pageNo ? "on" : ""} onClick={() => { setPageNo(p.number); setSelected(null); }}>
              <img src={api.pageUrl(id, p.number)} alt="" loading="lazy" />
              <span>{p.number}</span>
            </button>
          ))}
        </nav>

        <section className="pane">
          <div className="pane-head">
            <b>Original · page {pageNo}</b>
            <span className="legend">
              {ALL_KINDS.filter((k) => counts[k]).map((k) => (
                <label key={k} style={{ color: KIND_COLOR[k] }}>
                  <input type="checkbox" checked={showKinds.has(k)} onChange={(e) => {
                    const n = new Set(showKinds);
                    if (e.target.checked) n.add(k); else n.delete(k);
                    setShowKinds(n);
                  }} />{k} {counts[k]}
                </label>
              ))}
            </span>
          </div>
          <div className="scroll">
            <PageCanvas
              page={page}
              imageUrl={api.pageUrl(id, pageNo)}
              blocks={pageBlocks}
              selected={selected}
              tool={tool}
              showKinds={showKinds}
              onSelect={(s) => { setSelected(s); if (s) setSide("inspect"); }}
              onChange={(bid, bbox, final) => {
                const b = layout.blocks.find((x) => x.id === bid);
                if (!b) return;
                if (!final) {
                  if (!dragStart.current) dragStart.current = layout; // undo returns to before the drag
                  setBlock({ ...b, bbox }, false);
                } else if (dragStart.current) {
                  history.current.push(dragStart.current);
                  future.current = [];
                  dragStart.current = null;
                }
              }}
              onDraw={draw}
            />
          </div>
        </section>

        <section className="pane">
          <div className="pane-head">
            <b>Rendered template</b>
            {preview && (
              <span className="pager">
                <button onClick={() => setPreviewPage((n) => Math.max(1, n - 1))} disabled={previewPage <= 1}>‹</button>
                page {previewPage} / {preview.pages}
                <button onClick={() => setPreviewPage((n) => Math.min(preview.shown, n + 1))} disabled={previewPage >= preview.shown}>›</button>
                <span className="muted small">{preview.seconds}s</span>
              </span>
            )}
          </div>
          <div className="scroll">
            {preview ? (
              <img className="preview-img" src={api.previewUrl(id, previewPage, preview.stamp)} alt={`preview page ${previewPage}`} data-testid="preview-image" />
            ) : (
              <div className="empty">Press <b>Preview</b> to render the template with the sample data.</div>
            )}
          </div>
        </section>

        <aside className="side">
          <div className="tabs">
            <button className={side === "inspect" ? "on" : ""} onClick={() => setSide("inspect")}>Inspector</button>
            <button className={side === "data" ? "on" : ""} onClick={() => setSide("data")} data-testid="tab-data">Data</button>
            <button className={side === "issues" ? "on" : ""} onClick={() => setSide("issues")}>Issues {issues.length ? `(${issues.length})` : ""}</button>
          </div>
          <div className="side-body">
            {side === "inspect" && (
              <Inspector block={block} page={page} set={setBlock} remove={removeBlock} duplicate={duplicate}
                pick={pick} suggestTable={suggestTable} setPage={setPage} />
            )}
            {side === "data" && (
              <div className="data-panel">
                {pickLabel ? <div className="pickbar">Click a value to use it for <b>{pickLabel}</b> <button className="link" onClick={() => pick(null)}>cancel</button></div>
                  : <p className="muted small">Click a name to copy its path. Use <b>pick</b> next to a path box to fill it.</p>}
                <DataTree data={data} onPick={onPick} />
                <details className="group">
                  <summary>Edit sample data (JSON)</summary>
                  <textarea rows={10} value={dataText} onChange={(e) => setDataText(e.target.value)} spellCheck={false} />
                  <div className="btns">
                    <button onClick={saveData}>Save data</button>
                    <label className="button">Load file…<input type="file" accept=".json,application/json" hidden onChange={async (e) => {
                      const f = e.target.files?.[0];
                      if (f) setDataText(await f.text());
                    }} /></label>
                  </div>
                </details>
              </div>
            )}
            {side === "issues" && (
              <ul className="issues">
                {issues.length === 0 && <li className="muted">No issues. Run a preview to check the data.</li>}
                {issues.map((w, i) => <li key={i} className={`lvl-${w.level}`}><b>{w.level}</b> {w.message}</li>)}
              </ul>
            )}
          </div>
        </aside>
      </div>
    </div>
  );
}
