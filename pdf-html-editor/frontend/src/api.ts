export type Project = {
  id: string; name: string; file: string; bytes: number; pages: number; page_sizes: number[][];
  created: number; step: number; converted: boolean; mode?: string; has_document?: boolean; running?: string[];
};
export type Settings = { url: string; model: string; num_ctx: number; temperature: number };
export type Unit = {
  uid: string; page: number; sids: string[]; expect: number; status: string;
  reasons: string[]; notes: string[]; seconds: number; tokens: number; attempt: number | null;
};
export type JobEvent = { t: number; level: "info" | "warn" | "error" | "debug"; msg: string };
export type Proposal = {
  sid: string; instruction: string; before: string; html: string; ok: boolean;
  reasons: string[]; notes: string[]; applied: boolean;
};
export type Job = {
  id: string; pid: string; kind: "convert" | "agent"; params: Record<string, unknown>;
  state: "queued" | "running" | "done" | "failed" | "cancelled";
  created: number; started: number | null; finished: number | null;
  events: JobEvent[]; events_total: number; units: Unit[]; progress: { done: number; total: number };
  eta_seconds: number | null; rate: number; live: { uid?: string; tokens?: number; text?: string; since?: number };
  proposal: Proposal | null; doc_rev: number;
};
export type Attempt = {
  job: string; uid: string; kind: string; ok: boolean; reasons: string[]; notes: string[]; invented: string[];
  answer: string; html: string; seconds: number; output_tokens: number; prompt_tokens: number; done_reason: string;
};
export type Version = { n: number; note: string; time: number; bytes: number };
export type DocResponse = { html: string; version: number | null; sections: Record<string, { page: string; src: string }> };

async function call<T>(method: string, url: string, body?: unknown): Promise<T> {
  const r = await fetch(url, {
    method,
    headers: body === undefined ? undefined : { "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!r.ok) {
    let msg = `${r.status} ${r.statusText}`;
    try {
      const j = await r.json();
      msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail ?? j);
    } catch { /* not JSON */ }
    throw new Error(msg);
  }
  return r.json() as Promise<T>;
}

export const api = {
  projects: () => call<Project[]>("GET", "/api/projects"),
  project: (id: string) => call<Project>("GET", `/api/projects/${id}`),
  deleteProject: (id: string) => call("DELETE", `/api/projects/${id}`),
  settings: () => call<Settings>("GET", "/api/settings"),
  saveSettings: (s: Settings) => call<Settings>("PUT", "/api/settings", s),
  testSettings: (s: Settings) =>
    call<{ ok: boolean; models: string[]; error: string | null; seconds?: number }>("POST", "/api/settings/test", s),
  startConvert: (id: string, mode: string, pages?: number[]) =>
    call<Job>("POST", `/api/projects/${id}/jobs`, { kind: "convert", mode, pages: pages?.length ? pages : null }),
  startAgent: (id: string, sid: string, instruction: string) =>
    call<Job>("POST", `/api/projects/${id}/jobs`, { kind: "agent", sid, instruction }),
  jobs: (id: string) => call<Job[]>("GET", `/api/projects/${id}/jobs`),
  job: (jobId: string) => call<Job>("GET", `/api/jobs/${jobId}`),
  cancel: (jobId: string) => call<Job>("POST", `/api/jobs/${jobId}/cancel`),
  applyUnit: (jobId: string, uid: string) => call("POST", `/api/jobs/${jobId}/units/${encodeURIComponent(uid)}/apply`),
  applyProposal: (jobId: string) => call("POST", `/api/jobs/${jobId}/proposal/apply`),
  revert: (id: string, uid: string) => call("POST", `/api/projects/${id}/units/${encodeURIComponent(uid)}/revert`),
  attempts: (id: string) => call<Attempt[]>("GET", `/api/projects/${id}/attempts`),
  document: (id: string) => call<DocResponse>("GET", `/api/projects/${id}/document`),
  saveDocument: (id: string, html: string, note = "edited") =>
    call<{ version: number | null; removed: string[] }>("PUT", `/api/projects/${id}/document`, { html, note }),
  versions: (id: string) => call<Version[]>("GET", `/api/projects/${id}/versions`),
  version: (id: string, n: number) => call<{ n: number; html: string }>("GET", `/api/projects/${id}/versions/${n}`),
  restore: (id: string, n: number) => call("POST", `/api/projects/${id}/versions/${n}/restore`),
  exportPdf: (id: string) =>
    call<{ file: string; pages: number; seconds: number; warnings: string[] }>("POST", `/api/projects/${id}/export/pdf`),
};

export const pageUrl = (id: string, n: number) => `/api/projects/${id}/pages/${n}.png`;
export const filesBase = (id: string) => `/api/projects/${id}/files/`;
export const exportUrl = (id: string, name: string) => `/api/projects/${id}/exports/${encodeURIComponent(name)}`;

/** Upload with progress (fetch cannot report upload progress). */
export function upload(file: File, onProgress: (f: number) => void): Promise<Project> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/projects");
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total);
    xhr.onload = () => {
      let body: { detail?: string } & Partial<Project> = {};
      try { body = JSON.parse(xhr.responseText); } catch { /* ignore */ }
      if (xhr.status >= 200 && xhr.status < 300) resolve(body as Project);
      else reject(new Error(body.detail || `${xhr.status} ${xhr.statusText}`));
    };
    xhr.onerror = () => reject(new Error("the server could not be reached"));
    const fd = new FormData();
    fd.append("file", file);
    xhr.send(fd);
  });
}

export const fmtBytes = (n: number) =>
  n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`;
export const fmtSecs = (s: number | null | undefined) =>
  s == null ? "" : s < 60 ? `${Math.round(s)} s` : `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`;

/** Put a <base> into the document so its relative assets/ URLs load inside an iframe srcdoc. */
export function withBase(html: string, base: string): string {
  const tag = `<base href="${base}" data-editor-base>`;
  return /<head[^>]*>/i.test(html) ? html.replace(/<head([^>]*)>/i, `<head$1>${tag}`) : tag + html;
}

/** Scale the document so the widest page fits the iframe (editor-only <style>, never saved). */
export function fitZoom(frame: HTMLIFrameElement | null) {
  const doc = frame?.contentDocument;
  if (!frame || !doc?.documentElement) return;
  let st = doc.getElementById("editor-zoom");
  if (!st) { st = doc.createElement("style"); st.id = "editor-zoom"; doc.head?.appendChild(st); }
  st.textContent = "";
  const pages = Array.from(doc.querySelectorAll<HTMLElement>("section.page"));
  const widest = Math.max(0, ...pages.map((p) => p.offsetWidth));
  if (!widest) return;
  const z = Math.min(1.5, (frame.clientWidth - 40) / widest);
  st.textContent = `html { zoom: ${z.toFixed(3)}; }`;
}