import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, exportUrl, filesBase, fitZoom, pageUrl, withBase, type Project, type Version } from "../api";
import { DocFrame, Modal, useJob } from "../components/shared";

type Mode = "visual" | "html" | "css";
const HISTORY_MAX = 100;
const EDITOR_CSS = `<style id="editor-style">
[data-editor-sel]{outline:2px solid #6366f1 !important;outline-offset:1px}
[data-editor-hover]{outline:1px dashed #a5b4fc}
[contenteditable="true"]{outline:2px solid #f59e0b !important;cursor:text}
.sec{position:relative}
</style>`;
const QUICK = [
  "Use proper headings for the titles",
  "Turn the label/value pairs into a two-column table",
  "Put these blocks side by side in two columns",
  "Make the rows that line up into a table with a header row",
  "Tidy up: clean semantic HTML, same text",
];

/** Serialize the live iframe document back to the master HTML (editor-only things removed). */
function serialize(doc: Document): string {
  const root = doc.documentElement.cloneNode(true) as HTMLElement;
  root.querySelectorAll("[data-editor-base], #editor-style, #editor-zoom").forEach((e) => e.remove());
  root.querySelectorAll("[data-editor-sel],[data-editor-hover],[contenteditable]").forEach((e) => {
    e.removeAttribute("data-editor-sel");
    e.removeAttribute("data-editor-hover");
    e.removeAttribute("contenteditable");
  });
  return "<!DOCTYPE html>\n" + root.outerHTML + "\n";
}

function styleBlock(html: string, id: string): string {
  const d = new DOMParser().parseFromString(html, "text/html");
  return d.getElementById(id)?.textContent ?? "";
}
function setStyleBlock(html: string, id: string, css: string): string {
  const d = new DOMParser().parseFromString(html, "text/html");
  let el = d.getElementById(id);
  if (!el) { el = d.createElement("style"); el.id = id; d.head.appendChild(el); }
  el.textContent = css;
  return "<!DOCTYPE html>\n" + d.documentElement.outerHTML + "\n";
}
function replaceSection(html: string, sid: string, inner: string): string {
  const d = new DOMParser().parseFromString(html, "text/html");
  const el = d.querySelector(`[data-sec="${CSS.escape(sid)}"]`);
  if (el) { el.innerHTML = inner; el.setAttribute("data-src", "ai"); el.classList.add("ai"); }
  return "<!DOCTYPE html>\n" + d.documentElement.outerHTML + "\n";
}

const pt = (px: string) => (px ? `${Math.round(parseFloat(px) * 0.75 * 10) / 10}` : "");
function rgbToHex(c: string): string {
  const m = c.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+))?/);
  if (!m || (m[4] !== undefined && Number(m[4]) === 0)) return "";
  return "#" + [m[1], m[2], m[3]].map((v) => Number(v).toString(16).padStart(2, "0")).join("");
}

export default function EditStep({ project }: { project: Project }) {
  const [html, setHtml] = useState<string | null>(null);         // the truth
  const [frameHtml, setFrameHtml] = useState<string | null>(null); // what the iframe was loaded with
  const hist = useRef<{ past: string[]; future: string[] }>({ past: [], future: [] });
  const [frameKey, setFrameKey] = useState(0);                     // bump = reload the iframe
  const [saved, setSaved] = useState<string | null>(null);
  const [mode, setMode] = useState<Mode>("visual");
  const [source, setSource] = useState("");
  const [cssTheme, setCssTheme] = useState("");
  const [cssCustom, setCssCustom] = useState("");
  const [sel, setSel] = useState<HTMLElement | null>(null);
  const [selTick, setSelTick] = useState(0);
  const [msg, setMsg] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const [showOriginal, setShowOriginal] = useState(true);
  const [busy, setBusy] = useState("");
  const [versions, setVersions] = useState<Version[] | null>(null);
  const [preview, setPreview] = useState<{ n: number; html: string } | null>(null);
  const [exported, setExported] = useState<string | null>(null);
  const frame = useRef<HTMLIFrameElement>(null);
  const htmlRef = useRef<string | null>(null);
  htmlRef.current = html;

  const load = useCallback(async () => {
    const d = await api.document(project.id);
    hist.current = { past: [], future: [] };
    setSaved(d.html); show(d.html);
  }, [project.id]);
  useEffect(() => { load().catch((e) => setMsg({ kind: "err", text: String(e.message ?? e) })); }, [load]);

  const dirty = html !== null && html !== saved;
  useEffect(() => {
    const warn = (e: BeforeUnloadEvent) => { if (dirty) e.preventDefault(); };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  /** Show a state in the iframe (reloads it even when the string equals what it was loaded with). */
  function show(next: string) {
    setHtml(next); setFrameHtml(next); setFrameKey((k) => k + 1); setSel(null);
  }
  /** Record a new state. reload: the iframe must show it (it was not already edited in place). */
  const commit = useCallback((next: string, reload: boolean) => {
    const cur = htmlRef.current;
    if (cur === null || next === cur) return;
    const h = hist.current;
    h.past = [...h.past.slice(-(HISTORY_MAX - 1)), cur];
    h.future = [];
    if (reload) show(next); else setHtml(next);
  }, []);
  const commitFrame = useCallback(() => {
    const doc = frame.current?.contentDocument;
    if (doc) commit(serialize(doc), false);
  }, [commit]);

  const undo = useCallback(() => {
    const h = hist.current, cur = htmlRef.current;
    if (!h.past.length || cur === null) return;
    const prev = h.past[h.past.length - 1];
    h.past = h.past.slice(0, -1);
    h.future = [cur, ...h.future];
    show(prev);
  }, []);
  const redo = useCallback(() => {
    const h = hist.current, cur = htmlRef.current;
    if (!h.future.length || cur === null) return;
    const next = h.future[0];
    h.future = h.future.slice(1);
    h.past = [...h.past, cur];
    show(next);
  }, []);

  async function save(note = "edited") {
    if (html === null) return false;
    setBusy("Saving…");
    try {
      const r = await api.saveDocument(project.id, html, note);
      setSaved(html);
      setMsg({ kind: "ok", text: `Saved as version ${r.version}` + (r.removed.length ? ` · removed unsafe parts: ${r.removed.join(", ")}` : "") });
      return true;
    } catch (e) {
      setMsg({ kind: "err", text: e instanceof Error ? e.message : String(e) });
      return false;
    } finally { setBusy(""); }
  }

  // keyboard: undo / redo / save, in the page and inside the iframe
  useEffect(() => {
    const ro = new ResizeObserver(() => fitZoom(frame.current));
    const el = frame.current?.parentElement;
    if (el) ro.observe(el);
    return () => ro.disconnect();
  }, [mode, showOriginal, html === null]);

  const keys = useRef<(e: KeyboardEvent) => void>(() => {});
  keys.current = (e: KeyboardEvent) => {
    if (!(e.ctrlKey || e.metaKey)) return;
    const k = e.key.toLowerCase();
    const inText = (e.target as HTMLElement)?.isContentEditable || ["TEXTAREA", "INPUT"].includes((e.target as HTMLElement)?.tagName);
    if (k === "s") { e.preventDefault(); save(); }
    else if (!inText && k === "z" && !e.shiftKey) { e.preventDefault(); undo(); }
    else if (!inText && (k === "y" || (k === "z" && e.shiftKey))) { e.preventDefault(); redo(); }
  };
  useEffect(() => {
    const h = (e: KeyboardEvent) => keys.current(e);
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, []);

  // wire the iframe after each load
  const onFrameLoad = () => {
    const doc = frame.current?.contentDocument;
    if (!doc) return;
    fitZoom(frame.current);
    doc.addEventListener("keydown", (e) => keys.current(e));
    doc.addEventListener("mouseover", (e) => {
      doc.querySelectorAll("[data-editor-hover]").forEach((x) => x.removeAttribute("data-editor-hover"));
      const t = e.target as HTMLElement;
      if (t && t !== doc.body && t !== doc.documentElement) t.setAttribute("data-editor-hover", "");
    });
    doc.addEventListener("click", (e) => {
      const t = e.target as HTMLElement;
      if (t.isContentEditable) return;
      e.preventDefault();
      if (!t || t === doc.body || t === doc.documentElement) return;
      select(t);
    });
    doc.addEventListener("dblclick", (e) => {
      const t = e.target as HTMLElement;
      if (!t || t === doc.body || !t.textContent?.trim()) return;
      e.preventDefault();
      startTextEdit(t);
    });
  };
  function select(el: HTMLElement | null) {
    const doc = frame.current?.contentDocument;
    doc?.querySelectorAll("[data-editor-sel]").forEach((x) => x.removeAttribute("data-editor-sel"));
    el?.setAttribute("data-editor-sel", "");
    setSel(el);
    setSelTick((t) => t + 1);
  }
  function startTextEdit(el: HTMLElement) {
    select(el);
    el.contentEditable = "true";
    el.focus();
    const done = () => {
      el.removeAttribute("contenteditable");
      el.removeEventListener("blur", done);
      commitFrame();
    };
    el.addEventListener("blur", done);
  }
  function styleSel(prop: string, value: string) {
    if (!sel) return;
    if (prop === "all-inline") sel.removeAttribute("style");
    else if (value) sel.style.setProperty(prop, value);
    else sel.style.removeProperty(prop);
    if (!sel.getAttribute("style")) sel.removeAttribute("style");
    commitFrame(); setSelTick((t) => t + 1);
  }
  function structural(action: "delete" | "duplicate" | "up" | "down" | "parent") {
    if (!sel) return;
    const p = sel.parentElement;
    if (action === "parent") { if (p && p.tagName !== "BODY") select(p); return; }
    if (sel.matches("section.page, [data-region]") && action === "delete") {
      setMsg({ kind: "err", text: "Pages, headers and footers cannot be deleted here; use HTML mode." });
      return;
    }
    if (action === "delete") { sel.remove(); select(null); }
    if (action === "duplicate") { const c = sel.cloneNode(true) as HTMLElement; c.removeAttribute("data-editor-sel"); c.removeAttribute("data-sec"); sel.after(c); }
    if (action === "up" && sel.previousElementSibling) sel.previousElementSibling.before(sel);
    if (action === "down" && sel.nextElementSibling) sel.nextElementSibling.after(sel);
    commitFrame();
  }

  // mode switches
  function switchMode(m: Mode) {
    if (html === null || m === mode) return;
    // leaving a text mode: its edits become one history step (state updates land after this handler,
    // so the new value is carried in `next`, never read back from state)
    let next = html;
    if (mode === "html") next = source;
    if (mode === "css") {
      if (cssTheme !== styleBlock(next, "doc-theme")) next = setStyleBlock(next, "doc-theme", cssTheme);
      if (cssCustom !== styleBlock(next, "doc-custom")) next = setStyleBlock(next, "doc-custom", cssCustom);
    }
    if (next !== html) commit(next, true);
    if (m === "html") setSource(next);
    if (m === "css") { setCssTheme(styleBlock(next, "doc-theme")); setCssCustom(styleBlock(next, "doc-custom")); }
    if (m === "visual" && next === html) { setFrameHtml(next); setFrameKey((k) => k + 1); }
    setMode(m);
  }

  const secId = sel?.closest("[data-sec]")?.getAttribute("data-sec") ?? null;
  const secSrc = sel?.closest("[data-sec]")?.getAttribute("data-src") ?? null;
  const selPage = Number(sel?.closest("section.page")?.getAttribute("data-src-page") ?? 0) || 1;
  const [origPage, setOrigPage] = useState(1);
  useEffect(() => { if (sel) setOrigPage(selPage); }, [sel, selPage]);

  async function exportPdf() {
    if (dirty && !(await save("before export"))) return;
    setBusy("Making the PDF…");
    try {
      const r = await api.exportPdf(project.id);
      setMsg({ kind: "ok", text: `PDF ready: ${r.pages} page(s) in ${r.seconds}s` + (r.warnings.length ? ` · ${r.warnings.join("; ")}` : "") });
      setExported(exportUrl(project.id, r.file));
    } catch (e) { setMsg({ kind: "err", text: e instanceof Error ? e.message : String(e) }); }
    finally { setBusy(""); }
  }

  const frameDoc = useMemo(() => (frameHtml ? withBase(frameHtml, filesBase(project.id)).replace(/<\/head>/i, EDITOR_CSS + "</head>") : ""),
    [frameHtml, project.id]);

  if (html === null) return <div className="p-6 text-sm text-slate-500">{msg?.text ?? "Loading the document…"}</div>;

  return (
    <div className="flex h-full flex-col">
      {/* ---------------- toolbar ---------------- */}
      <div className="flex items-center gap-2 border-b border-slate-200 bg-white px-3 py-2">
        <div className="flex rounded-md border border-slate-300 p-0.5">
          {(["visual", "html", "css"] as Mode[]).map((m) => (
            <button key={m} onClick={() => switchMode(m)}
                    className={`rounded px-3 py-1 text-sm ${mode === m ? "bg-indigo-600 text-white" : "text-slate-600 hover:bg-slate-100"}`}>
              {m === "visual" ? "Visual" : m === "html" ? "HTML source" : "CSS"}
            </button>
          ))}
        </div>
        <button className="btn btn-sm" onClick={undo} disabled={!hist.current.past.length || mode !== "visual"} title="Ctrl+Z">↶ Undo</button>
        <button className="btn btn-sm" onClick={redo} disabled={!hist.current.future.length || mode !== "visual"} title="Ctrl+Y">↷ Redo</button>
        <button className={`btn btn-sm ${dirty ? "btn-primary" : ""}`} onClick={() => save()} disabled={!dirty || !!busy} title="Ctrl+S">
          {dirty ? "Save" : "Saved"}
        </button>
        <button className="btn btn-sm" onClick={async () => setVersions(await api.versions(project.id))}>History</button>
        <label className="ml-2 flex items-center gap-1.5 text-sm text-slate-600">
          <input type="checkbox" checked={showOriginal} onChange={(e) => setShowOriginal(e.target.checked)} /> Original
        </label>
        <div className="flex-1" />
        {busy && <span className="text-xs text-slate-500">{busy}</span>}
        {msg && (
          <span className={`max-w-md truncate text-xs ${msg.kind === "ok" ? "text-emerald-700" : "text-rose-700"}`} title={msg.text}
                onClick={() => setMsg(null)}>{msg.text}</span>
        )}
        <button className="btn btn-sm" onClick={exportPdf} disabled={!!busy}>Export PDF</button>
        {exported && <a className="btn btn-sm btn-primary" href={exported} target="_blank" rel="noreferrer">Open PDF</a>}
      </div>

      <div className="flex min-h-0 flex-1">
        {showOriginal && (
          <div className="flex w-[34%] min-w-0 flex-col border-r border-slate-300 bg-slate-200">
            <div className="flex items-center gap-2 bg-white px-3 py-1.5 text-xs text-slate-500">
              Original page
              <button className="btn btn-sm" disabled={origPage <= 1} onClick={() => setOrigPage(origPage - 1)}>‹</button>
              {origPage} / {project.pages}
              <button className="btn btn-sm" disabled={origPage >= project.pages} onClick={() => setOrigPage(origPage + 1)}>›</button>
            </div>
            <div className="min-h-0 flex-1 overflow-auto p-3">
              <img src={pageUrl(project.id, origPage)} alt="" className="mx-auto max-w-full bg-white shadow" />
            </div>
          </div>
        )}

        {/* ---------------- the document ---------------- */}
        <div className="min-w-0 flex-1">
          {mode === "visual" && (
            <iframe key={frameKey} ref={frame} title="editor" sandbox="allow-same-origin" srcDoc={frameDoc} onLoad={onFrameLoad}
                    className="h-full w-full border-0 bg-slate-200" />
          )}
          {mode === "html" && (
            <textarea className="h-full w-full resize-none border-0 bg-slate-900 p-3 font-mono text-xs leading-relaxed text-slate-100 focus:outline-none"
                      spellCheck={false} value={source} onChange={(e) => setSource(e.target.value)} />
          )}
          {mode === "css" && (
            <div className="grid h-full grid-rows-[auto_1fr_auto_2fr] gap-1 bg-slate-100 p-3">
              <div className="label">Theme (colours and font used by the whole document)</div>
              <textarea className="field resize-none font-mono text-xs" spellCheck={false} value={cssTheme} onChange={(e) => setCssTheme(e.target.value)} />
              <div className="label mt-2">Your CSS (applies after everything else)</div>
              <textarea className="field resize-none font-mono text-xs" spellCheck={false} value={cssCustom}
                        placeholder={".sec.ai h1 { color: var(--accent); }\nsection.page table th { background: #eef; }"}
                        onChange={(e) => setCssCustom(e.target.value)} />
            </div>
          )}
        </div>

        {/* ---------------- right panel ---------------- */}
        <aside className="flex w-80 shrink-0 flex-col overflow-auto border-l border-slate-200 bg-white">
          {mode !== "visual" ? (
            <div className="space-y-2 p-4 text-sm text-slate-600">
              <p>Edit the {mode === "html" ? "HTML source" : "CSS"} directly. Switch back to <b>Visual</b> to see the result; the change becomes one undo step.</p>
              <p className="text-xs text-slate-400">Scripts, event handlers and outside links are removed when you save.</p>
            </div>
          ) : (
            <>
              <Properties key={selTick} el={sel} onStyle={styleSel} onAction={structural} onEditText={() => sel && startTextEdit(sel)} />
              <AgentPanel project={project} sid={secId} src={secSrc} dirty={dirty} html={html}
                          save={save} onApplied={load} onError={(t) => setMsg({ kind: "err", text: t })}
                          sections={Array.from(new DOMParser().parseFromString(html, "text/html").querySelectorAll("[data-sec]")).map((e) => e.getAttribute("data-sec")!)}
                          onPick={(s) => { const el = frame.current?.contentDocument?.querySelector(`[data-sec="${CSS.escape(s)}"]`) as HTMLElement | null; if (el) { select(el); el.scrollIntoView({ block: "center" }); } }} />
            </>
          )}
        </aside>
      </div>

      {versions && (
        <Modal wide title="Saved versions" onClose={() => { setVersions(null); setPreview(null); }}>
          <div className="grid h-[70vh] grid-cols-[260px_1fr] gap-3">
            <div className="divide-y divide-slate-100 overflow-auto rounded border border-slate-200">
              {[...versions].reverse().map((v) => (
                <button key={v.n} onClick={async () => setPreview({ n: v.n, html: (await api.version(project.id, v.n)).html })}
                        className={`block w-full px-3 py-2 text-left text-sm hover:bg-slate-50 ${preview?.n === v.n ? "bg-indigo-50" : ""}`}>
                  <div className="font-medium text-slate-800">Version {v.n}</div>
                  <div className="text-xs text-slate-500">{new Date(v.time * 1000).toLocaleString()} · {v.note}</div>
                </button>
              ))}
            </div>
            <div className="flex min-h-0 flex-col gap-2">
              {preview ? (
                <>
                  <div className="min-h-0 flex-1 rounded border border-slate-200"><DocFrame pid={project.id} html={preview.html} /></div>
                  <div><button className="btn btn-primary" onClick={() => { commit(preview.html, true); setVersions(null); setPreview(null); setMsg({ kind: "ok", text: `Version ${preview.n} restored (not saved yet)` }); }}>Restore this version</button></div>
                </>
              ) : <div className="text-sm text-slate-500">Choose a version to preview it.</div>}
            </div>
          </div>
        </Modal>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ properties of the selected element
function Properties({ el, onStyle, onAction, onEditText }: {
  el: HTMLElement | null; onStyle: (p: string, v: string) => void;
  onAction: (a: "delete" | "duplicate" | "up" | "down" | "parent") => void; onEditText: () => void;
}) {
  if (!el) {
    return <div className="border-b border-slate-200 p-4 text-sm text-slate-500">Click anything in the document to select it. Double-click text to edit it.</div>;
  }
  const cs = el.ownerDocument.defaultView!.getComputedStyle(el);
  const bold = Number(cs.fontWeight) >= 600;
  return (
    <div className="space-y-3 border-b border-slate-200 p-4">
      <div className="flex items-center gap-2">
        <span className="chip bg-indigo-100 font-mono text-indigo-800">&lt;{el.tagName.toLowerCase()}&gt;</span>
        <span className="truncate text-xs text-slate-500">{el.className && typeof el.className === "string" ? "." + el.className.split(" ").join(".") : ""}</span>
      </div>
      <div className="flex flex-wrap gap-1">
        <button className="btn btn-sm" onClick={onEditText} disabled={!el.textContent?.trim()}>Edit text</button>
        <button className="btn btn-sm" onClick={() => onAction("parent")}>Select parent</button>
        <button className="btn btn-sm" onClick={() => onAction("up")}>↑</button>
        <button className="btn btn-sm" onClick={() => onAction("down")}>↓</button>
        <button className="btn btn-sm" onClick={() => onAction("duplicate")}>Duplicate</button>
        <button className="btn btn-sm btn-danger" onClick={() => onAction("delete")}>Delete</button>
      </div>
      <div className="grid grid-cols-2 gap-2">
        <label><span className="label">Size (pt)</span>
          <input className="field" type="number" step="0.5" defaultValue={pt(cs.fontSize)} onBlur={(e) => e.target.value !== pt(cs.fontSize) && onStyle("font-size", e.target.value ? `${e.target.value}pt` : "")} /></label>
        <label><span className="label">Align</span>
          <select className="field" defaultValue={cs.textAlign} onChange={(e) => onStyle("text-align", e.target.value)}>
            {["left", "center", "right", "justify", "start"].map((a) => <option key={a}>{a}</option>)}
          </select></label>
        <label><span className="label">Text colour</span>
          <input className="field h-8 p-0.5" type="color" defaultValue={rgbToHex(cs.color) || "#000000"} onChange={(e) => onStyle("color", e.target.value)} /></label>
        <label><span className="label">Background</span>
          <div className="flex gap-1">
            <input className="field h-8 p-0.5" type="color" defaultValue={rgbToHex(cs.backgroundColor) || "#ffffff"} onChange={(e) => onStyle("background-color", e.target.value)} />
            <button className="btn btn-sm" title="No background" onClick={() => onStyle("background-color", "")}>✕</button>
          </div></label>
      </div>
      <div className="flex gap-1">
        <button className={`btn btn-sm ${bold ? "btn-primary" : ""}`} onClick={() => onStyle("font-weight", bold ? "400" : "700")}>B</button>
        <button className={`btn btn-sm italic ${cs.fontStyle === "italic" ? "btn-primary" : ""}`} onClick={() => onStyle("font-style", cs.fontStyle === "italic" ? "normal" : "italic")}>I</button>
        <button className={`btn btn-sm underline ${cs.textDecorationLine.includes("underline") ? "btn-primary" : ""}`} onClick={() => onStyle("text-decoration", cs.textDecorationLine.includes("underline") ? "none" : "underline")}>U</button>
        <button className="btn btn-sm ml-auto" title="Remove this element's own styling" onClick={() => onStyle("all-inline", "")}>Clear style</button>
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ AI agent for one section
function AgentPanel({ project, sid, src, dirty, html, save, onApplied, onError, sections, onPick }: {
  project: Project; sid: string | null; src: string | null; dirty: boolean; html: string;
  save: (note?: string) => Promise<boolean>; onApplied: () => Promise<void>; onError: (t: string) => void;
  sections: string[]; onPick: (sid: string) => void;
}) {
  const [text, setText] = useState("");
  const [jobId, setJobId] = useState<string | null>(null);
  const [compare, setCompare] = useState(false);
  const job = useJob(jobId);
  const running = job?.state === "queued" || job?.state === "running";
  const p = job?.proposal;

  async function send() {
    if (!sid || !text.trim()) return;
    if (dirty && !(await save("before AI edit"))) return;
    try { setJobId((await api.startAgent(project.id, sid, text)).id); } catch (e) { onError(e instanceof Error ? e.message : String(e)); }
  }
  async function accept() {
    if (!job) return;
    try { await api.applyProposal(job.id); setJobId(null); setText(""); await onApplied(); } catch (e) { onError(e instanceof Error ? e.message : String(e)); }
  }
  async function useCode() {
    if (!sid) return;
    if (dirty && !(await save("before restoring code version"))) return;
    try { await api.revert(project.id, sid); await onApplied(); } catch (e) { onError(e instanceof Error ? e.message : String(e)); }
  }

  return (
    <div className="space-y-3 p-4">
      <div className="text-sm font-semibold text-slate-800">AI agent</div>
      <label className="block"><span className="label">Part of the document</span>
        <select className="field" value={sid ?? ""} onChange={(e) => e.target.value && onPick(e.target.value)}>
          <option value="">— click in the document or choose —</option>
          {sections.map((s) => <option key={s} value={s}>{s}</option>)}
        </select></label>
      {sid && (
        <div className="flex items-center gap-2 text-xs text-slate-500">
          Made by: <span className={`chip ${src === "ai" ? "bg-emerald-100 text-emerald-800" : "bg-slate-100 text-slate-600"}`}>{src === "ai" ? "AI" : "code"}</span>
          {src === "ai" && <button className="btn btn-sm ml-auto" onClick={useCode}>Use code version</button>}
        </div>
      )}
      <textarea className="field h-24 resize-none" placeholder="What should change? e.g. make the inspection items a table" value={text}
                disabled={!sid || running} onChange={(e) => setText(e.target.value)} />
      <div className="flex flex-wrap gap-1">
        {QUICK.map((q) => <button key={q} className="chip bg-slate-100 text-left text-slate-600 hover:bg-slate-200" disabled={!sid || running} onClick={() => setText(q)}>{q}</button>)}
      </div>
      <div className="flex gap-2">
        <button className="btn btn-primary flex-1 justify-center" disabled={!sid || !text.trim() || running} onClick={send}>Ask the agent</button>
        {running && <button className="btn btn-danger" onClick={() => job && api.cancel(job.id)}>Stop</button>}
      </div>
      <p className="text-[11px] text-slate-400">The agent may only rearrange and restyle the text that is already there. Answers that add text are flagged.</p>

      {job && running && (
        <div className="rounded-lg border border-amber-200 bg-amber-50 p-2 text-xs text-amber-900">
          <div className="mb-1 flex"><span>{job.state === "queued" ? "Waiting for the model…" : "Writing…"}</span><span className="ml-auto">{job.live?.tokens ?? 0} tokens</span></div>
          <pre className="max-h-32 overflow-auto whitespace-pre-wrap break-all font-mono text-[10px]">{(job.live?.text ?? "").slice(-800)}</pre>
        </div>
      )}
      {job && !running && job.state !== "done" && (
        <div className="text-xs text-rose-700">{job.events.filter((e) => e.level === "error" || e.level === "warn").map((e) => e.msg).join(" · ") || job.state}</div>
      )}
      {p && !p.applied && (
        <div className={`space-y-2 rounded-lg border p-2 ${p.ok ? "border-emerald-300 bg-emerald-50" : "border-rose-300 bg-rose-50"}`}>
          <div className="text-xs font-semibold">{p.ok ? "Proposal ready" : "Proposal has problems"}</div>
          {p.reasons.length > 0 && <ul className="list-disc pl-4 text-xs text-rose-700">{p.reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>}
          {p.notes.length > 0 && <ul className="list-disc pl-4 text-xs text-slate-600">{p.notes.map((r, i) => <li key={i}>{r}</li>)}</ul>}
          <div className="flex gap-1">
            <button className="btn btn-sm" onClick={() => setCompare(true)}>Compare</button>
            <button className="btn btn-sm btn-primary" disabled={!p.html.trim()} onClick={accept}>{p.ok ? "Accept" : "Accept anyway"}</button>
            <button className="btn btn-sm" onClick={() => setJobId(null)}>Reject</button>
          </div>
        </div>
      )}
      {compare && p && (
        <Modal wide title={`${p.sid}: before and after`} onClose={() => setCompare(false)}>
          <div className="grid h-[70vh] grid-cols-2 gap-3">
            <div className="flex min-h-0 flex-col"><div className="label">Now</div>
              <div className="min-h-0 flex-1 rounded border"><DocFrame pid={project.id} html={html} highlight={p.sid} /></div></div>
            <div className="flex min-h-0 flex-col"><div className="label">Proposal</div>
              <div className="min-h-0 flex-1 rounded border"><DocFrame pid={project.id} html={replaceSection(html, p.sid, p.html)} highlight={p.sid} /></div></div>
          </div>
        </Modal>
      )}
    </div>
  );
}
