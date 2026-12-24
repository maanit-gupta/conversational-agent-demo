"""IntentDetector: rule, regex, synonym, fuzzy, and context-aware intent scoring."""

import difflib
import re
from dataclasses import dataclass

from app.local_engine.config import DEFAULT_CONFIG, INTENT_PHRASES, ConversationConfig
from app.local_engine.normalizer import TextNormalizer


@dataclass(frozen=True)
class IntentResult:
    intent: str
    confidence: float
    matched: str = ""
    candidates: tuple[tuple[str, float], ...] = ()


# Precompiled high-signal regex patterns for flexible phrasing.
_REGEX_RULES: tuple[tuple[str, re.Pattern[str], float], ...] = (
    ("human_handoff", re.compile(
        r"\b(human|real\s+person|live\s+agent|customer\s+(support|care)|representative|manager|"
        r"talk\s+to\s+(someone|a\s+person|an?\s+agent|human|support)|"
        r"speak\s+(to|with)\s+(a\s+)?(human|person|agent|support|someone)|"
        r"connect\s+(me\s+)?(with|to)\s+(customer\s+)?(support|agent|human|person)|"
        r"agent\s+se\s+baat|insaan\s+se\s+baat|emergency|unsafe|police|ambulance)\b", re.I), 0.96),
    ("tracking", re.compile(
        r"\b(where\s+is\s+my|where'?s\s+my|track(\s+my)?|status\s+of|order\s+status|ride\s+status|"
        r"kab\s+aayeg[ai]|kaha[n]?\s+hai)\b", re.I), 0.93),
    ("conflict_resolution", re.compile(
        r"\b(refund|complain\w*|dispute|wrong\s+(order|item)|came\s+cold|was\s+cold|missing\s+item|"
        r"rude\s+driver|driver\s+was\s+rude|overcharg\w*|double\s+charg\w*|never\s+(came|arrived)|"
        r"not\s+deliver\w*|late\s+deliver\w*|shikayat|paise\s+wapas)\b", re.I), 0.92),
    ("price_objection", re.compile(
        r"\b(too\s+(expensive|costly|much|pricey|high)|anything\s+cheaper|something\s+cheaper|"
        r"cheaper\s+(option|one|cab|ride|food|dish)?|reduce\s+(the\s+)?price|lower\s+(the\s+)?price|"
        r"less\s+price|something\s+affordable|more\s+affordable|outside\s+(my\s+)?budget|"
        r"out\s+of\s+budget|over\s+(my\s+)?budget|can'?t\s+afford|mehenga(\s+hai)?|"
        r"kuch\s+sasta|sasta\s+dikhao|bahut\s+mehenga|kam\s+price)\b", re.I), 0.92),
    ("cheapest_request", re.compile(
        r"\b(cheapest|lowest\s+(fare|price)|minimum\s+fare|least\s+expensive|sabse\s+sasta|sabse\s+kam)\b", re.I), 0.92),
    ("upgrade_request", re.compile(
        r"\b(upgrade(\s+me|\s+to)?|better\s+(car|cab)|bigger\s+(car|cab)|badi\s+(car|gaadi))\b", re.I), 0.90),
    ("downgrade_request", re.compile(
        r"\b(downgrade(\s+me|\s+to)?|smaller\s+(car|cab)|chhoti\s+(car|gaadi))\b", re.I), 0.90),
    ("cancellation", re.compile(
        r"\b(cancel(\s+it|\s+that|\s+my\s+\w+|\s+the\s+\w+|\s+booking|\s+order|\s+cab|\s+ride)?|"
        r"don'?t\s+book|stop\s+booking|never\s*mind|forget\s+it|mat\s+karo|rehne\s+do|कैंसल|रद्द)\b", re.I), 0.90),
    ("recommendation_request", re.compile(
        r"\b(what'?s\s+good|what\s+is\s+good|recommend\w*|suggest\w*|what\s+should\s+i\s+(eat|order)|"
        r"best\s+dish|popular\s+dish|show\s+(me\s+)?menu|kya\s+accha|kuch\s+accha|क्या\s+अच्छा)\b", re.I), 0.90),
    ("clarification_request", re.compile(
        r"\b(is\s+it\s+(spicy|hot|veg|vegan)|how\s+spicy|does\s+it\s+(have|contain)|"
        r"how\s+much\s+(is|for|does)|what\s+is\s+the\s+fare|price\s+of|kitna\s+(hai|teekha)|kitne\s+ka)\b", re.I), 0.88),
    ("cab_booking", re.compile(
        r"\b(cab|taxi|ride|uber|ola|auto|rickshaw|pick\s*(?:me\s+)?up|drop\s+me|mini|sedan|suv|wagonr|innova|aura|bajaj)\b", re.I), 0.86),
    ("food_ordering", re.compile(
        r"\b(order\s+food|hungry|food|khana|bhookh?|biryani|dosa|idli|pav\s+bhaji|pani\s+puri|"
        r"chole\s+bhature|samosa|paneer|naan|lassi|chaas|nimbu\s+pani|jalebi|pizza|coffee|"
        r"butter\s+chicken|dal\s+makhani|gulab\s+jamun|phirni|raita|kesari|lemonade|sharbat|"
        r"chicken\s+65|tandoori|chaat\s+junction|udupi\s+sagar|punjabi\s+tadka|nawabi|tandoor\s+express|"
        r"vegetarian|veg\b|nonveg|allerg\w*|mild|medium|hot|spicy|dinner|lunch|breakfast)\b", re.I), 0.85),
    ("change_selection", re.compile(
        r"\b(change|instead|actually|modify|update|replace|remove|take\s+off|hata\s+do|badal\s+do)\b", re.I), 0.78),
    ("greeting", re.compile(
        r"^\W*(hi+|hello+|hey+(\s+there)?|hola|namaste|namaskar|good\s+(morning|afternoon|evening)|gm|sup|yo|"
        r"kaise\s+ho|kya\s+haal\s+hai|नमस्ते|नमस्कार|हैलो|हेलो|हाय)\W*$", re.I), 0.96),
    ("acknowledgement", re.compile(
        r"^\W*(thanks?|thank\s+you|shukriya|dhanyawa?d|got\s+it|great|awesome|cool|nice|"
        r"understood|noted|perfect|धन्यवाद|शुक्रिया)\W*$", re.I), 0.94),
    ("goodbye", re.compile(
        r"^\W*(bye+|goodbye|good\s+bye|see\s+you|cya|alvida|take\s+care|अलविदा|बाय|"
        r"(?:no|nope|nah)[,\s]+(?:thank\s+you|thanks?)(?:\s+(?:then|anyway|for\s+now|bye))?|"
        r"that'?s\s+all(?:[,\s]+(?:for\s+now|thanks?|thank\s+you|bye+|goodbye))*|nothing\s+else(?:[,\s]+(?:thanks?|bye+|goodbye))*|"
        r"i'?m\s+(?:good|all\s+good|done)(\s+thanks?)?|all\s+good[,\s]+(?:thanks?|bye)|"
        r"(?:ok|okay|theek\s+hai|thik\s+hai)[,\s]+(?:bye+|thanks?|thank\s+you)|(?:thanks?|thank\s+you)[,\s]+(?:bye+|goodbye)|"
        r"no\s+need(\s+thanks?|\s+thank\s+you)?|"
        r"leave\s+it(\s+then)?|bas\s+itna\s+hi|nahi\s+chahiye|rehne\s+do|end\s+(?:the\s+)?call|hang\s+up)\W*$", re.I), 0.96),
    ("accept", re.compile(
        r"^\W*(yes|yeah|yep|yup|sure(\s*,?\s*go\s+ahead)?|ok|okay|alright|fine|go\s+ahead|book\s+it|"
        r"place\s+(the\s+)?order|confirm(ed)?|do\s+it|please\s+do|sounds\s+good|"
        r"yes\s+please|add\s+(it|that)|yes\s+switch|switch\s+me|keep\s+it|"
        r"haan(\s+ji|\s+kar\s*do)?|han|haa|ha|ji(\s+haan)?|theek\s+hai|thik\s+hai|kar\s+do|kardo|"
        r"हाँ|हां|जी|ठीक\s+है|कर\s+दो)\W*$", re.I), 0.93),
    ("reject", re.compile(
        r"^\W*(no|nope|nah|no\s+thanks?|no\s+thank\s+you|not\s+now|skip(\s+it)?|"
        r"i'?ll\s+pass|pass|leave\s+it|nahi(\s+chahiye)?|nahin|nhi|na|नहीं|नही)\W*$", re.I), 0.93),
)

_YES_PREFIX = re.compile(r"^\W*(yes|yeah|yep|sure|ok|okay|haan|han|ji)\b", re.I)
_NO_PREFIX = re.compile(r"^\W*(no|nope|nah|nahi|nahin|not now)\b", re.I)


class IntentDetector:
    """Detect user intent locally with confidence scores and fuzzy fallback."""

    def __init__(
        self,
        normalizer: TextNormalizer | None = None,
        config: ConversationConfig = DEFAULT_CONFIG,
        phrases: dict[str, tuple[str, ...]] | None = None,
    ) -> None:
        self.normalizer = normalizer or TextNormalizer()
        self.config = config
        self.phrases = phrases if phrases is not None else INTENT_PHRASES
        # Flat lookup for fuzzy matching short phrases.
        self._phrase_index: dict[str, str] = {}
        for intent, items in self.phrases.items():
            for item in items:
                if len(item) >= 4:
                    self._phrase_index[item.lower()] = intent

    def detect(
        self,
        text: str,
        *,
        current_intent: str | None = None,
        stage: str | None = None,
        ask_key: str | None = None,
    ) -> IntentResult:
        """Score intents using exact/regex rules, fuzzy matching, and dialogue context."""
        norm = self.normalizer.normalize(text)
        if not norm:
            return IntentResult("unknown", 0.0)

        scores: dict[str, float] = {}
        matched_by: dict[str, str] = {}

        # 1. Exact phrase match (strongest signal).
        for intent, items in self.phrases.items():
            for phrase in items:
                if norm == phrase:
                    scores[intent] = max(scores.get(intent, 0.0), 0.98)
                    matched_by[intent] = phrase
                    break

        # 2. Precompiled regex patterns.
        for intent, pattern, weight in _REGEX_RULES:
            m = pattern.search(norm)
            if m and weight > scores.get(intent, 0.0):
                scores[intent] = weight
                matched_by[intent] = m.group(0)

        # 3. Handle combined "yes, add that" / "yes, switch to auto" / "no thanks, skip".
        if stage in ("offering", "confirming") and current_intent in ("cab_booking", "food_ordering"):
            if _YES_PREFIX.match(norm) and "price_objection" not in scores and "cancellation" not in scores:
                # "yes, switch to auto" should stay accept/switch if not rejecting.
                scores["accept"] = max(scores.get("accept", 0.0), 0.95)
                matched_by["accept"] = norm[:24]
            elif _NO_PREFIX.match(norm) and "price_objection" not in scores:
                scores["reject"] = max(scores.get("reject", 0.0), 0.95)
                matched_by["reject"] = norm[:24]

        # 3b. Context-aware farewell: "No thanks" during an upsell/add-on offer declines
        # that offer ONLY; outside an offer (or when saying goodbye / "that's all" /
        # "no, thank you then"), treat as conversation termination.
        if "goodbye" in scores and stage == "offering" and re.match(r"^\W*(?:no|nope|nah)[,\s]+(?:thank\s+you|thanks?)\W*$", norm, re.I):
            scores.pop("goodbye", None)
            scores["reject"] = max(scores.get("reject", 0.0), 0.95)
            matched_by["reject"] = norm
        if "goodbye" in scores and ("cab_booking" in scores or "food_ordering" in scores or "change_selection" in scores):
            # e.g. "No thanks, can you order food instead?" or "No, I want a sedan."
            scores.pop("goodbye", None)
        if "goodbye" in scores and scores["goodbye"] >= 0.90:
            return IntentResult("goodbye", scores["goodbye"], matched_by.get("goodbye", ""))
        if "human_handoff" in scores and scores["human_handoff"] >= 0.85:
            return IntentResult("human_handoff", scores["human_handoff"], matched_by.get("human_handoff", ""))
        if "conflict_resolution" in scores and scores["conflict_resolution"] >= 0.85:
            return IntentResult("conflict_resolution", scores["conflict_resolution"], matched_by.get("conflict_resolution", ""))
        if "tracking" in scores and scores["tracking"] >= 0.85:
            return IntentResult("tracking", scores["tracking"], matched_by.get("tracking", ""))

        # If both cab and food are mentioned, pick whichever appears first unless one is stronger.
        if scores.get("cab_booking", 0) >= 0.85 and scores.get("food_ordering", 0) >= 0.85:
            # Prefer explicit domain trigger over incidental word (e.g. "order" or "hot").
            cab_pos = norm.find(matched_by.get("cab_booking", ""))
            food_pos = norm.find(matched_by.get("food_ordering", ""))
            if cab_pos != -1 and (food_pos == -1 or cab_pos < food_pos):
                scores["cab_booking"] = 0.91
            else:
                scores["food_ordering"] = 0.91

        # Context boost: if mid-question and short answer doesn't match a new intent, keep current domain.
        if not scores and current_intent in ("cab_booking", "food_ordering") and ask_key:
            return IntentResult(current_intent, 0.82, f"context:{ask_key}")

        # 5. Fuzzy phrase fallback when no rule fired.
        if not scores:
            close = difflib.get_close_matches(norm, self._phrase_index.keys(), n=1, cutoff=self.config.fuzzy_cutoff)
            if close:
                intent = self._phrase_index[close[0]]
                ratio = difflib.SequenceMatcher(None, norm, close[0]).ratio()
                conf = round(min(0.85, max(0.50, ratio * 0.88)), 2)
                return IntentResult(intent, conf, f"fuzzy:{close[0]}")

            # Token-level fuzzy check for slightly misspelled commands (len >= 5 avoids "book"->"bhook").
            for tok in self.normalizer.tokens(norm):
                if len(tok) < 5:
                    continue
                hit = difflib.get_close_matches(tok, self._phrase_index.keys(), n=1, cutoff=0.86)
                if hit:
                    intent = self._phrase_index[hit[0]]
                    scores[intent] = max(scores.get(intent, 0.0), 0.62)
                    matched_by[intent] = f"fuzzy_tok:{tok}->{hit[0]}"

        if not scores:
            return IntentResult("unknown", 0.25)

        ranked = sorted(scores.items(), key=lambda kv: -kv[1])
        best_intent, best_score = ranked[0]
        return IntentResult(best_intent, round(best_score, 2), matched_by.get(best_intent, ""), tuple(ranked[:3]))
