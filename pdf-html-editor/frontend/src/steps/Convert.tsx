import { useEffect, useMemo, useRef, useState } from "react";
import { api, fmtSecs, pageUrl, type Attempt, type Job, type Project, type Settings, type Unit } from "../api";
import { DocFrame, Modal, STATUS_STYLE, STATUS_TEXT, useJob } from "../components/shared";

const MODES = [
  { id: "code", title: "Code only", desc: "Exact positions from the PDF. Seconds. No AI.", hint: "fast" },
  { id: "ai-page", title: "AI: full page", desc: "The model writes each page as clean, semantic HTML in one go.", hint: "~1–3 min per page" },
  { id: "ai-sections", title: "AI: section by section", desc: "The model rewrites one part at a time — you see progress sooner and a failure costs less.", hint: "~1 min per part" },
];

function parsePages(s: string, max: number): number[] | null {
  if (!s.trim()) return [];
  const out = new Set<number>();
  for (const part of s.split(",")) {
    const m = part.trim().match(/^(\d+)(?:\s*-\s*(\d+))?$/);
    if (!m) return null;
    const a = Number(m[1]), b = Number(m[2] ?? m[1]);
    for (let i = Math.min(a, b); i <= Math.max(a, b); i++) if (i >= 1 && i <= max) out.add(i);
  }
  return [...out].sort((x, y) => x - y);
}

export default function ConvertStep({ project, onProject, onDone }: {
  project: Project; onProject: (p: Project) => void; onDone: () => void;
}) {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [test, setTest] = useState<{ ok: boolean; error: string | null; models: string[] } | null>(null);
  const [mode, setMode] = useState(project.mode ?? "ai-sections");
  const [pages, setPages] = useState("");
  const [jobId, setJobId] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [docHtml, setDocHtml] = useState<string | null>(null);
  const [page, setPage] = useState(1);
  const [focus, setFocus] = useState<string | null>(null);
  const [attempt, setAttempt] = useState<{ unit: Unit; a: Attempt } | null>(null);
  const [refresh, setRefresh] = useState(0);
  const lastRev = useRef(-1);
  const logEnd = useRef<HTMLDivElement>(null);

  useEffect(() => {
    api.settings().then(setSettings).catch(() => {});
    api.jobs(project.id).then((js) => {
      const conv = js.filter((j) => j.kind === "convert");
      if (conv.length) setJobId(conv[conv.length - 1].id);
    }).catch(() => {});
    if (project.converted) api.document(project.id).then((d) => setDocHtml(d.html)).catch(() => {});
  }, [project.id, project.converted]);

  const job = useJob(jobId, (j: Job) => {
    if (j.doc_rev !== lastRev.current) {
      lastRev.current = j.doc_rev;
      if (j.doc_rev > 0) api.document(project.id).then((d) => setDocHtml(d.html)).catch(() => {});
    }
    const run = j.units.find((u) => u.status === "running");
    if (run) { setPage(run.page); setFocus(null); }
    if (j.state !== "queued" && j.state !== "running") api.project(project.id).then(onProject).catch(() => {});
  }, refresh);
  useEffect(() => { logEnd.current?.scrollIntoView({ block: "nearest" }); }, [job?.events_total]);

  const running = job?.state === "queued" || job?.state === "running";
  const pageList = parsePages(pages, project.pages);
  const events = useAllEvents(job);

  async function start() {
    setError("");
    if (pageList === null) return setError("Pages: use numbers and ranges like 1-3, 5");
    try {
      if (settings && mode !== "code") await api.saveSettings(settings);
      lastRev.current = -1;
      const j = await api.startConvert(project.id, mode, pageList);
      setJobId(j.id);
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }
  async function runTest() {
    if (!settings) return;
    setTest(null);
    try { setTest(await api.testSettings(settings)); } catch (e) { setTest({ ok: false, error: String(e), models: [] }); }
  }
  async function showAttempt(u: Unit) {
    const all = await api.attempts(project.id);
    const a = all.filter((x) => x.job === job?.id && x.uid === u.uid).pop();
    if (a) setAttempt({ unit: u, a });
  }
  async function act(fn: () => Promise<unknown>) {
    setError("");
    try {
      await fn();
      const d = await api.document(project.id);
      setDocHtml(d.html);
      setRefresh((r) => r + 1);   // the job finished, so polling stopped: fetch its units once more
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }

  const liveSecs = job?.live?.since ? Date.now() / 1000 - job.live.since : 0;

  return (
    <div className="grid h-full grid-cols-[400px_1fr]">
      {/* ---------------- left: setup + monitor ---------------- */}
      <div className="flex min-h-0 flex-col gap-3 overflow-auto border-r border-slate-200 bg-white p-4">
        <div>
          <div className="label">How to convert</div>
          <div className="space-y-2">
            {MODES.map((m) => (
              <label key={m.id} className={`flex cursor-pointer gap-3 rounded-lg border p-3 ${mode === m.id ? "border-indigo-500 bg-indigo-50" : "border-slate-200 hover:bg-slate-50"}`}>
                <input type="radio" name="mode" className="mt-1" checked={mode === m.id} disabled={running} onChange={() => setMode(m.id)} />
                <span>
                  <span className="block text-sm font-semibold text-slate-800">{m.title} <span className="font-normal text-slate-400">· {m.hint}</span></span>
                  <span className="block text-xs text-slate-500">{m.desc}</span>
                </span>
              </label>
            ))}
          </div>
          {mode !== "code" && (
            <p className="mt-2 text-xs text-slate-500">
              The code version is made first, so you always have a full document. Each AI part replaces it only if it
              passes the checks: no added text, nothing left out, every picture kept.
            </p>
          )}
        </div>

        {mode !== "code" && settings && (
          <div className="rounded-lg border border-slate-200 p-3">
            <div className="label">Local model</div>
            <div className="grid grid-cols-[1fr_130px] gap-2">
              <input className="field" value={settings.url} disabled={running} onChange={(e) => setSettings({ ...settings, url: e.target.value })} />
              <input className="field" value={settings.model} disabled={running} list="models" onChange={(e) => setSettings({ ...settings, model: e.target.value })} />
              <datalist id="models">{test?.models.map((m) => <option key={m} value={m} />)}</datalist>
            </div>
            <div className="mt-2 flex items-center gap-2">
              <button className="btn btn-sm" onClick={runTest} disabled={running}>Test connection</button>
              {test && <span className={`text-xs ${test.ok ? "text-emerald-700" : "text-rose-700"}`}>{test.ok ? `connected · ${test.models.length} model(s)` : test.error}</span>}
            </div>
          </div>
        )}

        <div>
          <div className="label">Pages for the AI (empty = all {project.pages}; the others keep the code version)</div>
          <input className="field" placeholder="e.g. 1-3, 5" value={pages} disabled={running} onChange={(e) => setPages(e.target.value)} />
        </div>

        <div className="flex gap-2">
          {!running ? (
            <button className="btn btn-primary flex-1 justify-center" onClick={start}>
              {project.converted ? "Convert again" : "Start conversion"}
            </button>
          ) : (
            <button className="btn btn-danger flex-1 justify-center" onClick={() => jobId && api.cancel(jobId)}>Cancel</button>
          )}
          {project.converted && !running && <button className="btn" onClick={onDone}>Open editor →</button>}
        </div>
        {project.converted && !running && (
          <p className="text-xs text-amber-700">Converting again replaces the document (earlier versions stay in History).</p>
        )}
        {error && <div className="rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">{error}</div>}

        {job && (
          <div className="space-y-3 border-t border-slate-200 pt-3">
            <div className="flex items-center gap-2 text-sm">
              <span className={`chip ${job.state === "done" ? "bg-emerald-100 text-emerald-800" : job.state === "failed" ? "bg-rose-100 text-rose-700" : running ? "bg-amber-100 text-amber-800" : "bg-slate-100 text-slate-600"}`}>{job.state}</span>
              {job.progress.total > 0 && <span className="text-slate-600">{job.progress.done} / {job.progress.total} parts</span>}
              {running && job.eta_seconds != null && job.progress.total > 0 && <span className="ml-auto text-slate-500">about {fmtSecs(job.eta_seconds)} left</span>}
            </div>
            {job.progress.total > 0 && (
              <div className="h-1.5 overflow-hidden rounded bg-slate-100">
                <div className="h-full bg-indigo-500 transition-all" style={{ width: `${(job.progress.done / job.progress.total) * 100}%` }} />
              </div>
            )}
            {job.units.length > 0 && (
              <div className="divide-y divide-slate-100 rounded-lg border border-slate-200">
                {job.units.map((u) => (
                  <div key={u.uid} className={`px-3 py-2 text-sm ${focus === u.uid ? "bg-indigo-50" : ""}`}>
                    <div className="flex items-center gap-2">
                      <button className="font-mono text-xs text-slate-700 hover:underline" onClick={() => { setPage(u.page); setFocus(u.uid); }}>{u.uid}</button>
                      <span className={`chip ${STATUS_STYLE[u.status] ?? ""}`}>{STATUS_TEXT[u.status] ?? u.status}</span>
                      {u.seconds > 0 && <span className="text-xs text-slate-400">{Math.round(u.seconds)} s · {u.tokens} tok</span>}
                      <span className="ml-auto flex gap-1">
                        {u.attempt !== null && <button className="btn btn-sm" onClick={() => showAttempt(u)}>Answer</button>}
                        {u.status === "failed" && u.attempt !== null && !running &&
                          <button className="btn btn-sm" title="Use the AI answer despite the problems" onClick={() => act(() => api.applyUnit(job.id, u.uid))}>Use anyway</button>}
                        {u.status === "ai" && !running &&
                          <button className="btn btn-sm" onClick={() => act(() => api.revert(project.id, u.uid))}>Use code</button>}
                      </span>
                    </div>
                    {u.reasons.length > 0 && <div className="mt-1 text-xs text-rose-700">{u.reasons.join(" · ")}</div>}
                  </div>
                ))}
              </div>
            )}
            {running && job.live?.uid && (
              <div className="rounded-lg border border-amber-200 bg-amber-50 p-2">
                <div className="mb-1 flex text-xs font-medium text-amber-900">
                  <span>Model writing {job.live.uid}</span>
                  <span className="ml-auto">{job.live.tokens ?? 0} tokens · {Math.round(liveSecs)} s</span>
                </div>
                <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-all font-mono text-[11px] text-amber-950">{(job.live.text ?? "").slice(-1500) || "(reading the prompt…)"}</pre>
              </div>
            )}
            <div>
              <div className="label">Log</div>
              <div className="max-h-52 overflow-auto rounded-lg bg-slate-900 p-2 font-mono text-[11px] leading-relaxed">
                {events.filter((e) => e.level !== "debug").map((e, i) => (
                  <div key={i} className={e.level === "error" ? "text-rose-300" : e.level === "warn" ? "text-amber-300" : "text-slate-200"}>
                    <span className="text-slate-500">{new Date(e.t * 1000).toLocaleTimeString()} </span>{e.msg}
                  </div>
                ))}
                <div ref={logEnd} />
              </div>
            </div>
          </div>
        )}
      </div>

      {/* ---------------- right: original next to the HTML ---------------- */}
      <div className="flex min-h-0 flex-col">
        <div className="flex items-center gap-2 border-b border-slate-200 bg-white px-4 py-2 text-sm">
          <span className="text-slate-500">Page</span>
          <button className="btn btn-sm" disabled={page <= 1} onClick={() => { setPage(page - 1); setFocus(null); }}>‹</button>
          <span className="w-16 text-center">{page} / {project.pages}</span>
          <button className="btn btn-sm" disabled={page >= project.pages} onClick={() => { setPage(page + 1); setFocus(null); }}>›</button>
          <span className="ml-4 text-xs text-slate-400">Left: original PDF · Right: the HTML document</span>
        </div>
        <div className="grid min-h-0 flex-1 grid-cols-2 gap-px bg-slate-300">
          <div className="overflow-auto bg-slate-200 p-4">
            <img src={pageUrl(project.id, page)} alt={`page ${page}`} className="mx-auto max-w-full bg-white shadow" />
          </div>
          <div className="min-h-0 bg-slate-200">
            {docHtml ? <DocFrame pid={project.id} html={docHtml} page={page} highlight={focus} />
              : <div className="flex h-full items-center justify-center text-sm text-slate-500">The HTML appears here as soon as the conversion starts.</div>}
          </div>
        </div>
      </div>

      {attempt && (
        <Modal wide title={`AI answer for ${attempt.unit.uid} · ${attempt.a.ok ? "passed the checks" : "did not pass"}`} onClose={() => setAttempt(null)}>
          <AttemptView a={attempt.a} />
        </Modal>
      )}
    </div>
  );
}

function AttemptView({ a }: { a: Attempt }) {
  return (
    <div className="space-y-3 text-sm">
      <div className="text-slate-600">{a.prompt_tokens} prompt tokens · {a.output_tokens} written · {Math.round(a.seconds)} s · stopped: {a.done_reason}</div>
      {a.reasons.length > 0 && <ul className="list-disc pl-5 text-rose-700">{a.reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>}
      {a.notes.length > 0 && <ul className="list-disc pl-5 text-slate-500">{a.notes.map((r, i) => <li key={i}>{r}</li>)}</ul>}
      <div className="label">What the model wrote</div>
      <pre className="max-h-96 overflow-auto whitespace-pre-wrap break-all rounded bg-slate-900 p-3 font-mono text-[11px] text-slate-100">{a.answer}</pre>
    </div>
  );
}

/** The job endpoint returns all events each poll; keep them stable for rendering. */
function useAllEvents(job: Job | null) {
  return useMemo(() => job?.events ?? [], [job]);
}
