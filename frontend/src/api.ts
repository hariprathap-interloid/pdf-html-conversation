import type { Layout, PreviewResult, Project, ProjectMeta, TemplateInfo, Column } from "./types";

async function call<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init);
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      if (body?.detail) msg = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      /* not JSON */
    }
    throw new Error(msg);
  }
  return res.json() as Promise<T>;
}

const json = (method: string, body: unknown): RequestInit => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export const api = {
  projects: () => call<ProjectMeta[]>("/api/projects"),
  templates: () => call<TemplateInfo[]>("/api/templates"),
  create: (pdf: File, data?: File | null, name?: string) => {
    const fd = new FormData();
    fd.append("pdf", pdf);
    if (data) fd.append("data", data);
    if (name) fd.append("name", name);
    return call<ProjectMeta>("/api/projects", { method: "POST", body: fd });
  },
  fromTemplate: (slug: string) => call<ProjectMeta>(`/api/projects/from-template/${encodeURIComponent(slug)}`, { method: "POST" }),
  remove: (id: string) => call<{ ok: boolean }>(`/api/projects/${id}`, { method: "DELETE" }),
  get: (id: string) => call<Project>(`/api/projects/${id}`),
  saveLayout: (id: string, layout: Layout) => call<Layout>(`/api/projects/${id}/layout`, json("PUT", layout)),
  relayout: (id: string) => call<Layout>(`/api/projects/${id}/relayout`, { method: "POST" }),
  saveData: (id: string, data: unknown) => call<{ ok: boolean }>(`/api/projects/${id}/data`, json("PUT", data)),
  preview: (id: string, layout: Layout) => call<PreviewResult>(`/api/projects/${id}/preview`, json("POST", { layout })),
  suggestTable: (id: string, page: number, bbox: number[]) =>
    call<{ columns: Column[]; rows: number }>(`/api/projects/${id}/suggest-table`, json("POST", { page, bbox })),
  saveTemplate: (id: string, name: string, overwrite = false) =>
    call<{ slug: string; path: string; version: number; warnings: string[] }>(
      `/api/projects/${id}/save-template`, json("POST", { name, overwrite })),
  pageUrl: (id: string, n: number) => `/api/projects/${id}/pages/${n}.png`,
  previewUrl: (id: string, n: number, stamp: number) => `/api/projects/${id}/preview/${n}.png?t=${stamp}`,
  previewPdf: (id: string, stamp: number) => `/api/projects/${id}/preview.pdf?t=${stamp}`,
  templateHtml: (id: string) => `/api/projects/${id}/template.html`,
};
