"""Record the guided demo (static/replays/guided.json) from one live conversation.

The customer's lines are spoken by a Sarvam voice and go through the same path as a call: Sarvam
STT, Groq, the server's rules, Sarvam chat and TTS. Each turn must land on the stage written next
to its line, or the recording stops there. Playing the file back needs no keys and no API calls.

    OFFLINE=0 python scripts/record_guided.py                 # about 15 Groq calls, about ₹6.50
    OFFLINE=0 python scripts/record_guided.py --lang hinglish --out data/voice_hinglish.json   # a check, not the demo

Every good turn is kept in data/<name of --out>_partial.json, and running again goes on from there; delete that
file to start over. Needs ffmpeg, which turns the audio into small MP3s. Exit code 0: saved, 1: the
conversation went another way, 2: could not run.
"""

import argparse
import asyncio
import base64
import datetime as dt
import io
import json
import subprocess
import sys
import time
import uuid
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

from app import budget, config, decider, pipeline, sarvam  # noqa: E402

CUSTOMER = "dev_en_conversational"  # not the agent's voice
MAX_SPEND_INR = 10
OUT = ROOT / "static" / "replays" / "guided.json"
GROQ_WAITS = (20, 40)  # seconds to wait when Groq refuses; a per-minute limit clears by then

# (what the customer says, the stage it must lead to)
LINES = [
    ("Hi, I need a cab from Indiranagar to the airport. We're two people with one bag.", "collecting"),
    ("Right now, please.", "collecting"),
    ("My budget is one thousand rupees.", "quoting"),
    ("I'll take the mini.", "offering"),
    ("No, thanks.", "confirming"),
    ("Hmm, that's too expensive.", "offering"),
    ("Yes, switch me to the auto.", "confirming"),
    ("Yes, book it.", "booked"),
    ("I'm also hungry. What's good for a vegetarian? I'm allergic to nuts.", "quoting"),
    ("The pav bhaji from Chaat Junction, please.", "collecting"),
    ("Medium spicy, and my budget is three hundred rupees.", "offering"),
    ("Yes, add that.", "collecting"),
    ("I'll pay by UPI. No note.", "confirming"),
    ("Yes, place the order.", "booked"),
    ("Thanks. Now I'd like to talk to a real person.", "handoff"),
]

# The same conversation in Hinglish: one line for each of LINES, leading to the same stage.
HINGLISH = [
    "Mujhe Indiranagar se airport tak cab chahiye. Hum do log hain aur ek bag hai.",
    "Abhi chahiye.",
    "Mera budget ek hazaar rupaye hai.",
    "Mini theek hai, wahi chahiye.",
    "Nahi, rehne do.",
    "Yeh toh bahut mehenga hai.",
    "Haan, auto kar do.",
    "Haan, book kar do.",
    "Mujhe bhookh bhi lagi hai. Vegetarian mein kya accha hai? Mujhe nuts se allergy hai.",
    "Chaat Junction se pav bhaji de do.",
    "Medium spicy, aur mera budget teen sau rupaye hai.",
    "Haan, woh bhi add kar do.",
    "UPI se payment hoga. Koi note nahi.",
    "Haan, order place kar do.",
    "Ab mujhe kisi insaan se baat karni hai.",
]
# language: (lines, the language and voice the customer speaks with)
SCRIPTS = {"english": (LINES, "en-IN", CUSTOMER),
           "hinglish": ([(said, stage) for said, (_, stage) in zip(HINGLISH, LINES, strict=True)],
                        "hinglish", "ritu_hi_customer")}


def mp3(audio_b64: str) -> str:
    done = subprocess.run(["ffmpeg", "-v", "error", "-i", "pipe:0", "-ac", "1", "-b:a", "48k", "-f", "mp3", "pipe:1"],
                          input=base64.b64decode(audio_b64), capture_output=True, check=True)
    return base64.b64encode(done.stdout).decode()


def seconds(wav: bytes) -> float:
    with wave.open(io.BytesIO(wav)) as w:
        return w.getnframes() / w.getframerate()


async def turn(session_id: str, line: str, state: str | None, language: str, voice: str) -> dict:
    """One spoken turn, as /api/voice runs it."""
    said = await sarvam.tts(session_id, line, language, speaker=voice)
    wav = base64.b64decode(said)
    started = time.perf_counter()
    heard = await sarvam.stt(session_id, wav, "speech.wav", "audio/wav", seconds(wav))
    stt_ms = int((time.perf_counter() - started) * 1000)
    out = await pipeline.run_turn(session_id, heard["transcript"], language=heard["language_code"], speak=True,
                                  stt_ms=stt_ms, started=started, state=state)
    return {**out, "customer_audio": mp3(said), "audio": out["audio"] and mp3(out["audio"]),
            "at": int(time.time() * 1000), "voice": True}


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--gap", type=float, default=35.0, help="seconds between turns, for Groq's per-minute limit")
    parser.add_argument("--model", help="use only this Groq model; its daily limit is separate from the others'")
    parser.add_argument("--keep", type=int, help="go on from this turn of an unfinished recording, to redo what follows")
    parser.add_argument("--lang", choices=SCRIPTS, default="english", help="the language the customer speaks")
    parser.add_argument("--out", type=Path, help="the file to write; needed for anything but English")
    args = parser.parse_args()
    if args.lang != "english" and not args.out:
        parser.error("--out is needed with --lang, so the check doesn't replace the English demo")
    args.out = args.out or OUT
    partial = ROOT / "data" / f"{args.out.stem}_partial.json"  # holds the session secret, so never in the repo
    lines, language, voice = SCRIPTS[args.lang]
    if args.model:
        config.GROQ_MODEL = config.GROQ_FALLBACK_MODEL = args.model
    if not config.GROQ_API_KEY or config.OFFLINE:
        print("Needs GROQ_API_KEY and SARVAM_API_KEY in .env, and OFFLINE=0.", file=sys.stderr)
        return 2

    answered, waited = True, 0.0
    real = decider.decide

    async def decide(state, history):  # so a Groq failure isn't mistaken for a request for a person
        nonlocal answered, waited
        waited = 0.0
        for wait in GROQ_WAITS:
            if decision := await real(state, history):
                return decision
            await asyncio.sleep(wait)
            waited += wait
        decision = await real(state, history)
        answered = decision is not None
        return decision

    decider.decide = decide
    run = {"session_id": f"guided-{uuid.uuid4().hex[:8]}", "secret": config.SESSION_SECRET, "states": [],
           "spent_inr": 0.0, "turns": []}
    if partial.exists():
        run = json.loads(partial.read_text(encoding="utf-8"))
        config.SESSION_SECRET = run["secret"]
        if args.keep is not None:
            run["turns"], run["states"] = run["turns"][:args.keep], run["states"][:args.keep]
        print(f"Going on after turn {len(run['turns'])}.")
    session_id, turns = run["session_id"], run["turns"]
    before = budget.ledger.total - run["spent_inr"]
    for n, (line, expected) in list(enumerate(lines))[len(turns):]:
        if n:
            await asyncio.sleep(args.gap)
        if budget.ledger.total - before > MAX_SPEND_INR:
            print("Stopped: spent too much.", file=sys.stderr)
            return 1
        try:
            out = await turn(session_id, line, run["states"][-1] if run["states"] else None,
                             language, voice)
        except (sarvam.Unavailable, budget.BudgetStop) as e:
            print(f"Sarvam stopped answering: {e!r}", file=sys.stderr)
            return 2
        if not answered:
            print("Groq stopped answering, most likely its daily limit.", file=sys.stderr)
            return 2
        timings = next(e for e in out["events"] if e.get("type") == "timings")
        for key in ("groq_ms", "total_ms"):  # this script's waiting is not part of the turn
            timings[key] -= int(waited * 1000)
        stage = "handoff" if out["action"] == "handoff" else out["view"]["stage"]
        print(f"{n + 1:2} {stage:10} C: {out['transcript']}\n{'':14}A: {out['reply']}", flush=True)
        if stage != expected or not out["audio"] or timings["chat_ms"] is None:
            print(f"Expected {expected}, with a spoken reply written by Sarvam.", file=sys.stderr)
            return 1
        run["states"].append(out.pop("state"))  # signed, and a replay never talks to the server
        turns.append(out)
        run["spent_inr"] = budget.ledger.total - before
        partial.write_text(json.dumps(run, ensure_ascii=False), encoding="utf-8")
    args.out.write_text(json.dumps({"version": 2, "title": "Guided demo", "saved": dt.datetime.now(dt.UTC).isoformat(),
                                    "session_id": session_id, "turns": turns}, ensure_ascii=False), encoding="utf-8")
    partial.unlink()
    print(f"\nSaved {args.out} ({args.out.stat().st_size / 1e6:.1f} MB), "
          f"₹{budget.ledger.total - before:.2f} of Sarvam credits")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
