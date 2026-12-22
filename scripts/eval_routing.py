"""Routing eval: run tests/routing_cases.jsonl through the Groq decider and the slot rules.

Calls Groq only, never Sarvam. Each case's turns go through one fresh session, as the
server would run them; the last turn's intent and action are scored.

A cab or food request is quoted and confirmed before it fires, so a complete request is
`ask_followup` (the server's next question) and the case lists the slots it must have. Case fields:

    start            put the session mid-task first, with no Groq call: {intent, slots, prefs}, or
                     {booked: "cab_booking"|"food_ordering"} for something already booked
    expected_stage   the selling stage after the last turn (null: no task open)
    expected_slots   slots it must hold; "*" is any value
    expected_fires   how many endpoints the last turn fired (0 for anything before a yes)
    expected_cancel  whether the last turn cancels the booking

    python scripts/eval_routing.py              # all cases, report to logs/eval_<date>.txt
    python scripts/eval_routing.py hg02 en07    # only these case ids, no report file
    python scripts/eval_routing.py --cases tests/addon_cases.jsonl   # add-on cases: multi-intent,
                                                # tracking, frustration, more languages
    python scripts/eval_routing.py --model openai/gpt-oss-20b         # another Groq model

Groq's free tier allows 10 requests a minute, so calls are spaced (--gap seconds).
"""

import argparse
import asyncio
import datetime as dt
import json
import logging
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

from app import config, decider  # noqa: E402
from app.dialogue import Session, Step, advance, step  # noqa: E402
from groq_pace import GroqStopped, Pace  # noqa: E402

CASES = ROOT / "tests" / "routing_cases.jsonl"
HANDOFF_TARGET, OVERALL_TARGET = 1.0, 0.9


class _Fallbacks(logging.Handler):
    """Counts the turns where the main model failed and the fallback was tried."""
    count = 0

    def emit(self, record):
        self.count += 1


BOOKED = {
    "cab_booking": {"id": "CAB-1001", "kind": "cab_booking", "stage": "driver_assigned", "started": 1.0,
                    "request": {"pickup": "Koramangala", "drop": "Airport", "time": "now", "vehicle": "mini"}},
    "food_ordering": {"id": "FD-1001", "kind": "food_ordering", "stage": "confirmed", "started": 1.0,
                      "request": {"dish": "Masala Dosa", "quantity": 1, "restaurant": "Udupi Sagar"}},
}


def begin(session: Session, start: dict) -> dict | None:
    """Put the session where the case starts. Returns the booking, if it starts after one."""
    if kind := start.get("booked"):
        request = BOOKED[kind]["request"]
        session.last_fired, session.stage = {"intent": kind, "slots": request}, "booked"
        session.history.append({"role": "assistant", "content": f"Booked: {BOOKED[kind]['id']}."})
        return BOOKED[kind]
    session.intent, session.slots = start["intent"], dict(start["slots"])
    session.prefs.update(start.get("prefs", {}))
    session.offered = start.get("offered", False)
    session.skipped = ["passengers", "time", "budget_inr", "diet", "spice", "payment"]
    result = advance(session, Step("ask_followup", session.intent, {}, [], 1.0, "start"))
    assert result.stage == start["stage"], f"the case starts at {result.stage}, not {start['stage']}"
    session.history.append({"role": "assistant", "content": result.question})
    return None


def check(case: dict, result: Step, fires: int) -> bool:
    ok = result.intent == case["expected_intent"] and case["expected_action"] in ("*", result.action)
    for key, got in (("expected_fires", fires), ("expected_stage", result.stage),
                     ("expected_cancel", bool(result.cancel))):
        ok = ok and case.get(key, got) == got
    for slot, wanted in case.get("expected_slots", {}).items():
        got = result.slots.get(slot)
        ok = ok and got is not None and (wanted == "*" or str(got).lower() == str(wanted).lower())
    return ok


async def run_case(case: dict, decide) -> dict:
    session = Session()
    booking = begin(session, case["start"]) if "start" in case else None
    result, fires, decision = None, 0, None
    for text in case["turns"]:
        session.history.append({"role": "user", "content": text})
        decision = await decide(session.state(), session.history)
        result = step(session, decision, **({"ride" if booking["kind"] == "cab_booking" else "order": booking}
                                            if booking else {}))
        fires = len(result.fires) + (result.action == "handoff")
        # The real reply comes from Sarvam; the server's own question stands in for it.
        session.history.append({"role": "assistant",
                                "content": result.question or result.hint or f"Done: {result.action}"})
    return {**case, "got_intent": result.intent, "got_action": result.action, "got_fires": fires,
            "got_stage": result.stage, "got_move": decision and decision.user_move,
            "slots": result.slots, "ok": check(case, result, fires)}


def report(results: list[dict], fallbacks: int, seconds: float) -> str:
    def pct(rows):
        return f"{sum(r['ok'] for r in rows)}/{len(rows)} ({100 * sum(r['ok'] for r in rows) / len(rows):.0f}%)"

    by_intent, by_lang = defaultdict(list), defaultdict(list)
    for r in results:
        by_intent[r["expected_intent"]].append(r)
        by_lang[r["lang"]].append(r)
    handoff = by_intent.get("human_handoff", [])
    overall = sum(r["ok"] for r in results) / len(results)
    handoff_rate = sum(r["ok"] for r in handoff) / len(handoff) if handoff else 1.0
    passed = overall >= OVERALL_TARGET and handoff_rate >= HANDOFF_TARGET
    lines = [f"Routing eval {dt.datetime.now():%Y-%m-%d %H:%M} · model {config.GROQ_MODEL}"
             f" · {len(results)} cases · {seconds:.0f} s · fallback used {fallbacks} times",
             f"Overall: {pct(results)}  (target ≥ 90%)",
             f"Explicit human handoff: {pct(handoff) if handoff else 'n/a'}  (target 100%)",
             "", "By intent:"]
    lines += [f"  {k:<20} {pct(v)}" for k, v in sorted(by_intent.items())]
    lines += ["", "By language:"] + [f"  {k:<20} {pct(v)}" for k, v in sorted(by_lang.items())]
    failures = [r for r in results if not r["ok"]]
    lines += ["", f"Failures: {len(failures)}"]
    for r in failures:
        lines.append(f"  {r['id']} {r['turns']} → expected {r['expected_intent']}/{r['expected_action']},"
                     f" got {r['got_intent']}/{r['got_action']} stage={r['got_stage']} move={r['got_move']}"
                     f" fires={r['got_fires']} slots={json.dumps(r['slots'], ensure_ascii=False)}")
    lines += ["", "RESULT: " + ("PASS" if passed else "FAIL")]
    return "\n".join(lines)


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("ids", nargs="*", help="only run these case ids")
    parser.add_argument("--gap", type=float, default=8.0, help="seconds between Groq calls")
    parser.add_argument("--cases", default=str(CASES), help="JSONL file of cases")
    parser.add_argument("--model", default=config.GROQ_MODEL, help="Groq model to evaluate")
    parser.add_argument("--only", action="store_true", help="never use the fallback model")
    parser.add_argument("--report", default=None, help="report file name under logs/")
    args = parser.parse_args()
    if not config.GROQ_API_KEY:
        print("GROQ_API_KEY is not set (.env).", file=sys.stderr)
        return 2
    config.GROQ_MODEL = args.model
    if args.only:
        config.GROQ_FALLBACK_MODEL = args.model
    cases = [json.loads(line) for line in Path(args.cases).read_text(encoding="utf-8").splitlines() if line.strip()]
    if args.ids:
        cases = [c for c in cases if c["id"] in args.ids]
    counter = _Fallbacks()
    logging.getLogger("app.decider").addHandler(counter)
    start = time.time()
    results, pace, stopped = [], Pace(args.gap), False
    for case in cases:
        try:
            r = await run_case(case, pace.decide)
        except GroqStopped:
            print(f"Groq stopped answering. Not run: {' '.join(c['id'] for c in cases[len(results):])}", file=sys.stderr)
            stopped = True
            break
        print(("ok  " if r["ok"] else "FAIL") + f" {r['id']} {r['got_intent']}/{r['got_action']}", flush=True)
        results.append(r)
    if not results:
        return 2
    text = report(results, counter.count, time.time() - start)
    print("\n" + text)
    if not args.ids and not stopped:
        config.LOG_DIR.mkdir(exist_ok=True)
        path = config.LOG_DIR / (args.report or f"eval_{dt.date.today():%Y-%m-%d}.txt")
        path.write_text(text + "\n", encoding="utf-8")
        print(f"\nSaved {path.relative_to(ROOT)}")
    return 2 if stopped else 0 if text.endswith("PASS") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
