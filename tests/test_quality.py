"""Phase 12 tests: what Sarvam is told, what it may say, and the language of every reply."""

import asyncio
import importlib.util
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config, decider, lang, phrases, sarvam
from app.decider import Decision, Slots
from app.dialogue import Session
from app.server import app
from helpers import tap, to_confirm

client = TestClient(app)
ROOT = Path(__file__).resolve().parent.parent


def say(text, sid="q"):
    return client.post("/api/turn", json={"session_id": sid, "text": text}).json()


@pytest.fixture
def chat(monkeypatch):
    """Sarvam online: replies come from .replies in order, the last one repeating."""
    class Fake:
        replies, asked = ["Sure."], []

        def handle(self, request):
            self.asked.append(json.loads(request.content))
            text = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
            return httpx.Response(200, json={"choices": [{"message": {"content": text}}], "usage": {}})

        def facts(self, n=-1):
            return json.loads(self.asked[n]["messages"][1]["content"])["turn"]

    fake, real = Fake(), httpx.AsyncClient
    fake.asked = []
    monkeypatch.setattr(config, "OFFLINE", False)
    monkeypatch.setattr(config, "SARVAM_API_KEY", "test")
    monkeypatch.setattr(sarvam.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(fake.handle), **kw))
    return fake


@pytest.fixture
def groq(monkeypatch):
    """The next decision, given by the test."""
    box = {}

    async def decide(state, history):
        return box["next"]

    def turn(text, intent, action="ask_followup", move="none", choice=None, sid="q", **slots):
        box["next"] = Decision(intent=intent, confidence=0.95, slots=Slots(**slots), missing_slots=[], action=action,
                               followup_question_hint="ask nicely", reason="t", user_move=move, choice=choice)
        return say(text, sid)

    monkeypatch.setattr(config, "GROQ_API_KEY", "test")
    monkeypatch.setattr(decider, "decide", decide)
    return turn


RIDE = dict(pickup="Koramangala", drop="Airport", time="now", vehicle="mini", passengers=2, luggage=1, budget_inr=800)


def test_sarvam_gets_the_stage_the_question_and_the_total(chat, groq):
    out = groq("a mini to the airport", "cab_booking", **RIDE)
    facts = chat.facts()
    assert out["view"]["stage"] == facts["stage"] == "confirming"
    assert facts["total_inr"] == facts["quote"]["total_inr"] == out["view"]["ride"]["fare_inr"]
    assert "Shall I book it?" in facts["question_to_ask"] and "offer" not in facts and "recommended" not in facts


def test_sarvam_gets_the_recommendation_and_the_offer(chat, groq):
    ride = {**RIDE, "vehicle": None, "budget_inr": 5000}
    groq("cab to the airport", "cab_booking", **ride)
    assert chat.facts()["stage"] == "quoting" and chat.facts()["recommended"]["id"] == "auto"
    groq("the mini", "cab_booking", **{**ride, "vehicle": "mini"})
    assert chat.facts()["stage"] == "offering" and chat.facts()["offer"]["vehicle"] == "sedan"


def test_a_price_that_is_not_ours_gets_one_retry_then_the_template(chat, groq):
    chat.replies = ["Special price for you, just ₹99!", "Okay, shall I book the mini?"]
    assert groq("a mini to the airport", "cab_booking", **RIDE)["reply"] == "Okay, shall I book the mini?"
    assert "99" in chat.asked[1]["messages"][1]["content"].split("your_last_try_was_rejected")[1]
    chat.replies = ["Only ₹99!"]
    out = groq("a mini to the airport", "cab_booking", sid="q2", **RIDE)
    assert "99!" not in out["reply"] and f"₹{out['view']['ride']['fare_inr']}" in out["reply"]


@pytest.mark.parametrize("text, language, ok", [
    ("The mini is ₹662.", "en-IN", True),
    ("The mini is ₹1,662.", "en-IN", False),
    ("The mini is 600 rupees.", "en-IN", False),
    ("The customer asked for ₹300 off, done!", "en-IN", False),  # said by the customer, not a price of ours
    ("I can't do 300, sorry.", "en-IN", True),
    ("About 35 km, at 6 pm.", "en-IN", True),
    ("মিনি ₹৬৬২।", "bn-IN", True),
    ("মিনি ₹৬৬৩।", "bn-IN", False),
    ("मिनी ₹662 में।", "bn-IN", False),
    ("The mini is ₹662.", "ta-IN", False),
])
def test_problem_checks_numbers_and_script(text, language, ok):
    facts = {"quote": {"total_inr": 662}, "customer_said": "make it 300"}
    assert (sarvam.problem(text, language, facts, []) is None) == ok


def test_no_question_when_nothing_is_left_to_ask():
    done = {"action": "fire_endpoint", "endpoints_fired": []}
    assert sarvam.problem("Booked! Shall I confirm it?", "en-IN", done, [])
    assert sarvam.problem("Booked!", "en-IN", done, []) is None
    assert sarvam.problem("Where to?", "en-IN", {**done, "question_to_ask": "Where would you like to go?"}, []) is None


def test_script_check_allows_names_in_latin():
    assert lang.in_script("Udupi Sagar से 1 Masala Dosa, क्या मैं ऑर्डर कर दूँ?", "hi-IN")
    assert lang.in_script("আপনার Maruti WagonR বুক হয়ে গেছে, ড্রাইভার আসছে।", "bn-IN")
    assert not lang.in_script("Aapki cab book ho gayi", "hi-IN")
    assert not lang.in_script("आपकी cab book हो गई", "hinglish")


@pytest.mark.parametrize("text, previous, expected", [
    ("ok", "ta-IN", "ta-IN"), ("Koramangala", "hinglish", "hinglish"), ("500", "bn-IN", "bn-IN"),
    ("ok", None, "en-IN"), ("please book me a cab", "ta-IN", "en-IN"), ("हाँ", "mr-IN", "mr-IN"),
    ("हाँ", "en-IN", "hi-IN"), ("Cash dunga main", "hinglish", "hinglish"), ("haan kar do", "en-IN", "hinglish")])
def test_short_answers_keep_the_language(text, previous, expected):
    assert lang.follow(None, text, previous) == expected


def test_button_taps_answer_in_the_customers_language():
    out = say("मुझे इंदिरानगर से एयरपोर्ट के लिए कैब चाहिए", "tap-hi")
    out = tap("tap-hi", "skip", "passengers") if out["view"]["ask"] else out
    assert out["language"] == "hi-IN" and lang.in_script(out["reply"], "hi-IN")
    say("mujhe cab chahiye from Indiranagar to airport", "tap-hg")
    out = to_confirm(tap("tap-hg", "skip", "passengers"))
    assert out["view"]["stage"] == "confirming" and "Book kar doon?" in out["reply"]
    booked = tap("tap-hg", "confirm")
    assert booked["fires"] and booked["reply"].startswith("Book ho gaya!")


def test_other_languages_fall_back_to_english():
    assert phrases.translate("Anything else?", "ta-IN") == "Anything else?"


def test_catalogue_forms_use_the_same_values():
    for english, *forms in phrases._CATALOGUE:
        names = lambda s: set(phrases.re.findall(r"\{(\w+)\}", s))
        assert all(names(form) == names(english) for form in forms), english


@pytest.mark.parametrize("no", ["नको", "வேண்டாம்", "No."])
def test_a_bare_no_ends_the_offer_even_if_groq_misses_it(chat, groq, no):
    ride = {**RIDE, "budget_inr": 5000}
    assert groq("a mini to the airport", "cab_booking", **ride)["view"]["stage"] == "offering"
    offer = chat.facts()["offer"]
    assert offer["fare_inr"] - offer["instead_of"]["fare_inr"] == offer["difference_inr"]
    out = groq(no, "cab_booking", **ride)
    assert out["view"]["stage"] == "confirming" and out["view"]["ride"]["vehicle"] == "mini" and out["fires"] == []


def test_a_cab_over_budget_is_said_before_the_yes(groq):
    out = groq("a mini to the airport", "cab_booking", **{**RIDE, "budget_inr": 500})
    over = out["view"]["ride"]["fare_inr"] - 500
    assert out["view"]["stage"] == "confirming" and f"₹{over} over your budget" in out["reply"]


def test_a_dish_groq_garbles_is_found_in_the_customers_words(groq):
    out = groq("दो मसाला डोसा, उडुपी सागर से", "food_ordering", dish="masala डोसा", quantity=2, restaurant="उडुपी सागर")
    assert [(i["name"], i["qty"]) for i in out["view"]["cart"]["lines"]] == [("Masala Dosa", 2)]


def test_a_bare_answer_is_the_whole_message():
    assert lang.bare_answer("होय") == "accept" and lang.bare_answer("no luggage") is None


@pytest.mark.parametrize("text, move", [
    ("No, thanks.", "decline"), ("No thank you", "decline"), ("Nahi ji", "decline"), ("नहीं, धन्यवाद।", "decline"),
    ("Yes, please.", "accept"), ("Haan ji!", "accept"), ("हाँ जी", "accept"),
    ("Thanks", None), ("Please", None), ("", None), ("Yes, no", None), ("No, the sedan please", None), ("Yes, but later", None),
])
def test_a_polite_yes_or_no_is_still_a_plain_answer(text, move):
    assert lang.bare_answer(text) == move


def test_no_thanks_ends_the_offer_whatever_the_model_made_of_it(groq):
    ride = dict(pickup="Indiranagar", drop="airport", time="now", passengers=2, luggage=1, budget_inr=1000)
    assert groq("the mini", "cab_booking", vehicle="mini", **ride)["view"]["stage"] == "offering"
    out = groq("No, thanks.", "cab_booking", move="none", vehicle="mini", **ride)
    assert out["view"]["stage"] == "confirming" and not out["fires"]



def test_a_fare_question_is_answered_and_changes_nothing(chat, groq):
    before = groq("a mini to the airport", "cab_booking", **RIDE)["view"]
    out = groq("how much is the sedan?", "cab_booking", move="question", choice="sedan", **{**RIDE, "vehicle": "sedan"})
    assert out["action"] == "chat" and out["fires"] == [] and out["view"] == before
    facts = chat.facts()
    assert {f["vehicle"] for f in facts["cab_fares"]} == {"auto", "mini", "sedan", "suv"}
    assert facts["question_to_ask"] == "Would you still like me to book the mini?"  # not the sedan


def test_a_fare_question_before_the_trip_is_known(groq):
    groq("cab to the airport", "cab_booking", drop="Airport")
    out = groq("how much?", "cab_booking", move="question", drop="Airport")
    assert "once I know the pickup" in out["reply"] and out["view"]["ask"]["key"] == "pickup"


def test_a_question_with_new_details_uses_them(groq):
    groq("cab to the airport", "cab_booking", drop="Airport")
    out = groq("how much from Koramangala?", "cab_booking", move="question", pickup="Koramangala", drop="Airport")
    assert out["view"]["ask"]["key"] == "passengers"


def test_small_talk_returns_to_the_open_question(groq):
    groq("a mini to the airport", "cab_booking", **RIDE)
    assert groq("nice weather", "smalltalk", "chat")["reply"] == "Would you still like me to book the mini?"


def test_the_deciders_hint_is_never_read_out(groq):
    assert "ask nicely" not in groq("hello", "smalltalk", "chat")["reply"]


def test_routing_cases_start_where_they_say():
    spec = importlib.util.spec_from_file_location("eval_routing", ROOT / "scripts" / "eval_routing.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    cases = [json.loads(line) for line in (ROOT / "tests" / "routing_cases.jsonl").read_text("utf-8").splitlines()]
    assert len({c["id"] for c in cases}) == len(cases)
    for case in cases:
        if "start" in case:
            module.begin(Session(), case["start"])


def test_language_check_covers_every_language():
    spec = importlib.util.spec_from_file_location("check_languages", ROOT / "scripts" / "check_languages.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.SAY.keys() == lang.LANGUAGES.keys()
    for code, lines in module.SAY.items():
        previous = None
        for text in lines:  # typed text carries no language code, so each line must be recognised
            previous = lang.follow(None, text, previous)
            assert previous == code, text


def test_a_hinglish_reply_is_not_shown_devanagari_lines(chat):
    chat.replies = ["Theek hai, auto book kar doon?"]
    history = [{"role": "user", "content": "Mini ठीक है"}, {"role": "assistant", "content": "Sedan chahiye?"},
               {"role": "user", "content": "नहीं रहने दो।"}]
    facts = {"customer_said": "हाँ auto कर दो", "question_to_ask": "Shall I book it?"}
    asyncio.run(sarvam.reply("q", "hinglish", facts, history))
    shown = json.loads(chat.asked[-1]["messages"][1]["content"])["recent_conversation"]
    assert [m["content"] for m in shown] == ["Sedan chahiye?"]
