"""The conversion pipeline and its worker.

Every step writes to the project log, and the model's output is streamed into
`live`, so the web page can show exactly what is happening and where it fails.
"""
from __future__ import annotations

import json
import queue
import re
import shutil
import threading
import time
import traceback
import uuid
from pathlib import Path

from PIL import Image

from . import ai, checks, compare, pdf_input

ROOT = Path(__file__).resolve().parent.parent
PROJECTS = ROOT / "projects"
SETTINGS_FILE = ROOT / "settings.json"

DEFAULT_SETTINGS = {
    "ollama": "http://127.0.0.1:11434",
    "model": "qwen2.5vl:7b",
    "dpi": 144,
    "max_part_pt": 200,
    "min_part_pt": 40,
    "retries": 1,
    "num_predict": 1800,
    "ai_image_width": 896,   # px sent to the model; smaller = faster reading, less detail
}

STEPS = ["upload", "render", "text", "split", "ai", "check", "compare", "assemble"]


def load_settings() -> dict:
    s = dict(DEFAULT_SETTINGS)
    if SETTINGS_FILE.exists():
        s.update(json.loads(SETTINGS_FILE.read_text("utf-8")))
    return s


def save_settings(new: dict) -> dict:
    s = load_settings()
    s.update({k: v for k, v in new.items() if k in DEFAULT_SETTINGS})
    SETTINGS_FILE.write_text(json.dumps(s, indent=2), "utf-8")
    return s


class Project:
    def __init__(self, pid: str):
        self.id, self.dir = pid, PROJECTS / pid
        self.lock = threading.RLock()
        self.state = json.loads((self.dir / "state.json").read_text("utf-8"))
        # a job that was running when the server stopped will never finish: mark it
        for part in self.state.get("parts", []):
            if part["status"] in ("running", "queued"):
                part["status"] = "interrupted"
        logf = self.dir / "log.jsonl"
        self.log_items = [json.loads(l) for l in logf.read_text("utf-8").splitlines()] if logf.exists() else []

    @staticmethod
    def create(name: str, pdf_bytes: bytes) -> "Project":
        pid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        d = PROJECTS / pid
        d.mkdir(parents=True)
        (d / "original.pdf").write_bytes(pdf_bytes)
        state = {"id": pid, "name": name, "created": time.time(), "pages": [], "parts": [],
                 "steps": {s: {"status": "waiting", "note": ""} for s in STEPS}, "document": None}
        (d / "state.json").write_text(json.dumps(state), "utf-8")
        p = Project(pid)
        p.step("upload", "done", f"{name} ({len(pdf_bytes) // 1024} KB)")
        p.log("upload", f"PDF saved: {name}, {len(pdf_bytes)} bytes")
        return p

    def save(self):
        with self.lock:
            tmp = self.dir / "state.json.tmp"
            tmp.write_text(json.dumps(self.state), "utf-8")
            tmp.replace(self.dir / "state.json")

    def log(self, step: str, msg: str, level: str = "info", part: str | None = None):
        item = {"i": len(self.log_items), "t": time.time(), "step": step, "level": level, "msg": msg, "part": part}
        with self.lock:
            self.log_items.append(item)
            with open(self.dir / "log.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(item) + "\n")
        print(f"[{step}] {level.upper() if level != 'info' else ''} {part or ''} {msg}", flush=True)

    def step(self, name: str, status: str, note: str = ""):
        with self.lock:
            self.state["steps"][name] = {"status": status, "note": note}
            self.save()

    def part(self, part_id: str) -> dict:
        return next(p for p in self.state["parts"] if p["id"] == part_id)


def list_projects() -> list[dict]:
    out = []
    if PROJECTS.exists():
        for d in sorted(PROJECTS.iterdir(), reverse=True):
            f = d / "state.json"
            if f.exists():
                s = json.loads(f.read_text("utf-8"))
                out.append({"id": s["id"], "name": s["name"], "created": s["created"]})
    return out


class Worker:
    """One thread: the model serves one request at a time, and Chromium is thread-bound."""

    def __init__(self):
        self.q: queue.Queue = queue.Queue()
        self.cancel_flag = threading.Event()
        self.live = {"project": None, "part": None, "text": "", "started": None, "phase": "idle"}
        self.pending: list[str] = []
        self._projects: dict[str, Project] = {}
        self._renderer = None
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    # ---- public -------------------------------------------------------
    def project(self, pid: str) -> Project:
        if pid not in self._projects:
            if not (PROJECTS / pid / "state.json").exists():
                raise KeyError(pid)
            self._projects[pid] = Project(pid)
        return self._projects[pid]

    def submit(self, kind: str, pid: str, **kw):
        label = f"{kind} {kw.get('part_id') or ''}".strip()
        self.pending.append(label)
        self.q.put((kind, pid, kw, label))

    def cancel(self):
        self.cancel_flag.set()
        while not self.q.empty():
            try:
                _, pid, kw, label = self.q.get_nowait()
                self.pending.remove(label)
                if kw.get("part_id"):
                    p = self.project(pid)
                    p.part(kw["part_id"])["status"] = "cancelled"
                    p.save()
            except (queue.Empty, ValueError):
                break

    def submit_sync(self, kind: str, pid: str, **kw):
        """For the command line: run on the calling thread."""
        self._do(kind, pid, kw)

    # ---- worker -------------------------------------------------------
    def _run(self):
        while True:
            kind, pid, kw, label = self.q.get()
            self.cancel_flag.clear()
            try:
                self._do(kind, pid, kw)
            except Exception as e:  # never kill the worker
                try:
                    self.project(pid).log("worker", f"{type(e).__name__}: {e}\n{traceback.format_exc()}", "error")
                except Exception:
                    traceback.print_exc()
            finally:
                if label in self.pending:
                    self.pending.remove(label)
                self.live.update(project=None, part=None, phase="idle")

    def _do(self, kind, pid, kw):
        p = self.project(pid)
        if kind == "prepare":
            self._prepare(p)
        elif kind == "part":
            self._convert_part(p, kw["part_id"], kw.get("note"))
            self._assemble(p)

    def renderer(self, dpi: int):
        if self._renderer is None:
            self._renderer = compare.Renderer(dpi)
        return self._renderer

    # ---- steps --------------------------------------------------------
    def _prepare(self, p: Project):
        s = load_settings()
        dpi = s["dpi"]
        pdf = p.dir / "original.pdf"
        self.live.update(project=p.id, part=None, phase="preparing")
        try:
            p.step("render", "running")
            pages = pdf_input.render_pages(pdf, p.dir / "pages", dpi, lambda m: p.log("render", m))
            p.step("render", "done", f"{len(pages)} page(s)")

            p.step("text", "running")
            pdf_input.read_text_and_pictures(pdf, pages, p.dir, dpi, lambda m: p.log("text", m))
            nlines = sum(len(pg.lines) for pg in pages)
            if nlines == 0:
                p.log("text", "No text layer found. This looks like a scanned PDF, which is out of scope.", "warn")
            p.step("text", "done", f"{nlines} lines, {sum(len(pg.pictures) for pg in pages)} pictures")

            p.step("split", "running")
            parts = []
            for pg in pages:
                parts += pdf_input.split_page(pg, p.dir, dpi, s["max_part_pt"], s["min_part_pt"],
                                              lambda m: p.log("split", m))
            for part in parts:
                if part["kind"] == "blank":
                    part["status"] = "blank"
            # the page margin is the same for the whole page: the smallest one found on it
            for pg in pages:
                mine = [x for x in parts if x["page"] == pg.n and x["kind"] == "content"]
                if mine:
                    ml = min(x["margin_left"] for x in mine)
                    mr = min(x["margin_right"] for x in mine)
                    for x in mine:
                        x["margin_left"], x["margin_right"] = ml, mr
                    p.log("split", f"Page {pg.n}: white page margin {ml:g}pt left, {mr:g}pt right (sent to the AI as a hint)")
            with p.lock:
                p.state["pages"] = [{"n": pg.n, "w": pg.w, "h": pg.h, "image": pg.image} for pg in pages]
                p.state["parts"] = parts
                p.save()
            n_ai = sum(x["kind"] == "content" for x in parts)
            p.step("split", "done", f"{len(parts)} parts, {n_ai} for the AI")
            self._assemble(p)
        except Exception as e:
            p.log("prepare", f"{type(e).__name__}: {e}", "error")
            for st in ("render", "text", "split"):
                if p.state["steps"][st]["status"] == "running":
                    p.step(st, "failed", str(e))
            raise

    def _convert_part(self, p: Project, part_id: str, note: str | None):
        s = load_settings()
        part = p.part(part_id)
        if part["kind"] == "blank":
            return
        part["status"] = "running"
        p.save()
        p.step("ai", "running", f"part {part_id}")
        error = None
        try:
            for round_ in range(1 + s["retries"]):
                if self.cancel_flag.is_set():
                    raise ai.Cancelled()
                att = self._attempt(p, part, s, note, error)
                if att.get("error"):
                    break
                if att["checks"]["ok"]:
                    break
                if not att["html"] and att.get("thinking"):
                    # a retry would think again and fail the same way
                    p.log("ai", f"{s['model']} spent the whole output limit ({s['num_predict']} tokens) thinking "
                                f"and wrote no HTML. No retry. Use a model that answers directly, "
                                f"e.g. an '-instruct' version such as qwen3-vl:8b-instruct.", "error", part_id)
                    break
                error = "; ".join(att["checks"]["problems"])
                if round_ < s["retries"]:
                    p.log("check", f"Retrying because: {error}", "warn", part_id)
            # choose the attempt to show: the last one that passed the checks, else the last one
            good = [i for i, a in enumerate(part["attempts"]) if a.get("checks", {}).get("ok")]
            part["current"] = good[-1] if good else len(part["attempts"]) - 1
            cur = part["attempts"][part["current"]]
            if cur.get("error"):
                part["status"] = "error"
            elif not cur["checks"]["ok"]:
                part["status"] = "check-failed"
            else:
                part["status"] = cur.get("compare", {}).get("verdict", "done")
        except ai.Cancelled:
            part["status"] = "cancelled"
            p.log("ai", "Cancelled by the user", "warn", part_id)
        finally:
            p.save()
            busy = any(x["status"] == "running" for x in p.state["parts"])
            p.step("ai", "running" if busy else "done", "")

    def _attempt(self, p: Project, part: dict, s: dict, note, error) -> dict:
        pid = part["id"]
        n = len(part["attempts"]) + 1
        system, user = ai.build_messages(part, note, error)
        att = {"n": n, "model": s["model"], "note": note, "system": system, "user": user,
               "started": time.time(), "raw": "", "css": "", "html": ""}
        part["attempts"].append(att)
        p.save()
        p.log("ai", f"Attempt {n}: sending the part image ({part['height']:.0f}pt tall), "
                    f"{len(part['lines'])} text items and {len(part['pictures'])} picture(s) to {s['model']}",
              part=pid)
        self.live.update(project=p.id, part=pid, text="", started=time.time(), phase="waiting for the model")

        def on_token(t, is_thinking=False):
            phase = "thinking" if is_thinking else "writing"
            if self.live["phase"] != phase:
                if self.live["phase"] == "waiting for the model":
                    p.log("ai", f"The model started {phase} after {time.time() - att['started']:.0f}s "
                                f"(this time is spent reading the image and the prompt)", part=pid)
                elif phase == "writing" and self.live["text"]:
                    p.log("ai", f"Thinking finished after {time.time() - att['started']:.0f}s "
                                f"({len(self.live['text'])} chars); now writing the answer", part=pid)
                    self.live["text"] += "\n\n===== ANSWER =====\n"
                self.live["phase"] = phase
                if is_thinking and not self.live["text"]:
                    self.live["text"] = "===== THINKING (not part of the answer) =====\n"
            self.live["text"] += t

        try:
            res = ai.generate(s["ollama"], s["model"], p.dir / part["image"], system, user,
                              on_token, self.cancel_flag.is_set, s["num_predict"], s["ai_image_width"])
        except ai.Cancelled:
            att["raw"] = self.live["text"]
            att["error"] = "cancelled"
            raise
        except Exception as e:
            att["raw"] = self.live["text"]
            att["error"] = f"{type(e).__name__}: {e}"
            p.log("ai", f"Model call failed: {att['error']}", "error", pid)
            return att
        att.update(raw=res["raw"], thinking=res["thinking"], tokens=res["tokens"], seconds=res["seconds"],
                   read_seconds=res["read_seconds"], tok_per_s=res["tok_per_s"], truncated=res["truncated"])
        p.log("ai", f"Answer: {res['tokens']} tokens in {res['seconds']}s "
                    f"({res['tok_per_s']} tok/s, {res['read_seconds']}s reading the input)"
                    + (" - STOPPED: the model kept repeating itself" if res["stopped"] == "loop" else
                       " - CUT OFF at the output limit" if res["truncated"] else ""),
              "warn" if res["truncated"] else "info", pid)

        # parse + check
        self.live["phase"] = "checking"
        css, html = ai.parse_answer(res["raw"])
        att["css"], att["html"] = css, html
        p.step("check", "running", pid)
        c = checks.check(part, css, html, res["truncated"])
        att["checks"] = c
        if c["ok"]:
            p.log("check", f"Checks passed: all {len(part['lines'])} text items present, nothing invented, "
                           f"{len(css)} chars of CSS", part=pid)
        else:
            for pr in c["problems"]:
                p.log("check", pr, "warn", pid)
        p.step("check", "done")

        # render + compare (also for failed checks, so the user can see what the AI made)
        self.live["phase"] = "comparing"
        p.step("compare", "running", pid)
        try:
            att["compare"] = self._compare(p, part, att, s)
            cmp_ = att["compare"]
            p.log("compare", f"Rendered and compared: {cmp_['verdict']} "
                             f"(layout difference {cmp_['layout']:.3f}, ink only on one side {cmp_['ink_off']:.0%})",
                  "info" if cmp_["verdict"] != "different" else "warn", pid)
        except Exception as e:
            att["compare"] = {"error": str(e)}
            p.log("compare", f"Rendering failed: {e}", "error", pid)
        p.step("compare", "done")
        p.save()
        return att

    def _compare(self, p: Project, part: dict, att: dict, s: dict) -> dict:
        r = self.renderer(s["dpi"])
        work = p.dir / "work"
        work.mkdir(exist_ok=True)
        tag = f"{part['id']}_a{att['n']}"
        doc = work / f"{tag}.html"
        doc.write_text(compare.PART_DOC.format(
            base=(p.dir / "assets").resolve().as_uri() + "/", w=part["width"], h=part["height"], pad=part_padding(part),
            css=ai.scope_css(att["css"], "#part"), html=att["html"]), "utf-8")
        shot = work / f"{tag}.render.png"
        html_img = r.render(doc, part["width"], part["height"], shot)
        pdf_img = Image.open(p.dir / part["image"]).convert("RGB")
        scores = compare.compare(pdf_img, html_img, work / f"{tag}.overlay.png")
        scores["verdict"] = compare.verdict(scores)
        scores["render"] = f"work/{tag}.render.png"
        scores["overlay"] = f"work/{tag}.overlay.png"
        return scores

    def _assemble(self, p: Project):
        p.step("assemble", "running")
        css_all, pages_html = [], []
        done = 0
        for pg in p.state["pages"]:
            body = []
            for part in [x for x in p.state["parts"] if x["page"] == pg["n"]]:
                sid = f"part-{part['id']}"
                inner = ""
                if part["current"] is not None:
                    a = part["attempts"][part["current"]]
                    if a.get("html"):
                        css_all.append(f"/* {part['id']} attempt {a['n']} */\n" + ai.scope_css(a["css"], f"#{sid}"))
                        inner = re.sub(r'(<img[^>]*?src=")(?!assets/|data:)([^"]+)"', r'\1assets/\2"', a["html"])
                        done += 1
                if not inner and part["kind"] == "content":
                    inner = f'<div class="todo">part {part["id"]}: not converted yet</div>'
                body.append(f'<div class="part" id="{sid}" data-part="{part["id"]}" '
                            f'style="height:{part["height"]}pt;padding:{part_padding(part)}">{inner}</div>')
            pages_html.append(f'<section class="page" data-page="{pg["n"]}" '
                              f'style="width:{pg["w"]}pt;height:{pg["h"]}pt">{"".join(body)}</section>')
        first = p.state["pages"][0] if p.state["pages"] else {"w": 595, "h": 842}
        doc = f"""<!doctype html><html><head><meta charset="utf-8"><title>{p.state['name']}</title><style>
@page{{size:{first['w']}pt {first['h']}pt;margin:0}}
html,body{{margin:0;padding:0}}
body{{background:#e5e7eb;font-family:Arial,Helvetica,sans-serif}}
.page{{background:#fff;margin:16px auto;overflow:hidden;box-shadow:0 1px 4px rgba(0,0,0,.2)}}
.part{{position:relative;overflow:hidden}}
.part *{{box-sizing:border-box}}
.todo{{height:100%;box-sizing:border-box;border:1px dashed #f59e0b;color:#b45309;font:9pt sans-serif;padding:4pt}}
@media print{{body{{background:none}}.page{{margin:0;box-shadow:none;break-after:page}}}}
{chr(10).join(css_all)}
</style></head><body>{"".join(pages_html)}</body></html>"""
        (p.dir / "document.html").write_text(doc, "utf-8")
        total = sum(x["kind"] == "content" for x in p.state["parts"])
        p.state["document"] = {"converted": done, "total": total, "updated": time.time()}
        p.step("assemble", "done", f"{done} of {total} parts converted")
        p.log("assemble", f"document.html written: {done} of {total} parts converted")


def part_padding(part: dict) -> str:
    """The white page margins around a part, applied by code (the model only writes what is inside)."""
    if "margin_left" not in part:
        return "0"
    return (f"{part.get('margin_top', 0)}pt {part['margin_right']}pt "
            f"{part.get('margin_bottom', 0)}pt {part['margin_left']}pt")


def delete_project(pid: str):
    shutil.rmtree(PROJECTS / pid, ignore_errors=True)
