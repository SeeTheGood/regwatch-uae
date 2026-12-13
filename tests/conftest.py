import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from regwatch.config import SOURCES_DIR, Settings  # noqa: E402
from regwatch.orchestrator import build_context, load_labels  # noqa: E402
from regwatch.reviewers import SimulatedReviewer  # noqa: E402
from regwatch.schemas import Document  # noqa: E402


@pytest.fixture
def settings(tmp_path):
    s = Settings()
    s.out_dir = tmp_path / "out"
    s.thresholds.spot_check_rate = 0.0       # deterministic lanes in tests
    return s


@pytest.fixture
def ctx(settings):
    return build_context(settings, echo=False)


@pytest.fixture
def labels():
    return load_labels()


@pytest.fixture
def reviewer(labels):
    return SimulatedReviewer(labels)


def load_doc(feed: str, idx: int = 0) -> Document:
    raw = json.loads((SOURCES_DIR / feed).read_text(encoding="utf-8"))["items"][idx]
    raw = {k: v for k, v in raw.items() if k != "label"}
    return Document.model_validate(raw)


@pytest.fixture
def docs():
    return {
        "cbuae": load_doc("cbuae.json"),             # English consumer-protection notice
        "takaful": load_doc("uaelegislation.json", 1),  # insurers only: out of scope
        "bcbs": load_doc("bcbs.json"),               # G-SIBs only: out of scope
        "cbuae_ar": load_doc("cbuae_ar.json"),       # Arabic outsourcing circular
        "dfsa": load_doc("dfsa.json"),               # DIFC branch (host)
        "sama": load_doc("sama.json"),               # KSA branch (host), Arabic
        "sca": load_doc("sca.json"),                 # borderline, Arabic
        "vara": load_doc("vara.json"),               # Dubai virtual assets (host)
    }


def base_state(doc: Document) -> dict:
    return {"doc": doc.model_dump(mode="json"), "path": []}
