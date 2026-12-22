"""Languages the agent speaks, and how to tell which one a message is in.

Sarvam STT returns a BCP-47 code with the transcript. Typed text has none, so
`detect` guesses one from the script, and from common Hindi words for Hinglish.
"""

import re

# code: (name, Bulbul v4 Flash speaker). Speakers come from the TTS API's own list.
LANGUAGES = {
    "en-IN": ("English", "simran_en_customer"),
    "hi-IN": ("Hindi", "ritu_hi_customer"),
    "hinglish": ("Hinglish", "ishita_enhi_customer"),
    "bn-IN": ("Bengali", "roopa_bn_conversational"),
    "ta-IN": ("Tamil", "gokul_ta_narration"),
    "te-IN": ("Telugu", "kavitha_te_conversation"),
    "kn-IN": ("Kannada", "chaitra_kn_conversation"),
    "ml-IN": ("Malayalam", "ishita_enhi_customer"),
    "mr-IN": ("Marathi", "ishita_mr_conversational"),
    "gu-IN": ("Gujarati", "pooja_gu_customer"),
    "pa-IN": ("Punjabi", "anand_pa_customer"),
    "od-IN": ("Odia", "ishita_enhi_customer"),
}

# Unicode blocks. Devanagari is Hindi unless Marathi words show up.
_SCRIPTS = [
    ("bn-IN", "\u0980-\u09FF"), ("pa-IN", "\u0A00-\u0A7F"), ("gu-IN", "\u0A80-\u0AFF"),
    ("od-IN", "\u0B00-\u0B7F"), ("ta-IN", "\u0B80-\u0BFF"), ("te-IN", "\u0C00-\u0C7F"),
    ("kn-IN", "\u0C80-\u0CFF"), ("ml-IN", "\u0D00-\u0D7F"), ("hi-IN", "\u0900-\u097F"),
]
_MARATHI = re.compile(r"(आहे|आहोत|मला|पाहिजे|करायचं|करायची|करायचे|आणि|नाही का|साठी|पासून|नको|होय)")
_HINGLISH = re.compile(
    r"\b(mujhe|mujhko|hai|hain|karna|karo|kar do|chahiye|kya|nahi|nahin|mera|meri|mere|aap|"
    r"se|tak|ke liye|baat|bhai|yaar|wala|wali|jaldi|abhi|kahan|kab|kitna|accha|theek|haan|"
    r"khana|gaya|aaya|kisi|insaan|batao|bata|dunga|dungi|denge|hoon|hun|haina|liye|chalega|chalegi|wahi|kuch|"
    r"koi|rehne|chhodo|sasta|mehenga|mehnga|bahut|thoda|aur|bhi|yeh|sirf|nahin)\b", re.I)


def detect(text: str) -> str:
    """Best guess at the language of typed text."""
    counts = {code: len(re.findall(f"[{block}]", text)) for code, block in _SCRIPTS}
    code, n = max(counts.items(), key=lambda kv: kv[1])
    if n:
        return "mr-IN" if code == "hi-IN" and _MARATHI.search(text) else code
    return "hinglish" if len(_HINGLISH.findall(text)) >= 1 else "en-IN"


def normalise(code: str | None, text: str = "") -> str:
    """A code we know. STT says hi-IN for romanised Hindi too, so look at the script."""
    if not code or code not in LANGUAGES:
        return detect(text)
    if code == "hi-IN" and text:
        # Romanised Hindi, or codemix STT output ("मुझे खाना order करना है"), is Hinglish.
        if not re.search("[\u0900-\u097F]", text) or re.search(r"\b[A-Za-z]{3,}\b", text):
            return "hinglish"
    if code == "en-IN" and text and _HINGLISH.findall(text):
        return "hinglish" if len(_HINGLISH.findall(text)) >= 2 else code
    return code


def follow(code: str | None, text: str, previous: str | None) -> str:
    """The language to answer in. "ok", "500" or a place name says little about it, so such a
    short message keeps the language the conversation is already in."""
    found = normalise(code, text)
    if not previous or found == previous or len(text.split()) > 3:
        return found
    if found == "en-IN" or (found == "hi-IN" and previous == "mr-IN"):
        return previous
    return found


# A message that is only one of these is an answer, whatever the model made of it.
_YES = frozenset("yes yeah yep haan हाँ हां होय हो হ্যাঁ ஆமாம் ஆம் అవును ಹೌದು അതെ હા ਹਾਂ ਜੀ ହଁ".split())
_NO = frozenset("no nope nahi nahin नहीं नही नको नाही না வேண்டாம் இல்லை వద్దు లేదు ಬೇಡ ಇಲ್ಲ വേണ്ട ഇല്ല ના ਨਹੀਂ ନା ନାହିଁ".split())


# Politeness around a yes or no ("No, thanks", "Haan ji") that doesn't change the answer.
_POLITE = frozenset("thanks thank you please ji जी धन्यवाद शुक्रिया shukriya dhanyavaad".split())


def bare_answer(text: str) -> str | None:
    """"accept" or "decline" when the whole message is a plain yes or no, in any language."""
    words = [w for w in re.split(r"[\s.,!?।]+", text.lower()) if w]
    said = [w for w in words if w not in _POLITE]
    if not said:
        return None
    return "accept" if _YES.issuperset(said) else "decline" if _NO.issuperset(said) else None


def in_script(text: str, code: str) -> bool:
    """Whether a reply is written the way its language is. Names may stay in Latin letters."""
    text = re.sub("[\u0964\u0965]", "", text)  # every Indian language may use the danda
    counts = {block: len(re.findall(f"[{block}]", text)) for _, block in _SCRIPTS}
    latin = len(re.findall(r"[A-Za-z]", text))
    own = dict(_SCRIPTS).get("hi-IN" if code == "mr-IN" else code)
    if own is None:
        return latin > 0 and not any(counts.values())
    others = sum(n for block, n in counts.items() if block != own)
    return others == 0 and counts[own] >= 0.4 * (counts[own] + latin) and counts[own] > 0


# Added to Sarvam's reply by the server, which must not depend on the model remembering to say it.
# Only English, Hindi and Hinglish are checked by ear.
_ALLERGY_WARNING = {
    "en-IN": "The kitchen can't guarantee it is free of your allergen.",
    "hi-IN": "किचन गारंटी नहीं दे सकता कि इसमें एलर्जी वाली चीज़ बिल्कुल नहीं है।",
    "hinglish": "Kitchen guarantee nahi de sakta ki isme allergy wali cheez bilkul nahi hai.",
    "bn-IN": "রান্নাঘর নিশ্চয়তা দিতে পারে না যে এতে আপনার অ্যালার্জির উপাদান একেবারেই নেই।",
    "ta-IN": "உங்களுக்கு ஒவ்வாமை தரும் பொருள் இதில் இல்லை என்று சமையலறையால் உத்தரவாதம் தர முடியாது.",
    "te-IN": "ఇందులో మీకు అలర్జీ కలిగించే పదార్థం లేదని వంటగది హామీ ఇవ్వలేదు.",
    "kn-IN": "ಇದರಲ್ಲಿ ನಿಮಗೆ ಅಲರ್ಜಿ ಉಂಟುಮಾಡುವ ಪದಾರ್ಥ ಇಲ್ಲ ಎಂದು ಅಡುಗೆಮನೆ ಖಾತರಿ ನೀಡಲಾಗದು.",
    "ml-IN": "ഇതിൽ നിങ്ങൾക്ക് അലർജിയുള്ള ചേരുവ ഇല്ലെന്ന് അടുക്കളയ്ക്ക് ഉറപ്പ് നൽകാനാവില്ല.",
    "mr-IN": "यात तुमची ॲलर्जी असलेला पदार्थ अजिबात नाही याची हमी किचन देऊ शकत नाही.",
    "gu-IN": "આમાં તમને એલર્જી હોય તે વસ્તુ બિલકુલ નથી તેની ખાતરી રસોડું આપી શકતું નથી.",
    "pa-IN": "ਰਸੋਈ ਗਾਰੰਟੀ ਨਹੀਂ ਦੇ ਸਕਦੀ ਕਿ ਇਸ ਵਿੱਚ ਤੁਹਾਡੀ ਐਲਰਜੀ ਵਾਲੀ ਚੀਜ਼ ਬਿਲਕੁਲ ਨਹੀਂ ਹੈ।",
    "od-IN": "ଏଥିରେ ଆପଣଙ୍କ ଆଲର୍ଜି ପଦାର୍ଥ ଆଦୌ ନାହିଁ ବୋଲି ରୋଷେଇ ଘର ଗ୍ୟାରେଣ୍ଟି ଦେଇପାରିବ ନାହିଁ।",
}


def allergy_warning(code: str) -> str:
    return _ALLERGY_WARNING.get(code, _ALLERGY_WARNING["en-IN"])


def name(code: str) -> str:
    return LANGUAGES.get(code, LANGUAGES["en-IN"])[0]


def speaker(code: str) -> str:
    return LANGUAGES.get(code, LANGUAGES["en-IN"])[1]


def tts_code(code: str) -> str:
    """Bulbul takes a real language code; Hinglish is spoken by a Hindi-English voice."""
    return "hi-IN" if code == "hinglish" else code if code in LANGUAGES else "en-IN"
