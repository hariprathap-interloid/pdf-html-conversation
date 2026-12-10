"""Projects on disk. Each kind of thing is kept apart (the spec's architecture):

workspace/<id>/
  project.json        name, file, size, pages, created, step reached, model settings
  original.pdf        the upload -- never modified
  extracted.json      what was read from the PDF (layout blocks, fonts, colours, warnings)
  pages/<n>.png       the original pages for side-by-side review
  files/              everything the HTML may load (served at /api/projects/<id>/files/)
    document.html     THE editable document (master)
    assets/crops/     pictures cut from the original      assets/fonts/  open fonts
  versions/<n>.html   saved versions of document.html (undo across sessions)
  attempts/<job>.json what the AI agent was asked and answered, with timings and checks
  exports/            PDFs (and later DOCX) made from the document
"""
from __future__ import annotations

import json
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium

PAGE_SCALE = 1.5
CROP_SCALE = 3.0
MAX_VERSIONS = 200
_ID = re.compile(r"^[a-f0-9]{32}$")


class ProjectError(ValueError):
    pass


class Store:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._locks: dict[str, threading.RLock] = {}

    def lock(self, pid: str) -> threading.RLock:
        return self._locks.setdefault(pid, threading.RLock())

    def dir(self, pid: str) -> Path:
        if not _ID.match(pid or ""):
            raise ProjectError("unknown project")
        d = self.root / pid
        if not (d / "project.json").is_file():
            raise ProjectError("unknown project")
        return d

    # ------------------------------------------------------------ project
    def create(self, raw: bytes, filename: str) -> dict:
        from engine.analyze import AnalyzeError, _open_checked

        pid = uuid.uuid4().hex
        d = self.root / pid
        d.mkdir(parents=True)
        try:
            (d / "original.pdf").write_bytes(raw)
            try:
                _open_checked(d / "original.pdf")
                pdf = pdfium.PdfDocument(str(d / "original.pdf"))
            except AnalyzeError:
                raise
            except Exception as e:  # noqa: BLE001
                raise AnalyzeError(f"the PDF could not be opened ({type(e).__name__})") from None
            try:
                n = len(pdf)
                if n == 0:
                    raise AnalyzeError("the PDF has no pages")
                sizes = [list(map(lambda v: round(v, 1), pdf[i].get_size())) for i in range(min(n, 60))]
            finally:
                pdf.close()
            meta = {"id": pid, "name": Path(filename).stem[:80] or "document", "file": Path(filename).name[:120],
                    "bytes": len(raw), "pages": n, "page_sizes": sizes, "created": time.time(), "step": 1,
                    "converted": False}
            self._write_json(d / "project.json", meta)
            return meta
        except Exception:
            shutil.rmtree(d, ignore_errors=True)
            raise

    def list(self) -> list[dict]:
        out = []
        for d in self.root.iterdir():
            f = d / "project.json"
            if f.is_file():
                try:
                    out.append(json.loads(f.read_text(encoding="utf-8")))
                except ValueError:
                    continue
        return sorted(out, key=lambda p: -p.get("created", 0))

    def meta(self, pid: str) -> dict:
        return json.loads((self.dir(pid) / "project.json").read_text(encoding="utf-8"))

    def update_meta(self, pid: str, **kw) -> dict:
        with self.lock(pid):
            m = self.meta(pid)
            m.update(kw)
            self._write_json(self.dir(pid) / "project.json", m)
            return m

    def delete(self, pid: str) -> None:
        shutil.rmtree(self.dir(pid))

    def render_pages(self, pid: str) -> int:
        d = self.dir(pid)
        (d / "pages").mkdir(exist_ok=True)
        pdf = pdfium.PdfDocument(str(d / "original.pdf"))
        try:
            n = min(len(pdf), 60)
            for i in range(n):
                out = d / "pages" / f"{i + 1}.png"
                if not out.is_file():
                    pdf[i].render(scale=PAGE_SCALE).to_pil().convert("RGB").save(out, optimize=True)
            return n
        finally:
            pdf.close()

    def crop_src(self, pid: str, pdf: pdfium.PdfDocument):
        """crop_src(block) for the converters: cuts the block from the original page into files/assets/crops."""
        from .convert import crop_name

        crops = self.dir(pid) / "files" / "assets" / "crops"
        crops.mkdir(parents=True, exist_ok=True)

        def src(b: dict) -> str | None:
            name = crop_name(b)
            out = crops / name
            if not out.is_file():
                if not 1 <= b["page"] <= len(pdf):
                    return None
                page = pdf[b["page"] - 1]
                w, h = page.get_size()
                x0, y0, x1, y1 = max(0, b["bbox"][0]), max(0, b["bbox"][1]), min(w, b["bbox"][2]), min(h, b["bbox"][3])
                if x1 - x0 < 1 or y1 - y0 < 1:
                    return None
                img = page.render(scale=CROP_SCALE, crop=(x0, h - y1, w - x1, y0), fill_color=(255, 255, 255, 0)).to_pil()
                img.save(out, optimize=True)
            return f"assets/crops/{name}"

        return src

    # ------------------------------------------------------------ extracted info
    def save_extracted(self, pid: str, layout: dict) -> None:
        self._write_json(self.dir(pid) / "extracted.json", layout)

    def extracted(self, pid: str) -> dict | None:
        f = self.dir(pid) / "extracted.json"
        return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else None

    # ------------------------------------------------------------ the document
    def doc_path(self, pid: str) -> Path:
        return self.dir(pid) / "files" / "document.html"

    def document(self, pid: str) -> str | None:
        f = self.doc_path(pid)
        return f.read_text(encoding="utf-8") if f.is_file() else None

    def save_document(self, pid: str, html_text: str, *, version: bool = True, note: str = "") -> dict:
        from .sanitize import clean_document

        clean, removed = clean_document(html_text)
        with self.lock(pid):
            f = self.doc_path(pid)
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(clean, encoding="utf-8")
            n = None
            if version:
                n = self._add_version(pid, clean, note)
        return {"version": n, "removed": removed, "bytes": len(clean)}

    def _add_version(self, pid: str, text: str, note: str) -> int:
        vd = self.dir(pid) / "versions"
        vd.mkdir(exist_ok=True)
        index = vd / "index.json"
        items = json.loads(index.read_text(encoding="utf-8")) if index.is_file() else []
        if items and (vd / f"{items[-1]['n']}.html").is_file() and (vd / f"{items[-1]['n']}.html").read_text(encoding="utf-8") == text:
            return items[-1]["n"]
        n = (items[-1]["n"] + 1) if items else 1
        (vd / f"{n}.html").write_text(text, encoding="utf-8")
        items.append({"n": n, "note": note[:120], "time": time.time(), "bytes": len(text)})
        while len(items) > MAX_VERSIONS:
            old = items.pop(0)
            (vd / f"{old['n']}.html").unlink(missing_ok=True)
        self._write_json(index, items)
        return n

    def versions(self, pid: str) -> list[dict]:
        f = self.dir(pid) / "versions" / "index.json"
        return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else []

    def version(self, pid: str, n: int) -> str:
        f = self.dir(pid) / "versions" / f"{int(n)}.html"
        if not f.is_file():
            raise ProjectError("unknown version")
        return f.read_text(encoding="utf-8")

    # ------------------------------------------------------------ agent attempts
    def save_attempts(self, pid: str, job: str, attempts: list[dict]) -> None:
        d = self.dir(pid) / "attempts"
        d.mkdir(exist_ok=True)
        self._write_json(d / f"{job}.json", attempts)

    def attempts(self, pid: str) -> list[dict]:
        d = self.dir(pid) / "attempts"
        out = []
        if d.is_dir():
            for f in sorted(d.glob("*.json"), key=lambda f: f.stat().st_mtime):
                try:
                    out.extend(json.loads(f.read_text(encoding="utf-8")))
                except ValueError:
                    continue
        return out

    # ------------------------------------------------------------ small JSON records (sections, units, jobs)
    def save_json(self, pid: str, name: str, obj: Any) -> None:
        with self.lock(pid):
            self._write_json(self.dir(pid) / f"{name}.json", obj)

    def load_json(self, pid: str, name: str, default: Any = None) -> Any:
        f = self.dir(pid) / f"{name}.json"
        return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else default

    def file(self, pid: str, rel: str) -> Path:
        base = (self.dir(pid) / "files").resolve()
        f = (base / rel).resolve()
        if not f.is_relative_to(base) or not f.is_file():
            raise ProjectError("not found")
        return f

    @staticmethod
    def _write_json(path: Path, obj: Any) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(obj, indent=1, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
