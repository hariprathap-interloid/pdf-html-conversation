import { useEffect, useState } from "react";
import { api } from "./api";
import type { ProjectMeta, TemplateInfo } from "./types";

export default function Home() {
  const [projects, setProjects] = useState<ProjectMeta[]>([]);
  const [templates, setTemplates] = useState<TemplateInfo[]>([]);
  const [pdf, setPdf] = useState<File | null>(null);
  const [data, setData] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const load = () => {
    api.projects().then(setProjects).catch((e) => setError(String(e.message || e)));
    api.templates().then(setTemplates).catch(() => undefined);
  };
  useEffect(load, []);

  const upload = async () => {
    if (!pdf) return;
    setBusy(true);
    setError("");
    try {
      const meta = await api.create(pdf, data);
      location.hash = `#/p/${meta.id}`;
    } catch (e) {
      setError(String((e as Error).message || e));
    } finally {
      setBusy(false);
    }
  };

  const openTemplate = async (slug: string) => {
    setBusy(true);
    try {
      const meta = await api.fromTemplate(slug);
      location.hash = `#/p/${meta.id}`;
    } catch (e) {
      setError(String((e as Error).message || e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="home">
      <header className="topbar">
        <span className="brand">Template Studio</span>
        <span className="muted">PDF → reusable HTML template</span>
      </header>
      <main className="home-main">
        <section className="card upload" data-testid="upload">
          <h2>New template from a PDF</h2>
          <p className="muted">
            Upload a sample document. The layout is read from the PDF (text, boxes, pictures, charts,
            header/footer, page numbers); then you confirm and map each part.
          </p>
          <label className="file">
            <span>PDF document</span>
            <input type="file" accept="application/pdf,.pdf" onChange={(e) => setPdf(e.target.files?.[0] ?? null)} />
          </label>
          <label className="file">
            <span>Sample data (JSON, optional)</span>
            <input type="file" accept="application/json,.json" onChange={(e) => setData(e.target.files?.[0] ?? null)} />
          </label>
          <button className="primary" disabled={!pdf || busy} onClick={upload}>
            {busy ? "Reading the PDF…" : "Create template"}
          </button>
          {error && <div className="error">{error}</div>}
        </section>

        <section className="card">
          <h2>Projects</h2>
          {projects.length === 0 && <p className="muted">None yet.</p>}
          <ul className="list">
            {projects.map((p) => (
              <li key={p.id}>
                <a href={`#/p/${p.id}`}>{p.name}</a>
                <span className="muted"> · {p.pages} page{p.pages === 1 ? "" : "s"} · {new Date(p.created * 1000).toLocaleString()}</span>
                <button className="link danger" onClick={async () => {
                  if (confirm(`Delete project "${p.name}"? Saved templates are kept.`)) { await api.remove(p.id); load(); }
                }}>delete</button>
              </li>
            ))}
          </ul>
        </section>

        <section className="card">
          <h2>Template library</h2>
          {templates.length === 0 && <p className="muted">No templates saved yet.</p>}
          <ul className="list">
            {templates.map((t) => (
              <li key={t.slug}>
                <b>{t.name}</b> <span className="muted">templates/{t.slug}{t.version ? ` · v${t.version}` : ""}</span>
                {t.editable
                  ? <button className="link" disabled={busy} onClick={() => openTemplate(t.slug)}>open in editor</button>
                  : <span className="muted"> · hand-written</span>}
              </li>
            ))}
          </ul>
        </section>
      </main>
    </div>
  );
}
