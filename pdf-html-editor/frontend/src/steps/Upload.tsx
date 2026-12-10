import { useEffect, useRef, useState } from "react";
import { api, fmtBytes, pageUrl, upload, type Project } from "../api";

export default function UploadStep({ current, onOpen }: { current: Project | null; onOpen: (p: Project, step?: number) => void }) {
  const [projects, setProjects] = useState<Project[]>([]);
  const [progress, setProgress] = useState<number | null>(null);
  const [error, setError] = useState("");
  const [over, setOver] = useState(false);
  const [done, setDone] = useState<Project | null>(current);
  const input = useRef<HTMLInputElement>(null);

  const refresh = () => api.projects().then(setProjects).catch((e) => setError(String(e.message ?? e)));
  useEffect(() => { refresh(); }, []);

  async function send(file: File | undefined) {
    if (!file) return;
    setError("");
    if (!file.name.toLowerCase().endsWith(".pdf")) return setError("Choose a PDF file.");
    if (file.size > 50 * 1024 * 1024) return setError("The file is larger than 50 MB.");
    setProgress(0);
    try {
      const p = await upload(file, setProgress);
      setDone(p);
      refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setProgress(null);
    }
  }

  return (
    <div className="mx-auto grid h-full max-w-6xl grid-cols-[1fr_340px] gap-6 overflow-auto p-6">
      <section className="space-y-4">
        <div
          onDragOver={(e) => { e.preventDefault(); setOver(true); }}
          onDragLeave={() => setOver(false)}
          onDrop={(e) => { e.preventDefault(); setOver(false); send(e.dataTransfer.files[0]); }}
          onClick={() => input.current?.click()}
          className={`card flex cursor-pointer flex-col items-center justify-center gap-2 border-2 border-dashed px-6 py-14 text-center transition ${over ? "border-indigo-500 bg-indigo-50" : "border-slate-300"}`}
        >
          <div className="text-4xl text-slate-400">⇪</div>
          <div className="text-base font-semibold text-slate-700">Drop a PDF here or click to choose</div>
          <div className="text-sm text-slate-500">Up to 50 MB · it stays on this computer and your local model</div>
          <input ref={input} type="file" accept="application/pdf,.pdf" className="hidden"
                 onChange={(e) => { send(e.target.files?.[0]); e.target.value = ""; }} />
        </div>
        {progress !== null && (
          <div className="card p-4">
            <div className="mb-2 text-sm text-slate-600">{progress < 1 ? "Uploading…" : "Reading the PDF and drawing page previews…"}</div>
            <div className="h-2 overflow-hidden rounded bg-slate-100">
              <div className="h-full bg-indigo-500 transition-all" style={{ width: `${Math.round(progress * 100)}%` }} />
            </div>
          </div>
        )}
        {error && <div className="rounded-md border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">{error}</div>}
        {done && (
          <div className="card flex gap-4 p-4">
            <img src={pageUrl(done.id, 1)} alt="" className="h-40 rounded border border-slate-200 object-contain" />
            <div className="flex-1 space-y-1 text-sm">
              <div className="text-base font-semibold text-slate-800">{done.file}</div>
              <div className="text-slate-600">{fmtBytes(done.bytes)} · {done.pages} page{done.pages === 1 ? "" : "s"}</div>
              {done.page_sizes?.[0] && (
                <div className="text-slate-500">Page size {done.page_sizes[0][0]} × {done.page_sizes[0][1]} pt</div>
              )}
              <div className="pt-3">
                <button className="btn btn-primary" onClick={() => onOpen(done, 2)}>Continue to conversion →</button>
              </div>
            </div>
          </div>
        )}
      </section>
      <aside className="card flex min-h-0 flex-col">
        <div className="border-b border-slate-200 px-4 py-2.5 text-sm font-semibold text-slate-700">Earlier documents</div>
        <div className="flex-1 divide-y divide-slate-100 overflow-auto">
          {projects.length === 0 && <div className="p-4 text-sm text-slate-400">None yet.</div>}
          {projects.map((p) => (
            <div key={p.id} className="flex items-center gap-3 px-4 py-2.5 hover:bg-slate-50">
              <button className="flex-1 text-left" onClick={() => onOpen(p)}>
                <div className="truncate text-sm font-medium text-slate-800">{p.file}</div>
                <div className="text-xs text-slate-500">
                  {p.pages} p · {fmtBytes(p.bytes)} · {p.converted ? `converted (${p.mode ?? "code"})` : "not converted"}
                </div>
              </button>
              <button className="btn btn-sm btn-danger" title="Delete"
                      onClick={async () => {
                        if (!confirm(`Delete ${p.file} and everything made from it?`)) return;
                        try { await api.deleteProject(p.id); refresh(); } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
                      }}>✕</button>
            </div>
          ))}
        </div>
      </aside>
    </div>
  );
}
