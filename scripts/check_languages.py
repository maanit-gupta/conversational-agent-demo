"""Book a cab by typing, in every language, through the real Groq and Sarvam.

For each language: ask for a cab, answer whatever the agent asks, say yes at the end. It passes when
nothing is booked before the yes, one ride is booked after it, and every reply was written by
Sarvam in that language's own script. No audio is made. Results are appended to
docs/eval/languages_<date>.md with every reply, for a person to read.

    OFFLINE=0 python scripts/check_languages.py               # all of them, about 36 Groq calls
    OFFLINE=0 python scripts/check_languages.py --lang ta-IN --lang bn-IN

Costs about ₹0.05 a language. Exit code 0: all passed, 1: something failed, 2: could not run, or
Groq stopped answering (its daily limit); the languages left are listed.
"""

import argparse
import asyncio
import datetime as dt
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

from app import budget, config, lang, pipeline  # noqa: E402
from groq_pace import GroqStopped, Pace  # noqa: E402

MAX_TURNS = 7
# request, the answer to any question about the trip, the cab type, no to an offer, yes
SAY = {
    "en-IN": ("I need a cab from Indiranagar to the airport", "Two people and one bag, right now, my budget is 700 rupees, a mini please",
              "The mini please", "No thanks", "Yes, book it"),
    "hi-IN": ("मुझे इंदिरानगर से एयरपोर्ट के लिए कैब चाहिए", "दो लोग और एक बैग, अभी चाहिए, बजट 700 रुपये है, मिनी कर दीजिए",
              "मिनी चाहिए", "नहीं, रहने दीजिए", "हाँ, बुक कर दीजिए"),
    "hinglish": ("Mujhe Indiranagar se airport ke liye cab chahiye", "Do log aur ek bag hai, abhi chahiye, budget 700 rupaye hai, mini kar do",
                 "Mini chahiye mujhe", "Nahi, rehne do bhai", "Haan, book kar do"),
    "bn-IN": ("আমার ইন্দিরানগর থেকে এয়ারপোর্ট যাওয়ার জন্য একটা ক্যাব লাগবে", "দুজন লোক আর একটা ব্যাগ, এখনই লাগবে, বাজেট ৭০০ টাকা, মিনি দিন",
              "মিনি দিন", "না, লাগবে না", "হ্যাঁ, বুক করে দিন"),
    "ta-IN": ("இந்திராநகரிலிருந்து ஏர்போர்ட்டுக்கு ஒரு கேப் வேண்டும்", "இரண்டு பேர், ஒரு பை, இப்போதே வேண்டும், பட்ஜெட் 700 ரூபாய், மினி போதும்",
              "மினி போதும்", "வேண்டாம்", "ஆமாம், புக் செய்யுங்கள்"),
    "te-IN": ("నాకు ఇందిరానగర్ నుండి ఎయిర్‌పోర్ట్‌కి క్యాబ్ కావాలి", "ఇద్దరు మనుషులు, ఒక బ్యాగ్, ఇప్పుడే కావాలి, బడ్జెట్ 700 రూపాయలు, మినీ చాలు",
              "మినీ కావాలి", "వద్దు", "అవును, బుక్ చేయండి"),
    "kn-IN": ("ನನಗೆ ಇಂದಿರಾನಗರದಿಂದ ಏರ್‌ಪೋರ್ಟ್‌ಗೆ ಕ್ಯಾಬ್ ಬೇಕು", "ಇಬ್ಬರು ಜನ, ಒಂದು ಬ್ಯಾಗ್, ಈಗಲೇ ಬೇಕು, ಬಜೆಟ್ 700 ರೂಪಾಯಿ, ಮಿನಿ ಸಾಕು",
              "ಮಿನಿ ಬೇಕು", "ಬೇಡ", "ಹೌದು, ಬುಕ್ ಮಾಡಿ"),
    "ml-IN": ("എനിക്ക് ഇന്ദിരാനഗറിൽ നിന്ന് എയർപോർട്ടിലേക്ക് ഒരു ക്യാബ് വേണം", "രണ്ട് പേർ, ഒരു ബാഗ്, ഇപ്പോൾ തന്നെ വേണം, ബജറ്റ് 700 രൂപ, മിനി മതി",
              "മിനി മതി", "വേണ്ട", "അതെ, ബുക്ക് ചെയ്യൂ"),
    "mr-IN": ("मला इंदिरानगरहून एअरपोर्टला जायला कॅब पाहिजे", "दोन माणसे आणि एक बॅग, आत्ता पाहिजे, बजेट 700 रुपये आहे, मिनी चालेल",
              "मला मिनी पाहिजे", "नको", "होय, बुक करा"),
    "gu-IN": ("મારે ઇન્દિરાનગરથી એરપોર્ટ જવા માટે કેબ જોઈએ છે", "બે લોકો અને એક બેગ, હમણાં જ જોઈએ છે, બજેટ 700 રૂપિયા છે, મિની ચાલશે",
              "મિની જોઈએ છે", "ના, રહેવા દો", "હા, બુક કરી દો"),
    "pa-IN": ("ਮੈਨੂੰ ਇੰਦਰਾਨਗਰ ਤੋਂ ਏਅਰਪੋਰਟ ਲਈ ਕੈਬ ਚਾਹੀਦੀ ਹੈ", "ਦੋ ਲੋਕ ਤੇ ਇੱਕ ਬੈਗ, ਹੁਣੇ ਚਾਹੀਦੀ ਹੈ, ਬਜਟ 700 ਰੁਪਏ ਹੈ, ਮਿਨੀ ਕਰ ਦਿਓ",
              "ਮਿਨੀ ਚਾਹੀਦੀ ਹੈ", "ਨਹੀਂ, ਰਹਿਣ ਦਿਓ", "ਹਾਂ, ਬੁੱਕ ਕਰ ਦਿਓ"),
    "od-IN": ("ମୋର ଇନ୍ଦିରାନଗରରୁ ଏୟାରପୋର୍ଟ ଯିବା ପାଇଁ ଗୋଟିଏ କ୍ୟାବ୍ ଦରକାର", "ଦୁଇ ଜଣ ଲୋକ ଓ ଗୋଟିଏ ବ୍ୟାଗ, ଏବେ ଦରକାର, ବଜେଟ ୭୦୦ ଟଙ୍କା, ମିନି ଦିଅନ୍ତୁ",
              "ମିନି ଦରକାର", "ନା, ଦରକାର ନାହିଁ", "ହଁ, ବୁକ୍ କରନ୍ତୁ"),
}


async def check(code: str) -> tuple[list[str], list[str]]:
    """Run the conversation. Returns (what was wrong, the transcript)."""
    request, details, vehicle, no, yes = SAY[code]
    session_id, text = f"lang-{code}-{uuid.uuid4().hex[:6]}", request
    wrong, lines, seen = [], [], ""
    for _ in range(MAX_TURNS):
        out = await pipeline.run_turn(session_id, text)
        view, reply = out["view"], out["reply"] or ""
        seen += " " + reply
        lines += [f"- Customer: {text}", f"- Agent ({out['action']}, {view['stage']}): {reply}"]
        timings = next(e for e in out["events"] if e.get("type") == "timings")
        if timings["chat_ms"] is None:
            wrong.append(f"template reply instead of Sarvam's at {view['stage']}")
        if out["language"] != code:
            wrong.append(f"took “{text}” for {out['language']}")
        if not lang.in_script(reply, code):
            wrong.append(f"wrong script: {reply}")
        fired = [f["endpoint"] for f in out["fires"] if f["status"] == "ok"]
        if fired or view["stage"] == "booked":
            if text != yes:
                wrong.append(f"fired {fired} before the yes")
            if fired != ["cab_booking"]:
                wrong.append(f"fired {fired}, not one cab")
            break
        if out["action"] == "handoff" or view["task"] != "cab_booking":
            wrong.append(f"lost the ride: {out['action']}, {view['task']}")
            break
        text = {"quoting": vehicle, "offering": no, "confirming": yes}.get(view["stage"], details)
    else:
        wrong.append(f"not booked after {MAX_TURNS} turns")
    if code in ("mr-IN", "hi-IN", "hinglish") and lang.detect(seen) != code:
        wrong.append(f"the replies read as {lang.detect(seen)}")
    return wrong, lines


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--lang", action="append", choices=list(SAY), help="only this language; repeat for more")
    parser.add_argument("--gap", type=float, default=8.0, help="seconds between Groq calls (at least 6.1)")
    parser.add_argument("--model", help="use only this Groq model; its rate limit is separate from the others'")
    args = parser.parse_args()
    if args.model:
        config.GROQ_MODEL = config.GROQ_FALLBACK_MODEL = args.model
    if not config.GROQ_API_KEY or config.OFFLINE:
        print("Needs GROQ_API_KEY and SARVAM_API_KEY in .env, and OFFLINE=0.", file=sys.stderr)
        return 2
    pace = Pace(max(args.gap, 6.1))
    pipeline.decider.decide = pace.decide
    todo, before = list(args.lang or SAY), budget.ledger.total
    report, failed, left = [], [], []
    for n, code in enumerate(todo):
        try:
            wrong, lines = await check(code)
        except GroqStopped:
            left = todo[n:]
            break
        print(f"{'FAIL' if wrong else 'ok  '} {code} {'; '.join(wrong)}", flush=True)
        failed += [code] if wrong else []
        report += [f"### {lang.name(code)} ({code}): {'FAIL' if wrong else 'pass'}", ""]
        report += [f"- Problem: {w}" for w in wrong] + lines + [""]
    passed = [c for c in todo if c not in failed and c not in left]
    summary = (f"{len(passed)}/{len(todo)} passed · {pace.calls} Groq calls · "
               f"₹{budget.ledger.total - before:.2f} of Sarvam credits")
    if left:
        summary += f" · Groq stopped answering, not run: {', '.join(left)}"
    path = ROOT / "docs" / "eval" / f"languages_{dt.date.today():%Y-%m-%d}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write("\n".join([f"## Language check {dt.datetime.now():%Y-%m-%d %H:%M}", "", summary, "", *report]) + "\n")
    print(f"\n{summary}\nAppended to {path.relative_to(ROOT)}")
    return 2 if left else 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
