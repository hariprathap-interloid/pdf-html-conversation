"""HTTP API for the template editor + the built frontend, on one port.

Run:  python -m uvicorn studio.server:app --port 8000      (with backend/ on PYTHONPATH)

Chrome (Playwright's sync API) must live on ONE thread and can't run inside the event loop, so every
render goes through a single worker thread that owns the renderer. Requests queue there, one at a
time, which is also what a print engine wants.
"""
from __future__ import annotations

import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from .analyze import AnalyzeError
from .binder import TemplateError
from .codegen import LayoutError
from .project import PAGE_SCALE, PREVIEW_SCALE, ProjectError, Store
from .render import ChromeRenderer, RenderError

ROOT = Path(__file__).resolve().parents[2]
WORKSPACE = Path(os.environ.get("STUDIO_WORKSPACE", ROOT / "workspace"))
TEMPLATES = Path(os.environ.get("STUDIO_TEMPLATES", ROOT / "templates"))
FRONTEND = Path(os.environ.get("STUDIO_FRONTEND", ROOT / "frontend" / "dist"))
MAX_PDF_BYTES = 60 * 1024 * 1024
MAX_JSON_BYTES = 20 * 1024 * 1024


class RenderWorker:
    """One thread owns Chromium; jobs run there in order."""

    def __init__(self):
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="chrome")
        self.renderer: ChromeRenderer | None = None
        self._lock = threading.Lock()

    def _ensure(self) -> ChromeRenderer:
        if self.renderer is None:
            self.renderer = ChromeRenderer().start()
        return self.renderer

    async def run(self, fn, *args, **kw):
        import asyncio

        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self.pool, lambda: fn(self._ensure(), *args, **kw))

    def close(self):
        def _close():
            if self.renderer is not None:
                self.renderer.close()
                self.renderer = None
        try:
            self.pool.submit(_close).result(timeout=30)
        finally:
            self.pool.shutdown(wait=False)


def create_app(workspace: Path = WORKSPACE, templates: Path = TEMPLATES, frontend: Path | None = FRONTEND) -> FastAPI:
    store = Store(workspace, templates)
    worker = RenderWorker()

    @asynccontextmanager
    async def lifespan(_app):
        yield
        worker.close()

    app = FastAPI(title="HTML Template Studio", lifespan=lifespan)
    app.state.store = store
    app.state.worker = worker

    def fail(e: Exception, status: int = 400):
        raise HTTPException(status, str(e)) from None

    # -------------------------------------------------------------- projects
    @app.get("/api/projects")
    def list_projects():
        return store.list()

    @app.post("/api/projects")
    async def create_project(pdf: UploadFile = File(...), data: UploadFile | None = File(None),
                             name: str | None = Form(None)):
        raw = await pdf.read(MAX_PDF_BYTES + 1)
        if len(raw) > MAX_PDF_BYTES:
            fail(ValueError("the PDF is larger than 60 MB"), 413)
        sample = None
        if data is not None and data.filename:
            sample = _read_json(await data.read(MAX_JSON_BYTES + 1))
        try:
            return await run_in_threadpool(store.create, raw, pdf.filename or "document.pdf", sample, None, name)
        except (AnalyzeError, LayoutError, ProjectError) as e:
            fail(e, 422)

    @app.post("/api/projects/from-template/{slug}")
    def project_from_template(slug: str):
        try:
            return store.create_from_template(slug)
        except (ProjectError, LayoutError, AnalyzeError) as e:
            fail(e)

    @app.get("/api/projects/{pid}")
    def get_project(pid: str):
        try:
            return {"meta": store.meta(pid), "layout": store.layout(pid), "data": store.data(pid),
                    "page_scale": PAGE_SCALE, "preview_scale": PREVIEW_SCALE}
        except ProjectError as e:
            fail(e, 404)

    @app.delete("/api/projects/{pid}")
    def delete_project(pid: str):
        try:
            store.delete(pid)
            return {"ok": True}
        except ProjectError as e:
            fail(e, 404)

    @app.get("/api/projects/{pid}/pages/{n}.png")
    def page_png(pid: str, n: int):
        return _file(store, pid, f"pages/{n}.png")

    @app.put("/api/projects/{pid}/layout")
    def put_layout(pid: str, layout: dict = Body(...)):
        try:
            return store.save_layout(pid, layout)
        except ProjectError as e:
            fail(e, 404)
        except LayoutError as e:
            fail(e, 422)

    @app.post("/api/projects/{pid}/relayout")
    def relayout(pid: str):
        try:
            return store.relayout(pid)
        except ProjectError as e:
            fail(e, 404)
        except AnalyzeError as e:
            fail(e, 422)

    @app.put("/api/projects/{pid}/data")
    def put_data(pid: str, data: Any = Body(...)):
        try:
            store.save_data(pid, data)
            return {"ok": True}
        except ProjectError as e:
            fail(e, 404)

    @app.post("/api/projects/{pid}/preview")
    async def preview(pid: str, body: dict = Body(default={})):
        try:
            store.dir(pid)
            layout = body.get("layout")
            data = body.get("data")
            return await worker.run(lambda r: store.preview(pid, r, layout=layout, data=data))
        except ProjectError as e:
            fail(e, 404)
        except (LayoutError, TemplateError) as e:
            fail(e, 422)
        except RenderError as e:
            fail(e, 500)

    @app.get("/api/projects/{pid}/preview/{n}.png")
    def preview_png(pid: str, n: int):
        return _file(store, pid, f"preview/{n}.png")

    @app.get("/api/projects/{pid}/preview.pdf")
    def preview_pdf(pid: str):
        return _file(store, pid, "preview/preview.pdf", media="application/pdf")

    @app.get("/api/projects/{pid}/template.html")
    def template_html(pid: str):
        return _file(store, pid, "build/template.html", media="text/plain; charset=utf-8")

    @app.post("/api/projects/{pid}/save-template")
    def save_template(pid: str, body: dict = Body(...)):
        try:
            return store.save_template(pid, str(body.get("name") or ""), bool(body.get("overwrite")))
        except ProjectError as e:
            fail(e, 409 if "already exists" in str(e) else 400)
        except LayoutError as e:
            fail(e, 422)

    @app.post("/api/projects/{pid}/suggest-table")
    def suggest(pid: str, body: dict = Body(...)):
        from .autolayout import suggest_table
        try:
            d = store.dir(pid)
            bb = [float(v) for v in body["bbox"]]
            return suggest_table(d / "original.pdf", int(body["page"]), bb)
        except ProjectError as e:
            fail(e, 404)
        except (KeyError, TypeError, ValueError):
            fail(ValueError("send page and bbox [x0, y0, x1, y1]"))

    @app.get("/api/templates")
    def templates_list():
        return store.list_templates()

    @app.get("/api/health")
    def health():
        return {"ok": True}

    if frontend and (frontend / "index.html").is_file():
        app.mount("/assets", StaticFiles(directory=frontend / "assets"), name="assets")

        @app.get("/{path:path}")
        def spa(path: str):
            f = (frontend / path).resolve()
            if path and f.is_file() and f.is_relative_to(frontend.resolve()):
                return FileResponse(f)
            return FileResponse(frontend / "index.html")
    return app


def _read_json(raw: bytes) -> Any:
    if len(raw) > MAX_JSON_BYTES:
        raise HTTPException(413, "the JSON file is larger than 20 MB")
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as e:
        raise HTTPException(422, f"the data file is not valid JSON ({e})") from None


def _file(store: Store, pid: str, rel: str, media: str | None = None):
    try:
        d = store.dir(pid)
    except ProjectError:
        raise HTTPException(404, "unknown project") from None
    f = (d / rel).resolve()
    if not f.is_file() or not f.is_relative_to(d.resolve()):
        raise HTTPException(404, "not found")
    return FileResponse(f, media_type=media, headers={"Cache-Control": "no-store"})


app = create_app()
