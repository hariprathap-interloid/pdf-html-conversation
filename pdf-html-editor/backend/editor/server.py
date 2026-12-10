"""HTTP API for the PDF -> HTML editor (steps 1-3 of the wizard, plus PDF export of the edited document).

Run:  python -m editor            (from pdf-html-editor/backend; serves the built frontend too)
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import time
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import docops, ollama
from .jobs import Jobs
from .store import ProjectError, Store

HERE = Path(__file__).resolve().parent
APP_ROOT = HERE.parents[1]                                   # pdf-html-editor/
WORKSPACE = Path(os.environ.get("PDF_EDITOR_WORKSPACE", APP_ROOT / "workspace"))
FRONTEND = APP_ROOT / "frontend" / "dist"
MAX_UPLOAD = 50 * 1024 * 1024

store = Store(WORKSPACE)
_settings_file = WORKSPACE / "settings.json"


def load_settings() -> ollama.ModelSettings:
    s = ollama.ModelSettings()
    if _settings_file.is_file():
        try:
            for k, v in json.loads(_settings_file.read_text(encoding="utf-8")).items():
                if hasattr(s, k):
                    setattr(s, k, v)
        except ValueError:
            pass
    return s


jobs = Jobs(store, load_settings)
# Chrome (Playwright sync API) must stay on one thread
_render_pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="chrome")
_renderer = None

app = FastAPI(title="PDF to HTML editor")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.exception_handler(ProjectError)
async def _project_error(_: Request, e: ProjectError):
    return JSONResponse({"detail": str(e)}, status_code=404)


def _job(job_id: str):
    try:
        return jobs.get(job_id)
    except KeyError:
        raise HTTPException(404, "unknown job") from None


# ------------------------------------------------------------------ model settings
class SettingsIn(BaseModel):
    url: str = Field(min_length=8, max_length=200)
    model: str = Field(min_length=1, max_length=100)
    num_ctx: int = Field(default=ollama.CONTEXT, ge=2048, le=32768)
    temperature: float = Field(default=0.1, ge=0, le=1.5)


@app.get("/api/health")
def health():
    return {"ok": True, "workspace": str(WORKSPACE)}


@app.get("/api/settings")
def get_settings():
    return load_settings().__dict__


@app.put("/api/settings")
def put_settings(body: SettingsIn):
    if not body.url.startswith(("http://", "https://")):
        raise HTTPException(400, "the model address must start with http:// or https://")
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    _settings_file.write_text(json.dumps(body.model_dump(), indent=1), encoding="utf-8")
    return load_settings().__dict__


@app.post("/api/settings/test")
def test_settings(body: SettingsIn | None = None):
    s = ollama.ModelSettings(**body.model_dump()) if body else load_settings()
    t0 = time.time()
    try:
        models = ollama.list_models(s)
    except ollama.ModelError as e:
        return {"ok": False, "error": str(e), "models": []}
    return {"ok": s.model in models, "models": models, "seconds": round(time.time() - t0, 2),
            "error": None if s.model in models else f"{s.model} is not installed on that machine"}


# ------------------------------------------------------------------ projects (step 1)
@app.get("/api/projects")
def list_projects():
    return store.list()


@app.post("/api/projects")
async def upload(file: UploadFile = File(...)):
    name = file.filename or "document.pdf"
    if not name.lower().endswith(".pdf"):
        raise HTTPException(400, "only PDF files can be uploaded")
    raw = await file.read(MAX_UPLOAD + 1)
    if len(raw) > MAX_UPLOAD:
        raise HTTPException(413, f"the file is larger than {MAX_UPLOAD // (1024 * 1024)} MB")
    if not raw.startswith(b"%PDF"):
        raise HTTPException(400, "this file is not a PDF")
    from engine.analyze import AnalyzeError
    try:
        meta = store.create(raw, name)
    except AnalyzeError as e:
        raise HTTPException(400, str(e)) from None
    store.render_pages(meta["id"])
    return meta


@app.get("/api/projects/{pid}")
def project(pid: str):
    meta = store.meta(pid)
    meta["has_document"] = store.document(pid) is not None
    meta["running"] = [j.id for j in jobs.for_project(pid) if j.state in ("queued", "running")]
    return meta


@app.delete("/api/projects/{pid}")
def delete_project(pid: str):
    if any(j.state in ("queued", "running") for j in jobs.for_project(pid)):
        raise HTTPException(409, "a job is still running for this project")
    store.delete(pid)
    return {"ok": True}


@app.get("/api/projects/{pid}/original.pdf")
def original(pid: str):
    return FileResponse(store.dir(pid) / "original.pdf", media_type="application/pdf")


@app.get("/api/projects/{pid}/pages/{n}.png")
def page_png(pid: str, n: int):
    f = store.dir(pid) / "pages" / f"{n}.png"
    if not f.is_file():
        store.render_pages(pid)
    if not f.is_file():
        raise HTTPException(404, "no such page")
    return FileResponse(f, media_type="image/png", headers={"Cache-Control": "max-age=3600"})


@app.get("/api/projects/{pid}/extracted")
def extracted(pid: str):
    lay = store.extracted(pid)
    if lay is None:
        raise HTTPException(404, "not converted yet")
    return lay


@app.get("/api/projects/{pid}/files/{rel:path}")
def files(pid: str, rel: str):
    f = store.file(pid, rel)
    headers = {"Access-Control-Allow-Origin": "*", "Cache-Control": "no-store" if f.suffix == ".html" else "max-age=600"}
    return FileResponse(f, headers=headers)


# ------------------------------------------------------------------ the document (step 3)
class DocIn(BaseModel):
    html: str = Field(max_length=20_000_000)
    note: str = Field(default="", max_length=200)
    version: bool = True


@app.get("/api/projects/{pid}/document")
def get_document(pid: str):
    doc = store.document(pid)
    if doc is None:
        raise HTTPException(404, "not converted yet")
    vs = store.versions(pid)
    return {"html": doc, "version": vs[-1]["n"] if vs else None,
            "sections": {k: {"page": v["page"], "src": v["src"]} for k, v in docops.sections_of(doc).items()}}


@app.put("/api/projects/{pid}/document")
def put_document(pid: str, body: DocIn):
    if any(j.state == "running" and j.kind == "convert" for j in jobs.for_project(pid)):
        raise HTTPException(409, "a conversion is still writing this document; wait for it or cancel it")
    return store.save_document(pid, body.html, version=body.version, note=body.note or "edited")


@app.get("/api/projects/{pid}/versions")
def versions(pid: str):
    return store.versions(pid)


@app.get("/api/projects/{pid}/versions/{n}")
def version(pid: str, n: int):
    return {"n": n, "html": store.version(pid, n)}


@app.post("/api/projects/{pid}/versions/{n}/restore")
def restore(pid: str, n: int):
    return store.save_document(pid, store.version(pid, n), note=f"restored version {n}")


# ------------------------------------------------------------------ jobs: conversion + agent
class JobIn(BaseModel):
    kind: str = Field(pattern="^(convert|agent)$")
    mode: str = Field(default="code", pattern="^(code|ai-page|ai-sections)$")
    pages: list[int] | None = None
    sid: str | None = Field(default=None, max_length=40)
    instruction: str | None = Field(default=None, max_length=2000)


@app.post("/api/projects/{pid}/jobs")
def start_job(pid: str, body: JobIn):
    store.dir(pid)
    if body.kind == "convert":
        if any(j.state in ("queued", "running") and j.kind == "convert" for j in jobs.for_project(pid)):
            raise HTTPException(409, "a conversion is already running for this project")
        params = {"mode": body.mode, "pages": body.pages}
    else:
        if not body.sid or not (body.instruction or "").strip():
            raise HTTPException(400, "choose a part of the document and write what to change")
        params = {"sid": body.sid, "instruction": body.instruction}
    return jobs.submit(pid, body.kind, params).to_dict()


@app.get("/api/projects/{pid}/jobs")
def project_jobs(pid: str):
    store.dir(pid)
    return [j.to_dict() for j in jobs.for_project(pid)]


@app.get("/api/jobs/{job_id}")
def job(job_id: str, events_from: int = 0):
    return _job(job_id).to_dict(events_from=max(0, events_from))


@app.post("/api/jobs/{job_id}/cancel")
def cancel(job_id: str):
    _job(job_id)
    return jobs.cancel(job_id).to_dict()


@app.post("/api/jobs/{job_id}/units/{uid}/apply")
def apply_unit(job_id: str, uid: str):
    _job(job_id)
    try:
        return jobs.apply_attempt(job_id, uid)
    except KeyError:
        raise HTTPException(404, "unknown part") from None
    except ValueError as e:
        raise HTTPException(409, str(e)) from None


@app.post("/api/jobs/{job_id}/proposal/apply")
def apply_proposal(job_id: str):
    _job(job_id)
    try:
        return jobs.apply_proposal(job_id)
    except ValueError as e:
        raise HTTPException(409, str(e)) from None


@app.post("/api/projects/{pid}/units/{uid}/revert")
def revert(pid: str, uid: str):
    try:
        return jobs.revert_unit(pid, uid)
    except ValueError as e:
        raise HTTPException(409, str(e)) from None


@app.get("/api/projects/{pid}/attempts")
def attempts(pid: str):
    return store.attempts(pid)


# ------------------------------------------------------------------ export
def _export_pdf(pid: str) -> dict:
    global _renderer
    from engine.binder import bind
    from engine.render import ChromeRenderer

    doc = store.document(pid)
    if doc is None:
        raise ProjectError("not converted yet")
    bound = bind(doc, {})
    if _renderer is None:
        _renderer = ChromeRenderer()
    res = _renderer.render(bound.html, store.dir(pid) / "files" / "assets", bound.toc_targets)
    out = store.dir(pid) / "exports"
    out.mkdir(exist_ok=True)
    name = f"{store.meta(pid)['name']}-{time.strftime('%Y%m%d-%H%M%S')}.pdf"
    (out / name).write_bytes(res.pdf)
    return {"file": name, "pages": res.pages, "seconds": res.seconds, "warnings": bound.warnings[:20],
            "blocked": res.blocked_requests[:20]}


@app.post("/api/projects/{pid}/export/pdf")
def export_pdf(pid: str):
    store.dir(pid)
    return _render_pool.submit(_export_pdf, pid).result(timeout=300)


@app.get("/api/projects/{pid}/exports/{name}")
def export_file(pid: str, name: str):
    base = (store.dir(pid) / "exports").resolve()
    f = (base / name).resolve()
    if not f.is_relative_to(base) or not f.is_file():
        raise HTTPException(404, "not found")
    return FileResponse(f, filename=f.name)


# ------------------------------------------------------------------ the built frontend
if FRONTEND.is_dir():
    app.mount("/", StaticFiles(directory=FRONTEND, html=True), name="frontend")
else:
    @app.get("/")
    def no_frontend():
        return Response("The frontend is not built. Run: cd pdf-html-editor/frontend && npm install && npm run build",
                        media_type="text/plain")
