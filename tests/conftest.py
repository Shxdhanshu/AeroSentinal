import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture(autouse=True)
def no_real_llm(monkeypatch):
    """Tests never call a real LLM, even if .env has a key. Tests that want an LLM inject a fake."""
    import config

    monkeypatch.setattr(config, "LLM_API_KEY", "")
