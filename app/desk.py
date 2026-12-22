"""The human agent's desk: live takeover of a paused conversation.

When the bot hands off, the conversation lands here. A person on /agent reads
it, types replies that appear in the customer's chat, and hands back to the bot.
State is in memory.
"""

import time
import uuid

from app.events import bus

_cases: dict[str, dict] = {}


def _msg(sender: str, text: str) -> dict:
    return {"id": f"m_{uuid.uuid4().hex[:10]}", "ts": time.time(), "from": sender, "text": text}


def open_case(session_id: str, handoff: dict, transcript: list[dict]) -> dict:
    case = {"session_id": session_id, "opened": time.time(), "status": "waiting", "handoff": handoff,
            "messages": [_msg("user" if t["role"] == "user" else "bot", t["content"]) for t in transcript[-20:]]}
    _cases[session_id] = case
    _publish(session_id, {"type": "desk", "action": "opened", "case": summary(case)})
    return case


def summary(case: dict) -> dict:
    last = case["messages"][-1] if case["messages"] else None
    return {"session_id": case["session_id"], "opened": case["opened"], "status": case["status"],
            "handoff_id": case["handoff"].get("handoff_id"), "agent": case["handoff"].get("agent"),
            "summary": case["handoff"].get("summary"), "last": last}


def add(session_id: str, sender: str, text: str) -> dict | None:
    """A message in a case: from the customer ("user") or the agent ("agent")."""
    case = _cases.get(session_id)
    if not case:
        return None
    msg = _msg(sender, text)
    case["messages"].append(msg)
    if sender == "agent":
        case["status"] = "talking"
    _publish(session_id, {"type": "agent_message" if sender == "agent" else "desk",
                          "action": "message", "message": msg})
    return msg


def close(session_id: str) -> None:
    case = _cases.get(session_id)
    if case:
        case["status"] = "closed"
        case["messages"].append(_msg("system", "Handed back to the bot."))
        _publish(session_id, {"type": "desk", "action": "closed"})


def cases() -> list[dict]:
    return [summary(c) for c in sorted(_cases.values(), key=lambda c: -c["opened"])]


def case(session_id: str) -> dict | None:
    return _cases.get(session_id)


def messages(session_id: str, after: float = 0.0) -> list[dict]:
    case = _cases.get(session_id)
    return [m for m in case["messages"] if m["ts"] > after] if case else []


def _publish(session_id: str, event: dict) -> None:
    bus.publish({"id": f"evt_{uuid.uuid4().hex[:10]}", "ts": time.time(), "session_id": session_id, **event})


def reset() -> None:
    _cases.clear()
