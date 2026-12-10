"""Background jobs the user watches: conversion (code / ai-page / ai-sections) and agent edits.

One worker thread runs every job in order -- the local model can serve one request at a time, so a
queue is honest about waiting instead of letting requests time out against each other.

A conversion always writes the code version first (seconds), so the user has a complete document
before the model starts. Each AI unit (a whole page, or one section) then replaces its code sections in
the saved document only if its answer passes every check; a failed answer is kept as an attempt the
user can inspect and still apply. Agent edits never apply themselves: they come back as a proposal.
"""
from __future__ import annotations

import queue
import re
import shutil
import threading
import time
import traceback
import uuid
from dataclasses import dataclass, field
from typing import Callable

import pypdfium2 as pdfium

from . import convert, docops
from .ollama import Cancelled, ModelError, ModelSettings, chat, estimate_tokens
from .store import Store

DEFAULT_RATE = 5.5          # output tokens per second before anything was measured (qwen3:8b on CPU)
PROMPT_RATE = 250.0         # prompt tokens per second (measured: ~6 s for a 1.5k-token prompt)
MIN_OUTPUT = 200            # an agent edit with less room than this cannot be answered usefully
_IMG_SRC_REF = re.compile(r'<img\b[^>]*?src="([^"]+)"[^>]*?data-ref="([^"]+)"', re.I)


@dataclass
class Unit:
    uid: str                 # data-sec of the AI version ("p2-all" for a whole page, else the section id)
    page: int
    sids: list[str]          # code sections it replaces
    expect: int = 0          # expected output tokens
    status: str = "pending"  # pending | running | ai | failed | skipped | cancelled
    reasons: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    seconds: float = 0.0
    tokens: int = 0
    attempt: int | None = None   # index into the job's attempts


@dataclass
class Job:
    id: str
    pid: str
    kind: str                # convert | agent
    params: dict
    state: str = "queued"    # queued | running | done | failed | cancelled
    created: float = field(default_factory=time.time)
    started: float | None = None
    finished: float | None = None
    events: list[dict] = field(default_factory=list)
    units: list[Unit] = field(default_factory=list)
    live: dict = field(default_factory=dict)
    attempts: list[dict] = field(default_factory=list)
    proposal: dict | None = None
    doc_rev: int = 0
    out_tokens: int = 0
    gen_seconds: float = 0.0
    cancel: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def log(self, msg: str, level: str = "info") -> None:
        with self.lock:
            self.events.append({"t": round(time.time(), 2), "level": level, "msg": msg})

    def rate(self) -> float:
        return self.out_tokens / self.gen_seconds if self.gen_seconds > 5 and self.out_tokens > 50 else DEFAULT_RATE

    def eta(self) -> float | None:
        if self.state not in ("queued", "running"):
            return None
        left = [u for u in self.units if u.status in ("pending", "running")]
        if not left:
            return 0.0
        run = next((u for u in left if u.status == "running"), None)
        spent = self.live.get("tokens", 0) if run else 0
        tokens = sum(u.expect for u in left) - min(spent, run.expect if run else 0)
        return round(tokens / self.rate() + 6 * len(left), 1)

    def to_dict(self, *, events_from: int = 0) -> dict:
        with self.lock:
            done = sum(1 for u in self.units if u.status not in ("pending", "running"))
            return {
                "id": self.id, "pid": self.pid, "kind": self.kind, "params": self.params, "state": self.state,
                "created": self.created, "started": self.started, "finished": self.finished,
                "events": self.events[events_from:], "events_total": len(self.events),
                "units": [u.__dict__ for u in self.units], "progress": {"done": done, "total": len(self.units)},
                "eta_seconds": self.eta(), "rate": round(self.rate(), 2), "live": dict(self.live),
                "proposal": self.proposal, "doc_rev": self.doc_rev,
            }


class Jobs:
    def __init__(self, store: Store, settings: Callable[[], ModelSettings]):
        self.store = store
        self.settings = settings
        self.jobs: dict[str, Job] = {}
        self.q: queue.Queue[Job] = queue.Queue()
        self._worker: threading.Thread | None = None
        self._guard = threading.Lock()

    # ------------------------------------------------------------ public
    def submit(self, pid: str, kind: str, params: dict) -> Job:
        if kind not in ("convert", "agent"):
            raise ValueError("unknown job kind")
        self.store.dir(pid)
        job = Job(uuid.uuid4().hex[:12], pid, kind, dict(params))
        ahead = sum(1 for j in self.jobs.values() if j.state in ("queued", "running"))
        job.log("queued" + (f" behind {ahead} other job(s)" if ahead else ""))
        self.jobs[job.id] = job
        self.q.put(job)
        with self._guard:
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._loop, name="model-jobs", daemon=True)
                self._worker.start()
        return job

    def get(self, job_id: str) -> Job:
        if job_id not in self.jobs:
            raise KeyError(job_id)
        return self.jobs[job_id]

    def for_project(self, pid: str) -> list[Job]:
        return sorted((j for j in self.jobs.values() if j.pid == pid), key=lambda j: j.created)

    def cancel(self, job_id: str) -> Job:
        job = self.get(job_id)
        job.cancel.set()
        if job.state == "queued":
            job.state = "cancelled"
            job.finished = time.time()
            job.log("cancelled before it started", "warn")
        return job

    # ------------------------------------------------------------ after a job: the user's decisions
    def apply_attempt(self, job_id: str, uid: str) -> dict:
        """Use a failed AI answer anyway (the user saw the reasons and decided)."""
        job = self.get(job_id)
        unit = next((u for u in job.units if u.uid == uid), None)
        if unit is None or unit.attempt is None:
            raise KeyError(uid)
        html_text = job.attempts[unit.attempt].get("html") or ""
        if not html_text.strip():
            raise ValueError("this attempt has no usable HTML")
        res = self._replace(job.pid, unit.sids + [unit.uid], unit.uid, html_text, f"AI (applied by user): {uid}")
        unit.status = "ai"
        return res

    def revert_unit(self, pid: str, uid: str) -> dict:
        """Put the code version back for a section or page the AI rewrote."""
        sections = self.store.load_json(pid, "sections", {})
        sids = self._sids_of(pid, uid, sections)
        body = "".join(docops.section_wrapper(s, sections[s]["html"], "code") for s in sids)
        res = self._replace(pid, [uid] + sids, None, body, f"code version: {uid}")
        for j in self.for_project(pid):
            for u in j.units:
                if u.uid == uid and u.status == "ai":
                    u.status = "reverted"
        return res

    def apply_proposal(self, job_id: str) -> dict:
        job = self.get(job_id)
        p = job.proposal
        if not p or not p.get("html", "").strip():
            raise ValueError("there is no proposal to apply")
        res = self._replace(job.pid, [p["sid"]], p["sid"], p["html"], f"agent: {p['instruction'][:80]}")
        p["applied"] = True
        return res

    # ------------------------------------------------------------ worker
    def _loop(self) -> None:
        while True:
            job = self.q.get()
            if job.state == "cancelled":
                continue
            job.state, job.started = "running", time.time()
            try:
                if job.kind == "convert":
                    self._convert(job)
                else:
                    self._agent(job)
                if job.state == "running":
                    job.state = "cancelled" if job.cancel.is_set() else "done"
            except Cancelled:
                job.state = "cancelled"
                job.log("cancelled", "warn")
            except Exception as e:  # noqa: BLE001 - a job failing must not stop the queue
                job.state = "failed"
                job.log(f"failed: {e}", "error")
                job.log(traceback.format_exc(limit=4), "debug")
            finally:
                job.finished = time.time()
                job.live = {}
                for u in job.units:
                    if u.status in ("pending", "running"):
                        u.status = "cancelled"
                try:
                    if job.attempts:
                        self.store.save_attempts(job.pid, job.id, job.attempts)
                    self.store.save_json(job.pid, f"job_{job.id}",
                                         {k: v for k, v in job.to_dict().items() if k != "live"})
                except Exception:  # noqa: BLE001
                    pass

    # ------------------------------------------------------------ conversion
    def _convert(self, job: Job) -> None:
        from engine.autolayout import auto_layout

        st, pid = self.store, job.pid
        mode = job.params.get("mode", "code")
        if mode not in ("code", "ai-page", "ai-sections"):
            raise ValueError("mode must be code, ai-page or ai-sections")
        d = st.dir(pid)
        job.log("reading the PDF (text, fonts, colours, pictures, tables)")
        t0 = time.time()
        layout = auto_layout(d / "original.pdf")
        st.save_extracted(pid, layout)
        n_blocks = len(layout.get("blocks") or [])
        job.log(f"read {len(layout['pages'])} page(s), {n_blocks} items in {time.time() - t0:.1f}s")
        for w in (layout.get("warnings") or [])[:20]:
            job.log(str(w), "warn")
        st.render_pages(pid)
        # the code version always covers every page; "pages" only chooses what the AI works on
        pdf = pdfium.PdfDocument(str(d / "original.pdf"))
        try:
            draft = convert.code_draft(layout, st.crop_src(pid, pdf))
        finally:
            pdf.close()
        fonts = d / "files" / "assets" / "fonts"
        fonts.mkdir(parents=True, exist_ok=True)
        for f in draft.fonts:
            if not (fonts / f.name).is_file():
                shutil.copy2(f, fonts / f.name)
        for w in draft.warnings[:20]:
            job.log(w, "warn")
        st.save_json(pid, "sections", {sid: {"page": s.page, "blocks": s.blocks, "html": s.html}
                                       for sid, s in draft.sections.items()})
        st.save_json(pid, "pages", {str(p["number"]): p for p in draft.pages})
        meta = st.meta(pid)
        doc = convert.assemble(draft, {}, meta.get("name") or "document")
        try:
            from .baselines import align
            t1 = time.time()
            doc, moved = align(doc, d / "files")
            job.log(f"text placed on the PDF's baselines ({moved} blocks adjusted, {time.time() - t1:.1f}s)")
        except Exception as e:  # noqa: BLE001 - the document is still complete, only less exact
            job.log(f"could not align text baselines ({type(e).__name__}: {e}); text may sit up to "
                    "a fifth of its size lower than in the PDF", "warn")
        st.save_document(pid, doc, note="code conversion")
        job.doc_rev += 1
        st.update_meta(pid, converted=True, step=max(3, meta.get("step", 1)), mode=mode)
        job.log(f"code version ready: {len(draft.pages)} page(s), {len(draft.sections)} section(s)")
        if mode == "code":
            return
        self._plan(job, draft, mode)
        settings = self.settings()
        job.log(f"AI: {len(job.units)} request(s) to {settings.model}; expected about "
                f"{round(job.eta() / 60, 1)} min on this machine")
        for unit in job.units:
            if job.cancel.is_set():
                raise Cancelled()
            if unit.status != "pending":
                continue
            try:
                self._run_unit(job, unit, draft, settings)
            except ModelError as e:
                unit.status = "failed"
                unit.reasons = [str(e)]
                job.log(f"the model could not be reached: {e}. The code version is kept for the rest.", "error")
                for u in job.units:
                    if u.status == "pending":
                        u.status = "skipped"
                        u.reasons = ["model unreachable"]
                break
        ok = sum(1 for u in job.units if u.status == "ai")
        job.log(f"AI finished: {ok} of {len(job.units)} part(s) rewritten; the rest keep the code version")

    def _plan(self, job: Job, draft: convert.Draft, mode: str) -> None:
        """Split the work into requests that fit the context window (only the pages the user chose)."""
        chosen = set(job.params.get("pages") or [])
        for p in draft.pages:
            n = p["number"]
            if chosen and n not in chosen:
                continue
            sids = draft.page_order.get(n, [])
            if not sids:
                continue
            if mode == "ai-page":
                blocks = [b for s in sids for b in draft.sections[s].blocks]
                fits, expect = self._fits(blocks, p)
                if fits:
                    job.units.append(Unit(f"p{n}-all", n, list(sids), expect))
                    continue
                job.log(f"page {n} is too long for one request; it is done section by section", "warn")
            for s in sids:
                fits, expect = self._fits(draft.sections[s].blocks, p)
                u = Unit(s, n, [s], expect)
                if not fits:
                    u.status, u.reasons = "skipped", ["too long for the model's context window"]
                elif not any(b.get("kind") in ("text", "field") and str(b.get("text") or "").strip()
                             for b in convert._walk(draft.sections[s].blocks)):
                    u.status, u.reasons = "skipped", ["no text in this part (pictures and lines only)"]
                job.units.append(u)

    @staticmethod
    def _fits(blocks: list[dict], page: dict) -> tuple[bool, int]:
        items, _, _ = convert.describe(blocks, page, lambda b: "x")
        system, user = convert.build_prompt(items, page)
        _, expect, budget = convert.output_budget(system, user, blocks)
        return budget >= int(expect * 1.15), expect

    def _run_unit(self, job: Job, unit: Unit, draft: convert.Draft, settings: ModelSettings) -> None:
        page = next(p for p in draft.pages if p["number"] == unit.page)
        blocks = [b for s in unit.sids for b in draft.sections[s].blocks]
        sections = self.store.load_json(job.pid, "sections", {})
        refs_src = {f"r{b['id']}": src for b in convert._walk(blocks) if b.get("kind") == "crop"
                    for src in [self._src_from_code(sections, unit.sids, b)] if src}
        items, words, refs = convert.describe(blocks, page, lambda b: refs_src.get(f"r{b['id']}"))
        system, user = convert.build_prompt(items, page)
        prompt_est, expect, budget = convert.output_budget(system, user, blocks)
        unit.status = "running"
        job.log(f"{unit.uid}: asking the model ({prompt_est} prompt tokens, about {expect} to write)")
        res = self._ask(job, unit, settings, system, user, budget)
        chk = convert.check(res.text, words, refs, res.truncated)
        unit.seconds, unit.tokens = res.seconds, res.output_tokens
        unit.attempt = len(job.attempts)
        placed = convert.place_pictures(chk.html, refs, blocks) if chk.html else ""
        job.attempts.append({"job": job.id, "uid": unit.uid, "kind": "convert", "time": time.time(),
                             "model": settings.model, "prompt_tokens": res.prompt_tokens,
                             "output_tokens": res.output_tokens, "seconds": res.seconds,
                             "done_reason": res.done_reason, "ok": chk.ok, "reasons": chk.reasons,
                             "notes": chk.notes, "invented": chk.invented[:30], "answer": res.text,
                             "html": placed, "system": system, "user": user})
        unit.notes = chk.notes
        if not chk.ok:
            unit.status, unit.reasons = "failed", chk.reasons
            job.log(f"{unit.uid}: kept the code version -- " + "; ".join(chk.reasons), "warn")
            return
        self._replace(job.pid, unit.sids, unit.uid, placed, f"AI: {unit.uid}")
        job.doc_rev += 1
        unit.status = "ai"
        job.log(f"{unit.uid}: done in {res.seconds:.0f}s ({res.output_tokens} tokens)")

    @staticmethod
    def _src_from_code(sections: dict, sids: list[str], b: dict) -> str | None:
        name = convert.crop_name(b)
        for s in sids:
            if name in (sections.get(s) or {}).get("html", ""):
                return f"assets/crops/{name}"
        return None

    def _ask(self, job: Job, unit: Unit | None, settings: ModelSettings, system: str, user: str, budget: int):
        uid = unit.uid if unit else "agent"
        job.live = {"uid": uid, "tokens": 0, "text": "", "since": time.time()}

        def on_token(n: int, text: str) -> None:
            job.live = {"uid": uid, "tokens": n, "text": text[-4000:], "since": job.live.get("since", time.time())}

        try:
            res = chat(settings, system, user, max_output=budget, on_token=on_token, cancelled=job.cancel.is_set)
        finally:
            job.live = {}
        job.out_tokens += res.output_tokens
        job.gen_seconds += max(0.1, res.seconds - res.load_seconds - res.prompt_tokens / PROMPT_RATE)
        return res

    # ------------------------------------------------------------ agent edit
    def _agent(self, job: Job) -> None:
        pid = job.pid
        sid = str(job.params.get("sid") or "")
        instruction = str(job.params.get("instruction") or "").strip()
        if not sid or not instruction:
            raise ValueError("choose a part of the document and write what to change")
        doc = self.store.document(pid)
        if doc is None:
            raise ValueError("convert the PDF first")
        cur = docops.sections_of(doc).get(sid)
        if cur is None:
            raise ValueError(f"part {sid} is not in the document any more")
        sections = self.store.load_json(pid, "sections", {})
        pages = self.store.load_json(pid, "pages", {})
        sids = self._sids_of(pid, sid, sections)
        blocks = [b for s in sids for b in (sections.get(s) or {}).get("blocks", [])]
        page = pages.get(str((sections.get(sids[0]) or {}).get("page"))) if sids else None
        refs = {}
        items, words = "", []
        if page and blocks:
            items, words, refs = convert.describe(blocks, page,
                                                  lambda b: self._src_from_code(sections, sids, b))
        current_clean, _ = convert.sanitize(cur["html"])
        current = docops.for_prompt(current_clean) if cur["src"] == "ai" else "(the part is laid out by position; " \
                                                                               "write it from the source items)"
        for m in _IMG_SRC_REF.finditer(cur["html"]):      # pictures already in the current HTML
            refs.setdefault(m.group(2), m.group(1))
        refs = {k: v for k, v in refs.items() if v}
        system, user = convert.build_agent_prompt(items, current, instruction)
        prompt = estimate_tokens(system) + estimate_tokens(user)
        expect = max(int(sum(convert.item_cost(b) for b in blocks)), int(estimate_tokens(current) * 1.2)) + 60
        budget = min(int(expect * convert.OUTPUT_SLACK) + 120, convert.CONTEXT - prompt - 64)
        if budget < MIN_OUTPUT:
            raise ValueError("this part is too long for the model; choose a smaller part")
        unit = Unit(sid, int((sections.get(sids[0]) or {}).get("page") or 0) if sids else 0, sids, expect, "running")
        job.units = [unit]
        settings = self.settings()
        job.log(f"asking {settings.model} to change {sid}: {instruction[:120]}")
        res = self._ask(job, unit, settings, system, user, budget)
        # what must survive is the part as it is now; the PDF's items and the instruction may also be used
        required = [convert.plain_text(cur["html"])]
        chk = convert.check(res.text, required, refs, res.truncated, allow_removal=True,
                            also_allowed=words + [instruction])
        placed = convert.place_pictures(chk.html, refs, blocks) if chk.html else ""
        unit.seconds, unit.tokens, unit.attempt = res.seconds, res.output_tokens, 0
        unit.notes, unit.reasons = chk.notes, chk.reasons
        unit.status = "ai" if chk.ok else "failed"
        job.attempts.append({"job": job.id, "uid": sid, "kind": "agent", "time": time.time(), "model": settings.model,
                             "prompt_tokens": res.prompt_tokens, "output_tokens": res.output_tokens,
                             "seconds": res.seconds, "done_reason": res.done_reason, "ok": chk.ok,
                             "reasons": chk.reasons, "notes": chk.notes, "invented": chk.invented[:30],
                             "answer": res.text, "html": placed, "system": system, "user": user})
        job.proposal = {"sid": sid, "instruction": instruction, "before": cur["html"], "html": placed,
                        "ok": chk.ok, "reasons": chk.reasons, "notes": chk.notes, "applied": False}
        job.log(f"proposal ready in {res.seconds:.0f}s" + ("" if chk.ok else " -- with problems: " + "; ".join(chk.reasons)),
                "info" if chk.ok else "warn")

    # ------------------------------------------------------------ helpers
    def _sids_of(self, pid: str, uid: str, sections: dict) -> list[str]:
        if uid in sections:
            return [uid]
        if uid.endswith("-all") and uid[1:-4].isdigit():
            n = int(uid[1:-4])
            return [s for s, v in sections.items() if v.get("page") == n]
        return []

    def _replace(self, pid: str, old: list[str], new_sid: str | None, html_text: str, note: str) -> dict:
        with self.store.lock(pid):
            doc = self.store.document(pid) or ""
            out, found = docops.replace_unit(doc, old, new_sid, html_text, "ai" if new_sid else "code")
            if not found:
                raise ValueError("that part is not in the document any more (it was edited or removed)")
            res = self.store.save_document(pid, out, note=note)
        return res

