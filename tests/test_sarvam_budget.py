"""Phase 5 and 6 tests: the credit ledger, the ₹900 guard, Sarvam calls and voice, with Sarvam mocked."""

import base64
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import budget, config, sarvam
from app.server import app

client = TestClient(app)


def test_cost_estimates_match_spec_prices():
    assert budget.stt_cost(60) == pytest.approx(0.49)
    assert budget.chat_cost(1_000_000, 0) == pytest.approx(10)
    assert budget.chat_cost(0, 1_000_000) == pytest.approx(25)
    assert budget.tts_cost(1000) == pytest.approx(2)


def test_ledger_persists_across_restarts(tmp_path):
    store = budget.FileStore(tmp_path / "c.json")
    one = budget.Ledger(store)
    one.record("a", "tts", 0.4)
    one.record("b", "chat", 0.1)
    two = budget.Ledger(store)
    assert two.total == pytest.approx(0.5)
    assert json.loads((tmp_path / "c.json").read_text())["by_kind"] == {"tts": 0.4, "chat": 0.1}
    assert one.session("a") == pytest.approx(0.4) and two.session("a") == 0


def test_guard_blocks_at_the_limit(tmp_path):
    ledger = budget.Ledger(budget.FileStore(tmp_path / "c.json"), limit_inr=900)
    ledger.record("s", "tts", 899.5)
    ledger.check(0.4)
    with pytest.raises(budget.BudgetStop):
        ledger.check(0.6)
    ledger.record("s", "tts", 0.5)
    with pytest.raises(budget.BudgetStop):
        ledger.check()


def test_unreadable_ledger_refuses_spend():
    class Broken:
        def load(self):
            raise OSError("down")

        def save(self, data):
            raise AssertionError("must not save over an unknown total")

    ledger = budget.Ledger(Broken())
    with pytest.raises(budget.BudgetStop):
        ledger.check()
    ledger.record("s", "tts", 1)  # ignored, and doesn't save


@pytest.fixture
def sarvam_http(monkeypatch):
    """Sarvam online with a fake transport. Requests land in .requests."""
    class Fake:
        requests = []
        reply = "Sure, where should I pick you up?"

        def handle(self, request):
            self.requests.append(request)
            url = str(request.url)
            if url == config.SARVAM_CHAT_URL:
                return httpx.Response(200, json={"choices": [{"message": {"content": self.reply}}],
                                                 "usage": {"prompt_tokens": 400, "completion_tokens": 30}})
            if url == config.SARVAM_TTS_URL:
                return httpx.Response(200, json={"audios": [base64.b64encode(b"RIFFfake").decode()]})
            if url == config.SARVAM_STT_URL:
                return httpx.Response(200, json={"transcript": "एयरपोर्ट के लिए cab चाहिए", "language_code": "hi-IN",
                                                 "language_probability": 0.98})
            return httpx.Response(404)

    fake = Fake()
    fake.requests = []
    real = httpx.AsyncClient
    monkeypatch.setattr(config, "OFFLINE", False)
    monkeypatch.setattr(config, "SARVAM_API_KEY", "test-sarvam")
    monkeypatch.setattr(sarvam.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(fake.handle), **kw))
    return fake


def test_offline_makes_no_sarvam_calls(monkeypatch):
    def boom(*a, **kw):
        raise AssertionError("no HTTP client may be created offline")
    monkeypatch.setattr(sarvam.httpx, "AsyncClient", boom)
    out = client.post("/api/turn", json={"session_id": "off", "text": "book a cab", "speak": True}).json()
    assert out["reply"] and out["audio"] is None
    assert budget.ledger.total == 0


def test_sarvam_writes_the_reply_and_speaks_it(sarvam_http):
    out = client.post("/api/turn", json={"session_id": "on", "text": "book a cab", "speak": True}).json()
    assert out["reply"] == sarvam_http.reply
    assert base64.b64decode(out["audio"]) == b"RIFFfake"
    kinds = [str(r.url) for r in sarvam_http.requests]
    assert kinds == [config.SARVAM_CHAT_URL, config.SARVAM_TTS_URL]
    chat = json.loads(sarvam_http.requests[0].content)
    assert chat["model"] == "sarvam-105b-conversations" and "English" in chat["messages"][0]["content"]
    tts = json.loads(sarvam_http.requests[1].content)
    assert tts["model"] == "bulbul:v4-flash" and tts["speaker"]
    assert sarvam_http.requests[0].headers["api-subscription-key"] == "test-sarvam"
    credits = [e for e in out["events"] if e.get("type") == "credits"][-1]
    expected = budget.chat_cost(400, 30) + budget.tts_cost(len(sarvam_http.reply))
    assert credits["session_inr"] == pytest.approx(expected, abs=1e-4)
    assert budget.ledger.total == pytest.approx(expected)


def test_budget_stop_falls_back_to_offline_text(sarvam_http):
    budget.ledger.record("earlier", "tts", 900)
    out = client.post("/api/turn", json={"session_id": "stop", "text": "book a cab", "speak": True}).json()
    assert sarvam_http.requests == []
    assert out["reply"] and out["audio"] is None
    assert any(e.get("type") == "budget_stop" for e in out["events"])


def test_reply_is_cut_to_300_characters():
    long = "This is a sentence. " * 30
    cut = sarvam.clean(long)
    assert len(cut) <= 300 and cut.endswith(".")
    assert sarvam.clean("**Hello** there") == "Hello there"


def test_hindi_reply_asks_for_hindi(sarvam_http):
    client.post("/api/turn", json={"session_id": "hi", "text": "मुझे cab चाहिए"})
    system = json.loads(sarvam_http.requests[0].content)["messages"][0]["content"]
    assert "Hindi" in system and "Devanagari" in system


def test_voice_turn_runs_stt_then_speaks(sarvam_http):
    r = client.post("/api/voice", data={"session_id": "v1", "duration_ms": "4000"},
                    files={"audio": ("speech.webm", b"\x1aE\xdf\xa3" + b"0" * 2000, "audio/webm")})
    out = r.json()
    assert r.status_code == 200, out
    assert out["transcript"] == "एयरपोर्ट के लिए cab चाहिए" and out["language"] == "hinglish"
    assert [str(q.url) for q in sarvam_http.requests] == [config.SARVAM_STT_URL, config.SARVAM_CHAT_URL, config.SARVAM_TTS_URL]
    assert b'name="model"' in sarvam_http.requests[0].content and b"saaras:v4" in sarvam_http.requests[0].content
    timings = [e for e in out["events"] if e.get("type") == "timings"][0]
    assert timings["stt_ms"] is not None and timings["tts_ms"] is not None
    assert budget.ledger._state()["by_kind"]["stt"] == pytest.approx(budget.stt_cost(4), abs=1e-5)


def test_voice_offline_uses_the_canned_transcript():
    r = client.post("/api/voice", data={"session_id": "v2", "duration_ms": "1500"},
                    files={"audio": ("speech.webm", b"x" * 2000, "audio/webm")})
    out = r.json()
    assert out["transcript"] == "Book a cab to the airport" and out["audio"] is None
    assert out["fires"] == [] and out["view"]["ask"]["key"] == "passengers"  # the ride's first question


def test_voice_past_the_budget_stop_invents_no_words(sarvam_http):
    budget.ledger.record("other", "tts", 900)
    r = client.post("/api/voice", data={"session_id": "v4", "duration_ms": "1500"},
                    files={"audio": ("speech.wav", b"x" * 2000, "audio/wav")})
    out = r.json()
    assert out["heard_nothing"] and out["transcript"] == "" and out["fires"] == []
    assert [e["type"] for e in out["events"]] == ["budget_stop"]
    assert sarvam_http.requests == []


def test_empty_recording_is_rejected():
    r = client.post("/api/voice", data={"session_id": "v3"}, files={"audio": ("s.webm", b"", "audio/webm")})
    assert r.status_code == 400


def test_one_session_cannot_spend_past_its_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SESSION_LIMIT_INR", 25)
    ledger = budget.Ledger(budget.FileStore(tmp_path / "c.json"))
    ledger.record("greedy", "tts", 24.9)
    with pytest.raises(budget.BudgetStop):
        ledger.check(0.2, "greedy")
    ledger.check(0.2, "someone-else")


def test_new_store_starts_from_earlier_spend(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SPENT_BEFORE_INR", 12.5)
    assert budget.Ledger(budget.FileStore(tmp_path / "new.json")).total == 12.5
