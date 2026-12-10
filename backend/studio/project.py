"""Editor projects on disk: one folder per uploaded PDF.

workspace/<id>/
  original.pdf        the upload
  project.json        {id, name, created, file, pages}
  layout.json         the editor's model (autolayout first, then the user's edits)
  data.json           sample data for preview (optional)
  pages/<n>.png       the original pages, rendered at PAGE_SCALE (overlays share the layout's pt space)
  build/              the generated template: template.html + assets/{fonts,crops}
  preview/            preview.pdf + <n>.png

save_template() copies build/ to templates/<slug>/ with layout.json, sample.json and the source PDF,
so the saved folder renders with the CLI (python -m studio render templates/<slug>) and can be
reopened in the editor.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium

from . import codegen
from .analyze import AnalyzeError
from .autolayout import auto_layout
from .pipeline import Template, generate
from .render import ChromeRenderer

PAGE_SCALE = 1.5       # original page PNGs: px per pt
PREVIEW_SCALE = 1.25   # preview PNGs
CROP_SCALE = 3.0       # static pictures cut from the original
MAX_PREVIEW_PAGES = 40
_ID = re.compile(r"^[a-f0-9]{32}$")
_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")


class ProjectError(ValueError):
    """A request about a project that can't be done (unknown id, bad name ...)."""


def slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")[:63]
    if not _SLUG.match(s or ""):
        raise ProjectError("name it with letters or digits")
    return s


class Store:
    def __init__(self, workspace: Path, templates: Path):
        self.root = Path(workspace)
        self.templates = Path(templates)
        self.root.mkdir(parents=True, exist_ok=True)
        self.templates.mkdir(parents=True, exist_ok=True)
        self._locks: dict[str, threading.Lock] = {}

    # ------------------------------------------------------------ basics
    def dir(self, pid: str) -> Path:
        if not _ID.match(pid or ""):
            raise ProjectError("unknown project")
        d = self.root / pid
        if not (d / "project.json").is_file():
            raise ProjectError("unknown project")
        return d

    def lock(self, pid: str) -> threading.Lock:
        return self._locks.setdefault(pid, threading.Lock())

    def list(self) -> list[dict]:
        out = []
        for d in self.root.iterdir():
            f = d / "project.json"
            if f.is_file():
                try:
                    out.append(json.loads(f.read_text(encoding="utf-8")))
                except (OSError, ValueError):
                    continue
        return sorted(out, key=lambda p: -p.get("created", 0))

    def meta(self, pid: str) -> dict:
        return json.loads((self.dir(pid) / "project.json").read_text(encoding="utf-8"))

    def layout(self, pid: str) -> dict:
        return json.loads((self.dir(pid) / "layout.json").read_text(encoding="utf-8"))

    def data(self, pid: str) -> Any:
        f = self.dir(pid) / "data.json"
        return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else None

    # ------------------------------------------------------------ create
    def create(self, pdf_bytes: bytes, filename: str, data: Any = None, layout: dict | None = None,
               name: str | None = None) -> dict:
        pid = uuid.uuid4().hex
        d = self.root / pid
        d.mkdir(parents=True)
        try:
            (d / "original.pdf").write_bytes(pdf_bytes)
            lay = layout or auto_layout(d / "original.pdf")
            codegen.normalize(lay)
            n = self._render_pages(d)
            if n != len(lay["pages"]) and not layout:
                lay["pages"] = lay["pages"][:n]
            (d / "layout.json").write_text(json.dumps(lay, indent=1), encoding="utf-8")
            if data is not None:
                (d / "data.json").write_text(json.dumps(data, indent=1), encoding="utf-8")
            meta = {"id": pid, "name": (name or Path(filename).stem or "document")[:80],
                    "file": Path(filename).name[:120], "created": time.time(), "pages": len(lay["pages"]),
                    "warnings": lay.get("warnings", [])}
            (d / "project.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
            return meta
        except Exception:
            shutil.rmtree(d, ignore_errors=True)
            raise

    def create_from_template(self, slug: str) -> dict:
        tdir = self._template_dir(slug)
        src = tdir / "source" / "original.pdf"
        lay = tdir / "layout.json"
        if not src.is_file() or not lay.is_file():
            raise ProjectError("this template was not made in the editor (no layout.json / source PDF)")
        data = json.loads((tdir / "sample.json").read_text(encoding="utf-8")) if (tdir / "sample.json").is_file() else None
        return self.create(src.read_bytes(), src.name, data=data, name=slug,
                           layout=json.loads(lay.read_text(encoding="utf-8")))

    def delete(self, pid: str) -> None:
        shutil.rmtree(self.dir(pid))

    def _render_pages(self, d: Path) -> int:
        (d / "pages").mkdir(exist_ok=True)
        pdf = pdfium.PdfDocument(str(d / "original.pdf"))
        try:
            n = min(len(pdf), 60)
            for i in range(n):
                img = pdf[i].render(scale=PAGE_SCALE).to_pil().convert("RGB")
                img.save(d / "pages" / f"{i + 1}.png", optimize=True)
            return n
        finally:
            pdf.close()

    # ------------------------------------------------------------ edit
    def save_layout(self, pid: str, layout: dict) -> dict:
        codegen.normalize(layout)
        (self.dir(pid) / "layout.json").write_text(json.dumps(layout, indent=1), encoding="utf-8")
        return layout

    def save_data(self, pid: str, data: Any) -> None:
        (self.dir(pid) / "data.json").write_text(json.dumps(data, indent=1), encoding="utf-8")

    def relayout(self, pid: str) -> dict:
        lay = auto_layout(self.dir(pid) / "original.pdf")
        return self.save_layout(pid, lay)

    # ------------------------------------------------------------ build
    def build(self, pid: str, layout: dict | None = None) -> tuple[Path, list[str]]:
        """layout -> build/template.html + assets. Returns (build dir, codegen warnings)."""
        d = self.dir(pid)
        layout = layout if layout is not None else self.layout(pid)
        build = d / "build"
        crops_dir = build / "assets" / "crops"
        crops_dir.mkdir(parents=True, exist_ok=True)
        (build / "assets" / "fonts").mkdir(parents=True, exist_ok=True)
        pdf = pdfium.PdfDocument(str(d / "original.pdf"))
        used = set()
        try:
            def crop_src(b: dict) -> str | None:
                key = hashlib.sha1(json.dumps([b["page"], [round(v, 1) for v in b["bbox"]]]).encode()).hexdigest()[:16]
                name = f"{b['id']}-{key}.png"
                used.add(name)
                out = crops_dir / name
                if not out.is_file():
                    if not (1 <= b["page"] <= len(pdf)):
                        return None
                    page = pdf[b["page"] - 1]
                    x0, y0, x1, y1 = b["bbox"]
                    w, h = page.get_size()
                    x0, y0, x1, y1 = max(0, x0), max(0, y0), min(w, x1), min(h, y1)
                    if x1 - x0 < 1 or y1 - y0 < 1:
                        return None
                    # transparent background: overlapping pictures must not hide each other
                    img = page.render(scale=CROP_SCALE, crop=(x0, h - y1, w - x1, y0),
                                      fill_color=(255, 255, 255, 0)).to_pil()
                    img.save(out, optimize=True)
                return f"assets/crops/{name}"

            res = codegen.to_html(layout, crop_src)
        finally:
            pdf.close()
        for f in crops_dir.iterdir():  # crops of deleted/moved blocks
            if f.name not in used:
                f.unlink(missing_ok=True)
        for f in res.fonts:
            target = build / "assets" / "fonts" / f.name
            if not target.is_file():
                shutil.copyfile(f, target)
        (build / "template.html").write_text(res.html, encoding="utf-8")
        return build, res.warnings

    def preview(self, pid: str, renderer: ChromeRenderer, layout: dict | None = None, data: Any = None) -> dict:
        d = self.dir(pid)
        with self.lock(pid):
            if layout is not None:
                self.save_layout(pid, layout)
            if data is None:
                data = self.data(pid)
            t0 = time.perf_counter()
            build, cg_warnings = self.build(pid)
            result = generate(Template.load(build), data if data is not None else {}, renderer=renderer)
            pv = d / "preview"
            if pv.exists():
                shutil.rmtree(pv)
            pv.mkdir()
            (pv / "preview.pdf").write_bytes(result.render.pdf)
            pdf = pdfium.PdfDocument(result.render.pdf)
            try:
                n = len(pdf)
                for i in range(min(n, MAX_PREVIEW_PAGES)):
                    pdf[i].render(scale=PREVIEW_SCALE).to_pil().convert("RGB").save(pv / f"{i + 1}.png", optimize=True)
            finally:
                pdf.close()
            stamp = int(time.time() * 1000)
            return {
                "pages": n, "shown": min(n, MAX_PREVIEW_PAGES), "stamp": stamp,
                "seconds": round(time.perf_counter() - t0, 2),
                "layout_warnings": cg_warnings,
                "warnings": [w.__dict__ if hasattr(w, "__dict__") else dict(w) for w in result.warnings][:200],
            }

    # ------------------------------------------------------------ templates
    def _template_dir(self, slug: str) -> Path:
        slug = slugify(slug)
        d = (self.templates / slug).resolve()
        if not d.is_relative_to(self.templates.resolve()) or d == self.templates.resolve():
            raise ProjectError("bad template name")
        return d

    def list_templates(self) -> list[dict]:
        out = []
        for d in sorted(self.templates.iterdir()):
            if (d / "template.html").is_file():
                meta = {}
                if (d / "template.json").is_file():
                    try:
                        meta = json.loads((d / "template.json").read_text(encoding="utf-8"))
                    except ValueError:
                        meta = {}
                out.append({"slug": d.name, "name": meta.get("name", d.name), "version": meta.get("version"),
                            "editable": (d / "layout.json").is_file()})
        return out

    def save_template(self, pid: str, name: str, overwrite: bool = False) -> dict:
        d = self.dir(pid)
        target = self._template_dir(name)
        with self.lock(pid):
            build, warnings = self.build(pid)
        if target.exists() and not overwrite:
            raise ProjectError(f"a template named {target.name!r} already exists")
        version = 1
        if (target / "template.json").is_file():
            try:
                version = int(json.loads((target / "template.json").read_text(encoding="utf-8")).get("version") or 0) + 1
            except (ValueError, TypeError):
                version = 1
        tmp = target.with_name(target.name + ".saving")
        if tmp.exists():
            shutil.rmtree(tmp)
        shutil.copytree(build, tmp)
        shutil.copyfile(d / "layout.json", tmp / "layout.json")
        (tmp / "source").mkdir()
        shutil.copyfile(d / "original.pdf", tmp / "source" / "original.pdf")
        if (d / "data.json").is_file():
            shutil.copyfile(d / "data.json", tmp / "sample.json")
        meta = self.meta(pid)
        (tmp / "template.json").write_text(json.dumps({
            "name": name, "version": version, "source": meta.get("file"), "made_with": "editor",
            "saved": time.strftime("%Y-%m-%dT%H:%M:%S")}, indent=1), encoding="utf-8")
        if target.exists():
            shutil.rmtree(target)
        tmp.rename(target)
        return {"slug": target.name, "path": str(target), "version": version, "warnings": warnings}


__all__ = ["Store", "ProjectError", "AnalyzeError", "slugify", "PAGE_SCALE", "PREVIEW_SCALE"]
