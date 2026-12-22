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


def summary(session_id: str, text: str) -> str:
    """Three lines for the human agent. A template; Phase 5 has Sarvam write it."""
    turns = _history[session_id]
    earlier = f'"{turns[-1]["user"]}"' if turns else "nothing, this is the first message"
    last_reply = turns[-1]["bot"] if turns else "none yet"
    return "\n".join([f'Customer now says: "{text}"',
                      f"Before that: {earlier} ({len(turns)} earlier turns)",
                      f"Last bot reply: {last_reply}"])


def log_paused_input(session_id: str, text: str) -> None:
    """Keep what the user says while the bot is silent, in the session log."""
    sessionlog.write(session_id, {"paused": True, "transcript": text})
