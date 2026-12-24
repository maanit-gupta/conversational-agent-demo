from collections import defaultdict

import pytest

from app import budget, config, desk, handoff, phrases, pipeline, tracking


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    """No test may reach Groq or Sarvam with the real keys from .env, or share state."""
    monkeypatch.setattr(config, "GROQ_API_KEY", "")
    monkeypatch.setattr(config, "OFFLINE", True)
    monkeypatch.setattr(config, "DB_ENABLED", False)
    monkeypatch.setattr(pipeline, "_sessions", {})
    monkeypatch.setattr(pipeline, "_recent_turns", {})
    monkeypatch.setattr(handoff, "_paused", set())
    monkeypatch.setattr(handoff, "_history", defaultdict(list))
    monkeypatch.setattr(config, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(budget, "ledger", budget.Ledger(budget.FileStore(tmp_path / "credits.json")))
    tracking.reset()
    desk.reset()


@pytest.fixture(autouse=True)
def every_sentence_is_translated(monkeypatch):
    """Any template reply a test produces must have a Hindi and Hinglish version in app/phrases.py."""
    missing, real = [], phrases.translate

    def checked(text, language):
        missing.extend(phrases.untranslated(text))
        return real(text, language)

    monkeypatch.setattr(phrases, "translate", checked)
    yield
    assert missing == [], "add these to app/phrases.py"
