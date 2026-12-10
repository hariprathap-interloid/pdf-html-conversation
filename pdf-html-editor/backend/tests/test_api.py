"""HTTP API (FastAPI TestClient, fake model), and one live-model test that skips when it is unreachable."""
import os
import time

import pytest
from conftest import wait  # noqa: F401


@pytest.fixture
def client(tmp_path, fake_ollama, monkeypatch):
    monkeypatch.setenv("PDF_EDITOR_WORKSPACE", str(tmp_path / "ws"))
    import importlib

    from fastapi.testclient import TestClient

    import editor.server as server
    importlib.reload(server)
    c = TestClient(server.app)
    r = c.put("/api/settings", json={"url": fake_ollama, "model": "fake:1b", "num_ctx": 8192, "temperature": 0.1})
    assert r.status_code == 200
    return c


def _upload(client, path):
    with open(path, "rb") as f:
        return client.post("/api/projects", files={"file": (path.name, f, "application/pdf")})


def _poll(client, job_id, timeout=60):
    t0 = time.time()
    while True:
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["state"] not in ("queued", "running"):
            return j
        assert time.time() - t0 < timeout
        time.sleep(0.1)


def test_upload_rejects_non_pdfs(client, tmp_path):
    bad = tmp_path / "x.pdf"
    bad.write_bytes(b"hello")
    assert _upload(client, bad).status_code == 400
    txt = tmp_path / "x.txt"
    txt.write_bytes(b"%PDF-1.4")
    assert _upload(client, txt).status_code == 400
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"%PDF-1.4\n garbage")
    assert _upload(client, broken).status_code == 400


def test_full_flow(client, samples):
    r = _upload(client, samples["report"])
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["pages"] == 2 and p["file"] == "report.pdf"
    assert client.get(f"/api/projects/{p['id']}/pages/1.png").headers["content-type"] == "image/png"
    assert client.post("/api/settings/test", json=client.get("/api/settings").json()).json()["ok"]

    j = client.post(f"/api/projects/{p['id']}/jobs", json={"kind": "convert", "mode": "ai-sections"}).json()
    j = _poll(client, j["id"])
    assert j["state"] == "done" and j["progress"]["done"] == j["progress"]["total"]

    d = client.get(f"/api/projects/{p['id']}/document").json()
    assert d["sections"] and "Quarterly" in d["html"]
    # saving goes through the sanitizer and makes a version
    r = client.put(f"/api/projects/{p['id']}/document",
                   json={"html": d["html"].replace("</body>", "<script>alert(1)</script></body>"), "note": "t"})
    assert r.status_code == 200 and r.json()["version"] >= 2
    assert "<script" not in client.get(f"/api/projects/{p['id']}/document").json()["html"]
    # the document loads its assets from files/ with CORS (fonts in a sandboxed iframe)
    f = client.get(f"/api/projects/{p['id']}/files/document.html")
    assert f.status_code == 200 and f.headers["access-control-allow-origin"] == "*"
    # traversal out of files/ (plain ../ is normalised by the client into a different, legitimate route)
    for bad in ("..%2Foriginal.pdf", "..%2F..%2F..%2Fsettings.json", "%2E%2E/project.json", "..\\project.json"):
        assert client.get(f"/api/projects/{p['id']}/files/{bad}").status_code == 404, bad

    vs = client.get(f"/api/projects/{p['id']}/versions").json()
    assert client.post(f"/api/projects/{p['id']}/versions/{vs[0]['n']}/restore").status_code == 200
    assert len(client.get(f"/api/projects/{p['id']}/attempts").json()) >= 1

    sid = next(iter(d["sections"]))
    j = client.post(f"/api/projects/{p['id']}/jobs", json={"kind": "agent", "sid": sid, "instruction": "tidy"}).json()
    j = _poll(client, j["id"])
    assert j["proposal"]["ok"]
    assert client.post(f"/api/jobs/{j['id']}/proposal/apply").status_code == 200

    e = client.post(f"/api/projects/{p['id']}/export/pdf")
    assert e.status_code == 200, e.text
    pdf = client.get(f"/api/projects/{p['id']}/exports/{e.json()['file']}")
    assert pdf.content.startswith(b"%PDF")
    assert client.delete(f"/api/projects/{p['id']}").status_code == 200


def test_unknown_things_are_404(client):
    assert client.get("/api/projects/" + "0" * 32).status_code == 404
    assert client.get("/api/projects/../../etc").status_code == 404
    assert client.get("/api/jobs/nope").status_code == 404


@pytest.mark.skipif(os.environ.get("EDITOR_LIVE") != "1", reason="live model test: set EDITOR_LIVE=1")
def test_live_model_one_section(store, samples):
    """Against the real Ollama (settings default). Skips when it cannot be reached."""
    from conftest import wait as w

    from editor import ollama
    from editor.jobs import Jobs
    s = ollama.ModelSettings()
    try:
        if s.model not in ollama.list_models(s):
            pytest.skip(f"{s.model} not installed at {s.url}")
    except ollama.ModelError as e:
        pytest.skip(str(e))
    jobs = Jobs(store, lambda: s)
    pid = store.create(samples["invoice"].read_bytes(), "invoice.pdf")["id"]
    j = w(jobs.submit(pid, "convert", {"mode": "ai-page"}), timeout=600)
    assert j.state == "done"
    assert j.units[0].status == "ai", j.units[0].reasons
