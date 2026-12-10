import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))


@pytest.fixture(scope="session")
def renderer():
    from studio.render import ChromeRenderer
    r = ChromeRenderer().start()
    yield r
    r.close()


@pytest.fixture(scope="session")
def templates_dir() -> Path:
    return ROOT / "templates"
