"""Pausing the bot for a human, and what the human gets to read.

State is in memory, per session, and gone after a restart.
"""

from collections import defaultdict

from app import sessionlog

_paused: set[str] = set()
_history: defaultdict[str, list[dict]] = defaultdict(list)


def is_paused(session_id: str) -> bool:
    return session_id in _paused


def pause(session_id: str) -> None:
    _paused.add(session_id)


def resume(session_id: str) -> None:
    _paused.discard(session_id)


def record(session_id: str, user: str, bot: str) -> None:
    _history[session_id].append({"user": user, "bot": bot})


def rebuild(session_id: str, history: list[dict]) -> None:
    """Rebuild the turns the summary reads from a restored session's history."""
    if _history[session_id]:
        return
    pending = None
    for message in history:
        if message["role"] == "user":
            pending = message["content"]
        elif pending is not None:
            _history[session_id].append({"user": pending, "bot": message["content"]})
            pending = None


def summary(session_id: str, text: str, session=None, reason: str = "", tracked: list[dict] | None = None) -> str:
    """Structured warm-handoff brief for the human agent (zero LLM cost).

    Includes the latest request, reason, active task slots, allergies/preferences,
    recent bookings/orders, frustration signal, and prior turn context so the
    customer never has to repeat themselves.
    """
    turns = _history[session_id]
    lines = [f'Customer now says: "{text}"']
    if reason:
        lines.append(f"Reason: {reason}")

    if session is not None:
        if session.frustration >= 0.6:
            lines.append(f"Mood: Frustrated ({session.frustration:.2f}) — empathize first")
        if session.intent and session.intent != "human_handoff":
            slot_bits = [f"{k}={v}" for k, v in (session.slots or {}).items() if v is not None]
            pref_bits = [
                f"{k}={', '.join(v) if isinstance(v, list) else v}"
                for k, v in (session.prefs or {}).items()
                if v is not None and v != []
            ]
            details = ", ".join([*slot_bits, *pref_bits]) or "no details yet"
            stage = f" [{session.stage}]" if session.stage else ""
            lines.append(f"Active task: {session.intent}{stage} ({details})")
        elif session.prefs and session.prefs.get("allergies"):
            al = session.prefs["allergies"]
            al_text = ", ".join(al) if isinstance(al, list) else str(al)
            lines.append(f"Allergies noted: {al_text}")

    if tracked:
        recent = [f"{t.get('id')} ({t.get('stage', 'active')})" for t in tracked[-3:]]
        lines.append(f"Recent bookings/orders: {', '.join(recent)}")

    earlier = f'"{turns[-1]["user"]}"' if turns else "none (first message)"
    last_reply = turns[-1]["bot"] if turns else "none yet"
    lines.append(f"Before that: {earlier} ({len(turns)} earlier turns)")
    lines.append(f"Last bot reply: {last_reply}")
    return "\n".join(lines)


def log_paused_input(session_id: str, text: str) -> None:
    """Keep what the user says while the bot is silent, in the session log."""
    sessionlog.write(session_id, {"paused": True, "transcript": text})
