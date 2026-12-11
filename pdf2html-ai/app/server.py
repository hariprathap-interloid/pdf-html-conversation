"""Web API + static files. Run: python -m app.server  (http://127.0.0.1:8020)"""
from __future__ import annotations

import subprocess
import sys
import time

import httpx
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import pipeline
from .pipeline import PROJECTS, ROOT, Project

app = FastAPI(title="pdf2html-ai")
worker = pipeline.Worker()
PROJECTS.mkdir(exist_ok=True)


def _proj(pid: str) -> Project:
    try:
        return worker.project(pid)
    except KeyError:
        raise HTTPException(404, "project not found")


@app.get("/")
def index():
    return FileResponse(ROOT / "web" / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/api/settings")
def get_settings():
    return pipeline.load_settings()


@app.post("/api/settings")
def set_settings(body: dict):
    return pipeline.save_settings(body)


@app.get("/api/models")
def models():
    s = pipeline.load_settings()
    try:
        with httpx.Client(timeout=5) as c:
            tags = c.get(f"{s['ollama']}/api/tags").json().get("models", [])
            out = []
            for m in tags:
                caps = []
                try:
                    caps = c.post(f"{s['ollama']}/api/show", json={"model": m["name"]}).json().get("capabilities", [])
                except Exception:
                    pass
                out.append({"name": m["name"], "size_gb": round(m.get("size", 0) / 1e9, 1), "vision": "vision" in caps,
                            "thinking": "thinking" in caps})
        return {"ok": True, "models": out}
    except Exception as e:
        return {"ok": False, "error": f"Ollama not reachable at {s['ollama']}: {e}", "models": []}


@app.get("/api/projects")
def projects():
    return pipeline.list_projects()


@app.post("/api/projects")
async def upload(file: UploadFile = File(...)):
    data = await file.read()
    if not data.startswith(b"%PDF"):
        raise HTTPException(400, "This is not a PDF file")
    p = Project.create(file.filename or "upload.pdf", data)
    worker._projects[p.id] = p
    worker.submit("prepare", p.id)
    return {"id": p.id}


@app.post("/api/sample")
def sample():
    out = PROJECTS / "_samples" / f"inspection-{int(time.time())}.pdf"
    r = subprocess.run([sys.executable, "-m", "app.sample", str(out)], cwd=ROOT, capture_output=True, text=True)
    if r.returncode:
        raise HTTPException(500, f"Sample generation failed: {r.stderr[-800:]}")
    p = Project.create("sample-inspection.pdf", out.read_bytes())
    p.log("upload", "Generated sample PDF (fictional inspection report)")
    worker._projects[p.id] = p
    worker.submit("prepare", p.id)
    return {"id": p.id}


@app.delete("/api/projects/{pid}")
def delete(pid: str):
    worker._projects.pop(pid, None)
    pipeline.delete_project(pid)
    return {"ok": True}


@app.get("/api/projects/{pid}")
def state(pid: str):
    p = _proj(pid)
    with p.lock:
        return p.state


@app.get("/api/projects/{pid}/live")
def live(pid: str, since: int = 0):
    p = _proj(pid)
    lv = worker.live
    mine = lv["project"] == pid
    return {
        "log": p.log_items[since:],
        "busy": bool(worker.pending) or lv["project"] is not None,
        "queue": list(worker.pending),
        "live": {"part": lv["part"], "phase": lv["phase"], "text": lv["text"],
                 "elapsed": round(time.time() - lv["started"], 1) if lv["started"] else 0} if mine else None,
    }


class ConvertBody(BaseModel):
    parts: list[str] | None = None   # None = every part not converted yet
    note: str | None = None


@app.post("/api/projects/{pid}/convert")
def convert(pid: str, body: ConvertBody):
    p = _proj(pid)
    ids = body.parts or [x["id"] for x in p.state["parts"]
                         if x["kind"] == "content" and x["status"] not in ("matches", "close", "different", "running")]
    for i in ids:
        part = p.part(i)
        part["status"] = "queued"
        worker.submit("part", pid, part_id=i, note=body.note)
    p.save()
    p.log("ai", f"Queued {len(ids)} part(s): {', '.join(ids)}" + (f" with note: {body.note}" if body.note else ""))
    return {"queued": ids}


class PickBody(BaseModel):
    attempt: int


@app.post("/api/projects/{pid}/parts/{part_id}/use")
def use_attempt(pid: str, part_id: str, body: PickBody):
    """Show another attempt of this part in the document."""
    p = _proj(pid)
    part = p.part(part_id)
    if not 0 <= body.attempt < len(part["attempts"]):
        raise HTTPException(400, "no such attempt")
    part["current"] = body.attempt
    p.save()
    worker._assemble(p)
    p.log("assemble", f"Part {part_id} now uses attempt {body.attempt + 1}", part=part_id)
    return {"ok": True}


@app.post("/api/cancel")
def cancel():
    worker.cancel()
    return {"ok": True}


@app.get("/api/projects/{pid}/download")
def download(pid: str):
    """document.html with its pictures inlined, so it is one self-contained file."""
    import base64
    import re
    p = _proj(pid)
    html = (p.dir / "document.html").read_text("utf-8")

    def inline(m):
        f = p.dir / "assets" / m.group(2)
        if not f.exists():
            return m.group(0)
        return f'{m.group(1)}data:image/png;base64,{base64.b64encode(f.read_bytes()).decode()}"'
    html = re.sub(r'(src=")assets/([^"]+)"', inline, html)
    out = p.dir / "exports"
    out.mkdir(exist_ok=True)
    name = p.state["name"].rsplit(".", 1)[0] + ".html"
    (out / name).write_text(html, "utf-8")
    return FileResponse(out / name, filename=name, media_type="text/html")


app.mount("/files", StaticFiles(directory=PROJECTS), name="files")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8020, log_level="warning")
