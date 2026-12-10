"""Conversion and agent jobs against the fake model (conftest.FAKE)."""
import time

import pytest
from conftest import FAKE, wait

from editor import docops


def _project(store, pdf):
    return store.create(pdf.read_bytes(), pdf.name)["id"]


@pytest.mark.parametrize("name", ["report", "invoice", "scanned"])
def test_code_conversion_any_pdf(store, jobs, samples, name):
    pid = _project(store, samples[name])
    j = wait(jobs.submit(pid, "convert", {"mode": "code"}))
    assert j.state == "done", j.to_dict()["events"]
    doc = store.document(pid)
    secs = docops.sections_of(doc)
    assert secs and all(v["src"] == "code" for v in secs.values())
    assert doc.count('class="page"') == store.meta(pid)["pages"]
    assert store.extracted(pid) is not None and (store.dir(pid) / "pages" / "1.png").is_file()
    assert store.versions(pid)[0]["note"] == "code conversion"
    assert FAKE.requests == []          # code mode never calls the model


def test_ai_sections_good_answers_replace_code(store, jobs, samples):
    pid = _project(store, samples["report"])
    j = wait(jobs.submit(pid, "convert", {"mode": "ai-sections"}))
    d = j.to_dict()
    assert d["state"] == "done"
    assert d["units"] and all(u["status"] in ("ai", "skipped") for u in d["units"]), d["units"]
    secs = docops.sections_of(store.document(pid))
    assert any(v["src"] == "ai" for v in secs.values())
    assert "Quarterly Maintenance Review" in store.document(pid)
    body = FAKE.requests[0]
    assert body["think"] is False and body["stream"] is True and body["options"]["num_predict"] > 0
    assert len(store.attempts(pid)) == len(FAKE.requests)


def test_ai_page_mode_makes_one_unit_per_page(store, jobs, samples):
    pid = _project(store, samples["report"])
    j = wait(jobs.submit(pid, "convert", {"mode": "ai-page", "pages": [1]}))
    assert [u.uid for u in j.units] == ["p1-all"] and j.units[0].status == "ai"
    secs = docops.sections_of(store.document(pid))
    assert list(secs)[0] == "p1-all"
    # page 2 was not chosen for the AI, but it is still in the document (code version)
    assert store.document(pid).count('class="page"') == 2
    assert any(v["page"] == "p2" and v["src"] == "code" for v in secs.values())


@pytest.mark.parametrize("mode,why", [("invented", "added text"), ("dropped", "left out"),
                                      ("truncated", "cut off"), ("garbage", "")])
def test_bad_answers_keep_the_code_version(store, jobs, samples, mode, why):
    pid = _project(store, samples["invoice"])
    FAKE.mode = mode
    j = wait(jobs.submit(pid, "convert", {"mode": "ai-sections"}))
    failed = [u for u in j.units if u.status == "failed"]
    assert failed and all(u.attempt is not None for u in failed)
    assert any(why in r for u in failed for r in u.reasons), [u.reasons for u in failed]
    assert all(v["src"] == "code" for v in docops.sections_of(store.document(pid)).values())
    # the user can still look at it and apply it anyway (if there is HTML to apply)
    u = failed[0]
    if j.attempts[u.attempt]["html"].strip():
        jobs.apply_attempt(j.id, u.uid)
        assert docops.sections_of(store.document(pid))[u.uid]["src"] == "ai"


def test_unreachable_model_keeps_code_and_skips_the_rest(store, samples):
    from editor.jobs import Jobs
    from editor.ollama import ModelSettings
    jobs = Jobs(store, lambda: ModelSettings(url="http://127.0.0.1:9", model="x"))
    pid = _project(store, samples["report"])
    j = wait(jobs.submit(pid, "convert", {"mode": "ai-sections"}))
    assert j.state == "done"
    assert j.units[0].status == "failed" and all(u.status in ("skipped", "failed") for u in j.units)
    assert any(e["level"] == "error" and "could not be reached" in e["msg"] for e in j.events)
    assert store.document(pid) is not None


def test_cancel_stops_mid_answer(store, jobs, samples):
    pid = _project(store, samples["report"])
    FAKE.mode = "slow"
    j = jobs.submit(pid, "convert", {"mode": "ai-sections"})
    t0 = time.time()
    while not j.live.get("tokens"):
        assert time.time() - t0 < 30, j.to_dict()["events"]
        time.sleep(0.05)
    jobs.cancel(j.id)
    wait(j, timeout=10)
    assert j.state == "cancelled"
    assert all(v["src"] == "code" for v in docops.sections_of(store.document(pid)).values())


def test_queue_runs_jobs_in_order(store, jobs, samples):
    a = _project(store, samples["invoice"])
    b = _project(store, samples["report"])
    ja = jobs.submit(a, "convert", {"mode": "ai-sections"})
    jb = jobs.submit(b, "convert", {"mode": "code"})
    assert "behind 1" in jb.events[0]["msg"]
    wait(jb)
    wait(ja)
    assert ja.finished <= jb.started + 0.5


def test_agent_proposal_apply_and_revert(store, jobs, samples):
    pid = _project(store, samples["invoice"])
    wait(jobs.submit(pid, "convert", {"mode": "code"}))
    sid = next(iter(docops.sections_of(store.document(pid))))
    j = wait(jobs.submit(pid, "agent", {"sid": sid, "instruction": "make it tidy"}))
    p = j.proposal
    assert j.state == "done" and p and p["ok"] and not p["applied"], p
    assert docops.sections_of(store.document(pid))[sid]["src"] == "code"   # not applied by itself
    jobs.apply_proposal(j.id)
    assert docops.sections_of(store.document(pid))[sid]["src"] == "ai"
    jobs.revert_unit(pid, sid)
    assert docops.sections_of(store.document(pid))[sid]["src"] == "code"
    notes = [v["note"] for v in store.versions(pid)]
    assert notes[-2].startswith("agent:") and notes[-1].startswith("code version")


def test_agent_invented_text_is_flagged(store, jobs, samples):
    pid = _project(store, samples["invoice"])
    wait(jobs.submit(pid, "convert", {"mode": "code"}))
    sid = next(iter(docops.sections_of(store.document(pid))))
    FAKE.mode = "invented"
    j = wait(jobs.submit(pid, "agent", {"sid": sid, "instruction": "tidy"}))
    assert j.proposal and not j.proposal["ok"] and "director" in " ".join(j.proposal["reasons"])
