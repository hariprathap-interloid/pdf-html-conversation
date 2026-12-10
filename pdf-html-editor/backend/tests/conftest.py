"""Shared fixtures: sample PDFs made by tests/samples.py, and a fake Ollama server.

The fake server speaks the parts of the Ollama API the editor uses (/api/tags, streaming /api/chat).
FAKE.mode chooses how it behaves:
  good       echoes every item of the prompt back as HTML (what a well-behaved model does)
  invented   good answer plus a sentence that is not in the PDF
  dropped    leaves out most items
  truncated  stops early with done_reason "length"
  garbage    answers with prose, no HTML
  slow       good answer, one chunk every 0.2 s (for cancel tests)
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_ollama import FAKE, good_answer, serve  # noqa: E402,F401


@pytest.fixture(scope="session")
def fake_ollama():
    srv = serve()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@pytest.fixture(autouse=True)
def _reset_fake():
    FAKE.mode = "good"
    FAKE.requests.clear()


@pytest.fixture(scope="session")
def samples(tmp_path_factory):
    import samples as s

    d = tmp_path_factory.mktemp("samples")
    return {"report": s.make_report(d / "report.pdf"), "invoice": s.make_invoice(d / "invoice.pdf"),
            "scanned": s.make_scanned(d / "scanned.pdf")}


@pytest.fixture
def store(tmp_path):
    from editor.store import Store
    return Store(tmp_path / "ws")


@pytest.fixture
def jobs(store, fake_ollama):
    from editor.jobs import Jobs
    from editor.ollama import ModelSettings
    return Jobs(store, lambda: ModelSettings(url=fake_ollama, model="fake:1b"))


def wait(job, timeout=60):
    t0 = time.time()
    while job.state in ("queued", "running"):
        if time.time() - t0 > timeout:
            raise TimeoutError(job.to_dict()["events"])
        time.sleep(0.05)
    return job
