"""Small helpers shared by the tests."""

from fastapi.testclient import TestClient

from app import selling
from app.server import app

_client = TestClient(app)


def tap(sid, type_, value=None):
    r = _client.post("/api/action", json={"session_id": sid, "type": type_, "value": value})
    assert r.status_code == 200, r.text
    return r.json()


def to_confirm(out):
    """Tap through a ride's or order's optional questions, choice and offer (none of which call
    Groq), leaving the quote read back. Anything else is returned as it is."""
    for _ in range(8):
        view = out["view"]
        if view["task"] not in selling.TASKS:
            break
        if view["stage"] == "collecting" and view["ask"]["key"] in selling.OPTIONAL:
            out = tap(out["session_id"], "skip", view["ask"]["key"])
        elif view["options"]:  # a cab type, a restaurant or a dish to pick
            out = tap(out["session_id"], "choose", next(o["id"] for o in view["options"] if o["recommended"]))
        elif view["stage"] == "offering":
            out = tap(out["session_id"], "decline_offer")
        else:
            break
        assert out["fires"] == []
    return out


def finish(say, out, answer="Koramangala"):
    """Carry a cab or food request on from its first reply: answer any question, check the quote is
    read back with nothing fired, then say yes. Returns the turn that booked."""
    for _ in range(5):
        out = to_confirm(out)
        if out["action"] != "ask_followup":
            break
        assert out["fires"] == []
        out = say(answer)
    assert out["action"] == "confirm" and out["fires"] == []
    assert out["view"]["stage"] == "confirming" and out["view"]["task"] in selling.TASKS
    return say("yes")
