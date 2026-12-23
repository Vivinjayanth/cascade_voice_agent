"""The Tele-MER form: which questions there are, what is answered, and what comes next. No network, no model.

The model reads a reply and proposes; this file decides. `State.apply` takes the model's reading, `State.next_id`
is the only place that says which question is asked next.
"""
import difflib
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import medicines
import speech
from speech import MONTHS as _MONTHS, NUMBERS as _NUMBERS, iso_date, said_date, unfinished  # noqa: F401 - unfinished is for whoever runs the call

MAX_ASKS = 3
#: What the caller did, when it was not answering: nothing they said is kept for the question on the table.
DONT_KNOW = r"^(?:don'?t|do not|does not|not) (?:know|remember|recall|sure)"
#: Lines that can be half answered; a plain yes-or-no line cannot.
HAS_PARTS = re.compile(r"C|A3|M[23]|[QM]\d+[a-z]")
#: "Type 1, Type 2 or gestational?", "tablets or insulin?": one choice, or several, is the whole answer.
CHOICE = re.compile(r"^(?:What|Which|How|Was|Are)\b[^:?]*:?[^?]* or [^?]*\?$")
#: "Yes" says nothing to these.
OPEN_QUESTION = re.compile(r"^(?:What|Which|When|How)\b")
NOT_ANSWERS = {"repeat", "unclear", "complaint", "human", "question", "refuse"}
DECLINED = "declined to answer"


@dataclass
class Item:
    id: str
    text: str
    only_if: bool = False  # asked only when an earlier answer makes it apply
    value: str = ""
    more: str = ""  # what is still missing from a part answer
    status: str = "open"  # open / done / skipped / unanswered / refused
    flag: str = ""  # why a person should look at it
    asks: int = 0
    cut: int = 0  # times they spoke over it: not heard to the end, so not counted as asked
    free: int = 0  # times they asked back or complained instead of answering: not a failed try
    before: list[str] = field(default_factory=list)  # answers the caller has since corrected
    odd: list[str] = field(default_factory=list)  # values nobody could have
    ask_as: str = ""  # asked in these words this time, not in the document's
    check: tuple = ()  # what a plain yes or no answers now: ("refuse",), ("name", heard, meant) or ("told", medicine, where it was told)
    doubted: list[str] = field(default_factory=list)  # names of medicines asked again
    declined: int = 0  # times they would not say

    @property
    def tries(self) -> int:
        return self.asks - self.free


@dataclass
class Condition:
    id: str
    name: str
    card: str
    question: str
    items: list[Item]
    dropped: bool = False


def _load(path: Path):
    """script.txt, which read_document.py makes from the challenge document: all that is asked and read out."""
    form, cards, texts, female = [], {}, {}, set()
    add = None
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("== "):
            iid, text = line[3:].split(" ", 1)
            if text.startswith("{female} "):
                text = text.removeprefix("{female} ")
                female.add(iid)
            texts[iid] = text
            if iid not in ("END", "STOP"):
                form.append((iid, text, False))
            subs = iter("abcdefgh")
            add = lambda t, o, iid=iid, subs=subs: form.append((iid + next(subs), t, o))
        elif line.startswith("-- "):
            name, qs = line[3:].rsplit("@", 1)
            items = []
            cards[name.strip()] = (qs.split(), items)
            add = lambda t, o, items=items: items.append((t, o))
        else:
            add(line.removeprefix("> "), line.startswith("> "))
    return form, cards, texts, female


FORM, CARDS, TEXTS, FEMALE = _load(Path(__file__).with_name("script.txt"))
UNIVERSAL = "UNIVERSAL"
#: The model names a card by its code, not by its title: K0 is the one for every other illness.
CODES = {f"K{n}": c for n, c in enumerate([UNIVERSAL, *(c for c in CARDS if c != UNIVERSAL)])}
CODE_OF = {c: k for k, c in CODES.items()}


def card_of(told) -> str:
    """The card a model means: "K6", "K6 Diabetes" or "Diabetes"; the one for every other illness where it is none of ours."""
    told = str(told or "").strip()
    code = re.match(r"K\d+\b", told, re.I)
    return CODES.get(code[0].upper(), UNIVERSAL) if code else next((c for c in CARDS if c.lower() == told.lower()), UNIVERSAL)


#: "Medicines?" and what is asked after a yes to it.
AFTER_YES: dict[str, list[str]] = {}
for _id, _text, _if in FORM:
    if _if:
        AFTER_YES.setdefault(_id[:-1], []).append(_id)
#: Screening questions where a yes must name a condition: those with nothing of their own to ask after it.
NAMES_CONDITION = {i for i, _, _ in FORM if re.fullmatch(r"Q\d+", i)} - set(AFTER_YES)
#: "Any unexplained symptoms?": a yes here has no card of its own.
SYMPTOMS = {i for i in NAMES_CONDITION if not any(i in qs for qs, _ in CARDS.values())}
#: Lines whose answer can bring up an illness nobody asked about: "What condition is each medicine for?", "Anything else?"
MAY_NAME_ILLNESS = {i for i, t, _ in FORM if re.search(r"condition is each|describe the condition|other health-related", t)}


#: What is asked about when a medicine speaks for an illness nobody told of. The first that fits.
ASK_ABOUT = {
    "Diabetes": "diabetes", "Thyroid Disorder": "a thyroid problem", "Tuberculosis": "tuberculosis", "Asthma / Bronchitis / COPD": "asthma or another breathing problem",
    "Hypertension": "high blood pressure", "High Cholesterol": "high cholesterol", "Heart Attack / Coronary Artery Disease": "a heart problem",
    "Stroke / TIA / Paralysis": "a stroke", "Deep Vein Thrombosis (DVT)": "a blood clot", "Epilepsy / Fits / Seizures": "epilepsy or fits",
    "Mental Health Conditions": "a mental health condition, such as anxiety or depression", "Cancer / Malignancy": "cancer",
    "Hormonal Disorders (PCOS/PCOD, Adrenal or Pituitary)": "a hormonal problem",
}
#: Fits and moods share medicines: after a no to one, the other is asked about too.
SHARED = {"Epilepsy / Fits / Seizures", "Mental Health Conditions"}


def _form() -> list[Item]:
    return [Item(*x) for x in FORM]


def line_id(text) -> str:
    """The id at the start of what a model wrote for one: "A7 What is your weight?" is A7."""
    m = re.match(r"\s*([A-Z]\d+(?:\.\d+|[ab])?)\b", str(text))
    return m[1] if m else str(text).strip()


#: Common words that show a reply in English letters is a real one. ponytail: a word list; a language model if it misses.
ENGLISH = set(
    "i i'm i've my me we you your it it's its this that these those he she they the a an and or but of for to in on at from since with "
    "is am are was were be been do does did don't didn't doesn't have has had haven't not no none yes any all only what when where which "
    "who how why can could would will take taking took use using feel had pain years year months month days day ago about around once "
    "twice daily night morning think know remember sure understand please repeat again sorry problem nothing never always".split()
)
SHORT_NAMES = set("bp sugar haan han ha ji nahi nahin illa ila howdu haudu yeah yep nope okay ok".split())
#: Never the name of a medicine.
KNOWN_WORDS = frozenset(ENGLISH | SHORT_NAMES)


#: Said to someone else in the room, by their own word.
ASIDE = re.compile(r"\b(?:not|wasn't|isn't) (?:talking|speaking|saying) (?:that )?(?:to|with|for) you\b|\b(?:ignore|forget) (?:that|it|this|me)\b", re.I)
#: A reply that names a language is about the talk, not about their health.
LANGUAGE_NAMES = {k: re.compile(v, re.I) for k, v in {
    "en-IN": r"\benglish\b|अंग्रेज|इंग्लिश|ಇಂಗ್ಲಿ|ಇಂಗ್ಲೀ|ஆங்கில|ఇంగ్లీ|ഇംഗ്ലീ|ইংরেজি|અંગ્રેજી|ਅੰਗਰੇਜ਼ੀ",
    "hi-IN": r"\bhindi\b|हिंदी|हिन्दी|ಹಿಂದಿ|இந்தி|హిందీ|ഹിന്ദി|হিন্দি|હિન્દી|ਹਿੰਦੀ", "kn-IN": r"\bkannada\b|कन्नड|ಕನ್ನಡ",
    "ta-IN": r"\btamil\b|तमिल|தமிழ்", "te-IN": r"\btelugu\b|तेलुगु|తెలుగు", "ml-IN": r"\bmalayalam\b|മലയാളം", "mr-IN": r"\bmarathi\b|मराठी",
    "bn-IN": r"\b(?:bengali|bangla)\b|বাংলা", "gu-IN": r"\bgujarati\b|ગુજરાતી", "pa-IN": r"\bpunjabi\b|ਪੰਜਾਬੀ", "od-IN": r"\b(?:odia|oriya)\b|ଓଡ଼ିଆ",
}.items()}
LANGUAGE = re.compile("|".join(v.pattern for v in LANGUAGE_NAMES.values()), re.I)
#: "I answer in Kannada", "I do not know English": not the language they want from the agent.
NOT_FOR_YOU = re.compile(r"\b(?:i|i'll|i'm|main|mai|naanu|nanu|naan|nenu|not|don't|no|nahi|nahin|illa|gottilla|baralla|barolla|barala)\b|मैं|नहीं|ನಾನು|ಇಲ್ಲ|ಲ್ಲ(?![^\s.,])|ಆಗಲಿಲ್ಲ|நான்|నేను", re.I)


def asked_language(said: str) -> str:
    """The language they ask the agent to speak, where the words settle it: "you ask in English, I answer in Kannada"."""
    for part in re.split(r"[.,!?;।]+", said):
        named = [k for k, v in LANGUAGE_NAMES.items() if v.search(part)]
        if len(named) == 1 and not NOT_FOR_YOU.search(part):
            return named[0]
    return ""


#: The lines that ask for a medicine: "If yes: Name, dosage and frequency." is one.
MEDICINE = re.compile(r"medicat|medicine|dosage", re.I)
#: The lines that want its name.
MEDICINE_NAME = re.compile(r"\bnames?\b[^?]*\bdosage|^Medication: Name|^What medic|dosage and frequency of each", re.I)
#: "That is not what I said": about something that is on the form already.
CORRECTS = re.compile(
    r"\bi (?:already )?(?:said|told|meant|mean)\b|\b(?:that's|that is|it's|this is) (?:wrong|not (?:right|correct|what))\b|\bi (?:didn't|did not|never) sa(?:y|id)\b|"
    r"\byou (?:wrote|noted|heard|recorded|got|took)\b|\bwrong\b|\bgalat\b|\bmaine (?:bola|kaha)\b|\b(?:andiddu|heliddu|tappu)\b|"
    r"गलत|मैंने (?:कहा|बोला)|मेरा मतलब|ಅಂದಿದ್ದು|ಹೇಳಿದ್ದು|ಹೇಳ್ದೆ|ತಪ್ಪು|தவறு|తప్పు|ভুল|ખોટું|ਗਲਤ|चूक", re.I)


YES = re.compile(r"^\W*(?:yes|yeah|yep|sure|please|ok(?:ay)?|haan?|ji|howdu|haudu|हाँ|हां|जी|ಹೌದು)\b", re.I)
#: They will not say. Never "I don't know what to say", nor "I don't want to go on" (that is about the call).
_TELL = r"(?:answer|tell|say|share|disclose|discuss|reveal|talk about|give)(?:ing)?"
REFUSES = re.compile(
    rf"\bi(?:'d|'m| am| would| will|'ll)?(?: really| just)? (?:(?:don'?t|do not) (?:want|wish|like|feel like|care)(?: to)?|won'?t|will not|not going to|(?:would )?(?:rather|prefer) not(?: to)?|refuse to|not comfortable) (?:\w+ )?{_TELL}\b|"
    r"\b(?:rather|prefer) not (?:to )?(?:say|answer|tell)\b|\bnone of your business\b|\bno comments?\b|^\W*(?:please |can we |let'?s |i want to |just )*skip (?:this|that|it|the question)\b|"
    r"\b(?:nahi|nahin) (?:batana|bataunga|bataungi|bataenge)\b|\bbatana nahi\b|\b(?:helalla|helolla|helodilla)\b|"
    r"(?:नहीं|नही) (?:बताना|बताऊ|बताएंगे)|बताना नहीं|जवाब नहीं देना|ಹೇಳಲ್ಲ|ಹೇಳೋಲ್ಲ|ಹೇಳೋದಿಲ್ಲ|ಹೇಳುವುದಿಲ್ಲ|ಹೇಳೋಕೆ ಇಷ್ಟ ?ಇಲ್ಲ|ಹೇಳಲು ಇಷ್ಟವಿಲ್ಲ", re.I)
#: The same, as the model writes it down for an answer.
REFUSAL = re.compile(r"^(?:yes, |no, )?(?:(?:the )?(?:applicant|caller) |they |he |she |i )?(?:(?:does not|doesn'?t|do not|don'?t|did not|not) (?:want|wish|willing|like)(?:ing)? to (?:answer|say|tell|share|disclose|discuss)|(?:would )?(?:prefers?|rather) not\b|refuse[sd]?\b|declines?d?\b|unwilling to)", re.I)
#: Done with the call, not with the question.
WANTS_OUT = re.compile(r"\bi (?:don'?t|do not) want to (?:talk|speak|continue|go on|do this)\b(?! about)", re.I)
#: Said to show they listen: neither a yes nor a no.
HOLLOW = re.compile(r"^\W*(?:(?:ok(?:ay)?|h+m+|thanks?|thank you|all ?right|right|i see|uh+|ah+|oh)\W*)+$", re.I)
_ONLY_NO = re.compile(r"\b(?:no|nope|nah|nahi|nahin|na|illa|nothing|none|never|at all|like that|such|i said|said|bola|kaha|maine|aisa|kuch|koi|bhi|hai|hua|sir|madam|ma'?am)\b|नहीं|नही|ಇಲ್ಲ", re.I)
DENIES = re.compile(r"\b(?:don'?t|do not|never|didn'?t) (?:have|had) (?:any|those|these|that|such|it|them|this)\b|\bnone of (?:these|those|them)\b", re.I)
YES_OR_NO = re.compile(r"^(?:Do|Does|Did|Are|Is|Was|Were|Have|Has|You mentioned)\b")
ASKS_US = re.compile(r"\?|^\W*(?:no,? )?(?:why|what|how|can i know|did you)\b", re.I)
#: What they call the lines about themselves: "I want to answer my gender first".
OWN_LINES = {"A3": r"\bmy (?:full )?name\b", "A4": r"\b(?:date of birth|birth ?date)\b", "A5": r"\b(?:gender|sex)\b", "A6": r"\bheight\b", "A7": r"\bweight\b"}
#: Used without the leading word edge after a number ("183cm").
_LONG, _HEAVY = r"\b(?:cms?|centi\w*|feet|foot|ft|inch\w*)\b", r"\b(?:kgs?|kilo\w*)\b"
DATE = re.compile(r"\b(\d{1,2})[\s/.-]+(\d{1,2})[\s/.-]+((?:19|20)\d\d)\b")


NO = re.compile(r"^\W*(?:no|nope|nah|nahi|nahin|illa|beda)\b", re.I)
_AGREES = re.compile(r"\b(?:yes|yeah|yep|sure|please|ok(?:ay)?|haan?|ji|howdu|haudu|sari|that'?s|that is|it'?s|it is|is|right|correct|fine|alright|all right|go ahead|you can|note|note it|note that|do that|it|that|theek hai|hai)\b|ठीक है|है|सही|ಸರಿ|ಹೌದು|हाँ|हां|जी", re.I)


def yes_no(said: str) -> str:
    """"yes" or "no" where that is all they said, or all it begins with; "" for anything else."""
    text = said.strip(" .,!?।")
    if NO.match(text) or OWN_NO.search(text):
        return "no"
    return "yes" if YES.match(text) or OWN_YES.search(text) or re.match(r"(?:that'?s |that is )?(?:right|correct|fine)\b", text, re.I) else ""


def only_yes(said: str) -> bool:
    return yes_no(said) == "yes" and not re.search(r"\w", _AGREES.sub(" ", said))


def is_stray(said: str, question: str) -> bool:
    """Words in English letters of which none is known, nor in the question: the room, not an answer ("Direct-aagi ondu")."""
    words = re.findall(r"[a-z']+", said.lower()) if said.isascii() else []
    known = [w for w in re.findall(r"[a-z]{4,}", question.lower())]
    return bool(words) and not any(w in ENGLISH or w in SHORT_NAMES or any(w[:5] == k[:5] for k in known) for w in words)


def _says_nothing(item: Item, value: str) -> bool:
    return bool(OPEN_QUESTION.match(item.text)) and value.strip(" .!").lower() in ("yes", "true")


def _hit(head: str, answer: str, name: str) -> bool | None:
    """Whether the line that begins with ``head`` applies after ``answer``. None: the words do not settle it."""
    answer = answer.lower()
    said = re.sub(r"\b(?:no|not|without|never)\s+\w+", " ", answer)
    if head in ("if yes", "if no", "if performed"):
        return _is(answer, "no" if head == "if no" else "yes") if re.match(r"(?:yes|no)\b", answer) else None
    if "stopped" in head:
        return True if re.search(r"stopp|quit|gave up|given up", said) else False if re.search(r"still|continu|current", said) else None
    if "outpatient" in head:
        return "outpatient" in said or "opd" in said
    if "hospitalized" in head or "inpatient" in head:
        return bool(re.search(r"\binpatient|hospitali[sz]ed|admitted", said))
    if "surgical" in head:
        non = re.search(r"non.?surg|not surg|no surg|without surg|conservative", answer)
        return bool(non) if head.startswith("non") else "surg" in said and not non
    if head.startswith("for ") or re.match(r"if [a-z]+$", head):  # "For liver disease", "If psoriasis"
        said += " " + name.lower()
    elif head.startswith("if "):
        return None
    return any(w[:6] in said or w[:6] in name.lower() for w in re.findall(r"[a-z]{3,}", head) if w not in ("for", "and", "disease", "treatment", "the"))


def _branches(items: list[Item], name: str = "") -> None:
    """"Insulin: ..." is asked only of someone who said insulin; "If yes: ..." only after a yes. Where the answer names
    none of the branches, they stay open for the model to judge."""
    groups, parent, top = [], None, None
    for i in items:
        if not i.only_if:
            parent = top = i
            groups.append((i, []))
        elif top:
            # "For gallbladder stones, was it surgical or not?" has branches of its own, up to the next "For ...".
            if i.text.startswith("For "):
                parent = top
            next(g for g in groups if g[0] is parent)[1].append(i)
            if i.text.startswith("For ") and i.text.endswith("?") and " or " in i.text:
                parent = i
                groups.append((i, []))
    for parent, kids in groups:
        if parent.status in ("skipped", "refused"):
            for k in kids:
                k.status = "skipped" if k.status == "open" else k.status
        if parent.status != "done" or not kids:
            continue
        hit = {k.id: _hit(re.split(r"[:,]", k.text.lower())[0], parent.value, name) for k in kids}
        low = parent.value.lower()
        several = " or " in parent.text and (not parent.value.isascii() or re.search(r"\b(?:and|both|plus|aur|dono|mattu|eradu)\b|[,&+]", low))
        choice = [k for k in kids if not re.match(r"(?:if|for)\b", k.text.lower())]
        if several and choice == kids and sum(map(bool, hit.values())) == 1 and not re.search(r"\b(?:no|not|without|never|only)\b", low) and len(kids) > 2:
            continue  # they named more than was recognised ("insulin aur goli dono"): none is thrown away
        if any(hit.values()) or any(k.text.lower().startswith("if ") for k in kids):
            for k in kids:
                if hit.get(k.id) is False and k.status == "open":
                    k.status = "skipped"
                elif hit.get(k.id) and k.status == "skipped":
                    k.status = "open"


#: What is left of "500 mg twice a day" without these is nothing: the medicine was not named.
DOSE_WORDS = re.compile(r"\b(?:\d[\d.,/]*|mg|mcg|ml|gm?|units?|tablets?|pills?|capsules?|drops?|once|twice|thrice|one|two|three|half|a|an|per|every|each|in|at|the|after|before|with|"
                        r"times?|daily|day|night|morning|evening|afternoon|week|weekly|month|food|meals?|and|yes|of|it|i|take)\b", re.I)


def _is(value: str, word: str) -> bool:
    return re.match(rf"{word}\b", value.strip(), re.I) is not None


#: The model now and then keeps a yes or no in the caller's own language; the rules and the report need it in English.
OWN_NO = re.compile(r"^(?:ಇಲ್ಲ|नहीं|नही|नाही|இல்லை|లేదు|ഇല്ല|না|ના|ਨਹੀਂ|ନା)(?=[\s,.।!]|$)")
OWN_YES = re.compile(r"^(?:ಹೌದು|हाँ|हां|जी हाँ|जी हां|होय|हो|ஆம்|ஆமாம்|అవును|അതെ|হ্যাঁ|હા|ਹਾਂ|ହଁ)(?=[\s,.।!]|$)")

#: "Not taking any", "nothing like that": the no comes last in these languages.
NO_AT_END = re.compile(r"(?:ಿಲ್ಲ|ಇಲ್ಲ|नहीं(?:\s\S+){0,2}|नाही|இல்லை|வில்லை|లేదు|ഇല്ല|ില്ല|(?<!\S)না|નથી|ਨਹੀਂ(?:\s\S+){0,2}|ନାହିଁ)[\s.।!]*$")
OWN_DONT_KNOW = re.compile(r"ಗೊತ್ತಿಲ್ಲ|ನೆನಪಿಲ್ಲ|(?:पता|याद|मालूम) नहीं|माह[िी]त नाही|आठवत नाही|தெரிய|ஞாபகம் இல்லை|తెలియ|గుర్తు లేదు|അറിയില്ല|ഓർമ്മയില്ല|জানি না|মনে নেই|ખબર નથી|યાદ નથી|(?:ਪਤਾ|ਯਾਦ) ਨਹੀਂ|ଜାଣି ନାହିଁ")
#: Words of the body or of illness, for the question about symptoms.
FEELING = re.compile(r"pain|ache|tired|fatigue|weak|weight|dizz|giddi|bowel|breath|bleed|blood|cough|fever|vomit|nausea|swell|numb|palpit|burn|itch|sleep|appetite|loose|constipat|lump|vision", re.I)
#: Too common to tell one illness from another.
VAGUE = set("high low blood level levels pain problem problems disease disorder disorders condition conditions chronic severe chest heart back neck skin kidney liver food drug breast "
            "infection infections recent current other tests abnormal benign mental health stones ongoing tablet tablets medicine".split())


def _illness_words(text: str) -> set[str]:
    """What tells an illness from others: "blood sugar" is diabetes, and has nothing to do with blood pressure."""
    text = re.sub(r"\bsugar\b", "diabetes", re.sub(r"\bblood pressure\b|\bb\.?p\b", "hypertension", text.lower()))
    return {w[:5] for w in re.findall(r"[a-z]{4,}", text) if w not in VAGUE}


_N = rf"(?:\d+(?:\.\d+)?|{'|'.join(_NUMBERS)})"
_SPAN = re.compile(rf"\b(?:{_N}|an?|few|several|couple of|half an?)[\s-]*(?:more |full )?(?:hour|day|night|week|month|year)s?\b|\b(?:overnight|same day|day ?care|since|until|childhood|lifelong)\b", re.I)
#: "10 a day", "twice a week": how much, not for how long.
_RATE = re.compile(rf"\b(?:{_N}|once|twice|times|half)\b[^,;.]{{0,25}}?\b(?:an?|per|every|each)\s+(?:day|night|week|month)\b", re.I)
_AMOUNT = re.compile(rf"\b(?:{_N}|half|an?|few|several|couple)\b|\d", re.I)
_WHEN = re.compile(rf"\b(?:19|20)\d\d\b|\bago\b|\blast\b|yesterday|today|recent|since|child|\bage\b|\b(?:{'|'.join(_MONTHS)})[a-z]*\b", re.I)


def lacks(text: str, value: str) -> str:
    """What the line asks for that the answer has not told: "When and for how many days?" - "In 2021" lacks how long."""
    if not value.isascii() or re.match(rf"(?:no|none|never|nothing|not)\b|{DONT_KNOW[1:]}", value, re.I):
        return ""
    when = re.search(r"\bwhen\b.*\band\b|\bdates?\b", text, re.I)
    out = []
    if when and not _WHEN.search(value):
        out.append("when it was")
    if re.search(r"quantity|units per day", text, re.I) and not _AMOUNT.search(_SPAN.sub(" ", value)):
        out.append("how much a day")
    if re.search(r"how many (?:days|weeks|years)|how long|duration", text, re.I) and not _SPAN.search(_RATE.sub(" ", value)) and (when or "quantity" in text or not re.fullmatch(r"\D{0,12}\d+\D{0,3}", value)):
        out.append("for how many years" if "how many years" in text else "for how long")
    return " and ".join(out)


def is_question(text: str) -> bool:
    """Can be read out as it stands; "Surgical: Procedure name, date ..." cannot."""
    return text.endswith("?") and not re.match(r"If |For (?!previous)|(?!What|Which|How|Was|Were)[A-Z][^?:.]{1,60}: (?=[A-Z])", text)


class State:
    def __init__(self):
        self.form = _form()
        self.conditions: list[Condition] = []
        self.flags: list[str] = []
        self.notes: list[str] = []  # told, and belongs to no question yet
        self.ended = ""  # why the call stops early
        self.stopping = False  # asked whether they want to stop
        self.wondered: dict[str, str] = {}  # questions put in because of a medicine: line -> card
        self.asked_twice: set[str] = set()  # list questions asked again, because the illness told belongs to another one
        self.unplaced = ""  # an illness they named that is under no condition yet

    # -- reading it -------------------------------------------------------------------------
    def all_items(self) -> list[Item]:
        """In the order they are asked: who they are, then the conditions told of, then the list."""
        told = [i for c in self.conditions if not c.dropped for i in c.items]
        return [i for i in self.form if i.id[0] == "A"] + told + [i for i in self.form if i.id[0] != "A"]

    def item(self, iid) -> Item | None:
        return next((i for i in self.all_items() if i.id == iid), None)

    def condition_of(self, iid: str) -> Condition | None:
        return next((c for c in self.conditions if not c.dropped and any(i.id == iid for i in c.items)), None)

    def next_id(self) -> str:
        """The conditions told of are finished first, in the order they were told, then the list goes on."""
        if self.ended:
            return "END"
        # A list question that is still being answered ("yes" - which one?) comes before its conditions.
        return next((i.id for i in self.all_items() if i.status == "open"), "END")

    # -- changing it ------------------------------------------------------------------------
    def script(self, iid: str) -> str:
        """The document's own line, where it is asked for the first time; else ""."""
        item = self.item(iid)
        if item and item.ask_as and not item.asks:
            return item.ask_as
        return item.text if item and not item.asks and not item.more and iid != "R1" else ""

    def opens(self, iid: str) -> str:
        """The condition's name, where this is the first line asked about it."""
        c = self.condition_of(iid)
        return c.name if c and not any(i.asks for i in c.items) else ""

    def not_heard(self, iid: str) -> None:
        """They spoke over the question. A few times only: a noisy room must not keep one question up for ever."""
        item = self.item(iid)
        if item and item.asks and item.cut < MAX_ASKS:
            item.asks, item.cut = item.asks - 1, item.cut + 1

    def asked(self, iid: str) -> None:
        item = self.item(iid)
        if item:
            item.asks += 1

    def add_condition(self, card: str, name: str, question: str) -> Condition | None:
        card = card_of(card)
        name = (str(name or "").strip() or card)[:80]
        if name == UNIVERSAL:
            return None
        for c in self.conditions:
            if not c.dropped and (c.name.lower() == name.lower() or (card != UNIVERSAL and c.card == card and "/" not in card)):
                return None  # already being asked about
        # "Diabetes" put on the card for hormones: the card that has its name is the right one.
        words = _illness_words(name)
        own = [c for c in CARDS if words & _illness_words(c)]
        if len(own) == 1 and card not in own:
            return self.add_condition(own[0], name, question)
        cid = f"C{len(self.conditions) + 1}"
        items = [Item(f"{cid}.{n}", t, o) for n, (t, o) in enumerate(CARDS[card][1], 1)]
        self.conditions.append(Condition(cid, name, card, question, items))
        asked = [i for i in self.form if i.id in CARDS[card][0]]
        if asked and question not in CARDS[card][0] and all(i.status == "done" and _is(i.value, "no") for i in asked):
            asked[0].before.append(asked[0].value)
            asked[0].value = f"yes, told later: {name}"
            self._flag(f"{name}: said no when asked about it, told later.")
        if question in SYMPTOMS:
            self._flag(f"Symptom now, without a diagnosis: {name}")
        return self.conditions[-1]

    def apply(self, got: dict, current: str, said: str = "") -> list[str]:
        """Takes one reading of a reply. Returns what the agent must put right before going on (said to the model)."""
        problems: list[str] = []
        got, self.unplaced = dict(got), ""
        waiting, self.stopping = self.stopping, False
        if waiting and got.get("act") != "stop":
            if YES.match(said) and not got.get("new") and len(said.split()) <= 6:
                got["act"] = "stop"
            elif len(said.split()) <= 4:  # "No, go on" is no answer to the health question before it
                got = {"act": "repeat", "next": current}
        elif WANTS_OUT.search(said) and got.get("act") != "human":
            got["act"] = "stop"
        elif ASIDE.search(said):
            got = {"act": "unclear", "next": current}
        elif current[:1] == "Q" and not got.get("new") and LANGUAGE.search(said):
            got = {"act": "repeat", "next": current}
        wanted = self.item(current)
        if wanted and not waiting:
            self._put_right(wanted, got, said)
        if wanted and not self.stopping and not waiting:
            settled = self._settle(wanted, got, said)
            if settled is not None:
                self._follow_on()
                return settled
        act = str(got.get("act") or "answer")
        if act == "question" and isinstance(got.get("a"), dict):
            told = OWN_YES.sub("yes", str(next((v for k, v in got["a"].items() if line_id(k) == current), "")))
            if _is(told, "yes") and len(told.split()) > 1:
                # "Yes, some chest pain. Is it a heart attack?": the answer counts, and the question gets a reply.
                act = got["act"] = "answer"
                problems.append("They also asked you something. First answer that in one short sentence, never with a diagnosis or advice (a doctor will look at it), then ask the line below.")
        asking = self.item(current)
        if act == "answer" and current[:1] == "Q" and asking and asking.asks < 2 and got.get("lang") in (None, "", "en-IN") and is_stray(said, asking.text):
            # Once only: said again after a second asking, it is taken for the name of an illness we do not know.
            return ["Their words were not clear and may not have been meant for you. Say so in a few words and ask the same question again."]
        silent_on_it = act == "correct" and current not in {line_id(k) for k in (got["a"] if isinstance(got.get("a"), dict) else ())}
        if (act in ("repeat", "question", "complaint") or silent_on_it) and asking and asking.free < MAX_ASKS:
            asking.free += 1
        if act == "human":
            self._flag("The applicant asked to speak with a person.")
        if act == "stop" and not waiting:
            # "Bye, guys" may be for someone in the room.
            self.stopping = True
            return ["They may want to end the call, or were talking to someone else. Ask only this: do they want to stop the examination here? Do NOT ask the form's question now, nothing else."]
        if act == "stop":
            self.ended = "The applicant asked to stop the call."
            self._flag(self.ended)
            return problems
        known = len(self.conditions)
        for new in _list(got.get("new")) if act not in NOT_ANSWERS else []:
            if isinstance(new, str):
                new = {"card": new, "name": new}
            if isinstance(new, dict):
                made = self.add_condition(new.get("card", ""), new.get("name", ""), current)
                told = new.get("told")
                for n, value in (told.items() if made and isinstance(told, dict) else ()):
                    item = self.item(f"{made.id}.{str(n).split('.')[-1]}")
                    if item and value and not self._not_told(item, str(value), said) and not lacks(item.text, str(value)) and not _says_nothing(item, str(value)) and not self._check(item, str(value)):
                        item.value, item.status = " ".join(str(value).split())[:400], "done"
        fresh = self.conditions[known:]
        years = re.findall(r"\b(?:19|20)\d\d\b", said)
        if len(fresh) == 1 and len(years) == 1:
            # "Diabetes since 2016": never followed by "when were you diagnosed?".
            # ponytail: one illness and one year only; with more, the model has to tell which is whose.
            for item in fresh[0].items:
                if item.status == "open" and re.fullmatch(r"When were you (?:first )?diagnosed(?: with this condition)?\?", item.text) and not self._check(item, years[0]):
                    item.value, item.status = years[0], "done"
        note = " ".join(str(got.get("note") or "").split())[:200]
        if note and note not in self.notes:
            self.notes.append(note)
        for cid in _list(got.get("drop")):
            for c in self.conditions:
                if c.id == cid:
                    c.dropped = True
                    self._flag(f"{c.name}: first told, then taken back by the applicant.")
        more, answers = (
            {line_id(k): v for k, v in got[key].items()} if isinstance(got.get(key), dict) else {} for key in ("more", "a")
        )
        born = DATE.search(str(answers.get("A3") or ""))
        if born:  # name and date of birth in one breath
            answers["A3"] = str(answers["A3"])[: born.start()].strip(" ,.;-")
            answers.setdefault("A4", f"{born[3]}-{int(born[2]):02}-{int(born[1]):02}")
        if current == "R1" and act == "answer" and "R1" not in answers and _is(str(answers.get("D1") or ""), "yes"):
            answers["R1"] = answers.pop("D1")  # their yes to the summary, put down for the declaration that comes after it
        for iid, value in answers.items():
            item, value = self.item(iid), " ".join(str(value if value is not None else "").split())[:400]
            value = OWN_YES.sub("yes", OWN_NO.sub("no", value))
            if OWN_DONT_KNOW.search(value):
                value = "don't know"
            elif NO_AT_END.search(value) and not re.match(r"(?:yes|no)\b", value) and not re.search(r"\d", value):
                value = f"no, {value}"
            if iid == current and iid in NAMES_CONDITION and act == "answer" and value and not re.match(rf"(?:yes|no|not|none|nothing|never|nil|true|false)\b|{DONT_KNOW[1:]}", value, re.I):
                if re.match(r"(?:i )?(?:don'?t|do not) (?:think|have)\b", value, re.I):
                    value = f"no, {value}"
                elif iid not in SYMPTOMS or FEELING.search(value):
                    value = f"yes, {value}"  # "A bike fall in 2019"
                else:
                    continue  # no symptom in it: about something else, and the question is still to be answered
            if iid == "R1" == current and _is(value, "no") and item:
                if re.search(r"\b(?:nothing|no (?:changes?|corrections?)|(?:all|everything)(?: is|'s)? (?:correct|right|fine|good|ok))\b", f"{said} {value}", re.I):
                    value = "yes, nothing to correct"
                elif len(answers) > 1:
                    continue  # the correction came with it: the summary stays open until they agree
                elif item.asks < 2:
                    problems.append("R1: they say the summary is not right, but not what. Ask what should be corrected or added.")
                    continue
                else:
                    self._flag("The applicant did not accept the summary, and did not say what is wrong.")
            unknown = re.search(DONT_KNOW, value, re.I)
            if item and iid != current and not item.asks and (iid in ("A2", "R1", "D1") or (iid[0] in "QM" and not _is(value, "yes") and item.text.endswith("?") and not item.only_if)):
                continue  # a "no" to a question that was not asked yet, or an agreement: it must be asked
            if iid == "A4" and said_date(said):
                value = said_date(said)
            if item and ("blood pressure reading" in item.text or iid in ("A6", "A7")):
                value = speech.digits(value)
            if item and iid != current and self._not_told(item, value, said) or (iid == "A5" and value.isascii() and not re.search(rf"male|man\b|other|trans|binary|\bboy|girl|lad(?:y|ies)|gent|{DONT_KNOW[1:]}", value, re.I)):
                continue
            if item and iid == current and unknown and item.tries < 2 and got.get("lang") in (None, "", "en-IN") and is_stray(said, item.text):
                problems.append(f"{iid}: what they said was not clear (heard: {said[:60]}). Say so and ask again.")
                continue  # "Amanthago" is not "I don't know"
            if item is None or not value or _says_nothing(item, value) or (iid == current and act in NOT_ANSWERS and not (unknown and act == "unclear")):
                continue
            if iid in ("A4", "A6", "A7") and item.status == "done" and not (iid == "A4" and said_date(said)) and (value == item.value or (said and not re.search(r"\d", speech.digits(said)))):
                # "My weight is wrong", and no new one: a model makes one up. The old one goes, and it is asked again.
                item.before.append(item.value)
                item.value, item.status, item.asks = "", "open", 0
                problems.append(f"{iid}: they say it is wrong and gave no new value. It is empty now. Apologise and ask for it again.")
                continue
            if item.status == "refused":  # they have changed their mind
                item.before.append(DECLINED)
                item.flag = ""
            if iid == "A3":
                value = re.sub(r"^(?:yes,? )?(?:my (?:full )?name is|i am|this is)\s+", "", value, flags=re.I)
                value = re.sub(r"\s*\d.*$", "", value) or value  # "Arun Mehta531985": a date run into the name
            if iid == "A4":
                value = iso_date(value)
            feet = re.search(r"(?<!\d)(\d)\s*(?:feet|foot|ft|')\W*(?:and\s*)?(\d{1,2})?", value, re.I) if iid == "A6" and "cm" not in value else None
            if feet:
                value = f"{round(int(feet[1]) * 30.48 + int(feet[2] or 0) * 2.54)} cm"
            if re.fullmatch(r"\d+(?:\.\d+)?", value) and iid in ("A6", "A7"):
                value += " cm" if iid == "A6" else " kg"
            earlier = self._told_before(item) if _is(value, "no") and iid[0] == "Q" and not item.odd else ""
            if earlier:
                item.odd.append(value)
                problems.append(f"{iid}: they say no, but earlier they told of {earlier}. It is NOT saved. Remind them of that in a friendly way and ask whether it is right.")
                continue
            missing = lacks(item.text, value) if iid[0] == "C" else ""
            if missing and iid != current and not item.asks and "how much" in missing:
                continue  # filled from words that do not tell it: it is asked
            doubt = self._doubtful_name(item, value, said) if iid == current else ""
            if doubt:
                problems.append(doubt)
                continue
            problem = self._check(item, value) or self._wrong_medicine(item, value)
            if problem:
                problems.append(problem)
                continue
            if item.status == "done" and item.value and item.value != value:
                item.before.append(item.value)
                if iid == "A4":
                    problems += self._times_again(value)
            elif iid in NAMES_CONDITION and _is(value, "no") and _is(item.value, "yes") and item.more:
                item.before.append(item.value)  # "yes" was misheard: which one it is needs no answer
            elif item.more and item.value and unknown:
                value = f"{item.value}; {item.more}: don't know"  # what they did tell is kept
            elif item.more and item.value:
                # The missing part of an answer: added to the first part, which must not be lost.
                old, new = (set(re.findall(r"\w+", v.lower())) for v in (item.value, value))
                if len(old & new) < len(old) / 2:
                    value = f"{item.value}; {value}"
            first = not item.more
            if _is(value, "no") and "dosage" in item.text:
                more.pop(iid, None)  # no medicine has no dose
            item.value, item.more = value, "" if unknown or not HAS_PARTS.match(iid) or CHOICE.match(item.text) or not re.search(r",|/| and |\?.+\?|:", item.text) else str(more.get(iid) or "")[:100]
            if first and not item.more and not unknown and "dosage" in item.text and not re.search(r"\d", value) and not re.match(r"(?:no|not|yes|none|nothing)\b", value, re.I):
                item.more = "dosage and how often"
            if first and not item.more and not unknown and re.search(r"\bnames?\b", item.text, re.I) and "dosage" in item.text and value.isascii() and re.search(r"\d", value) and not re.search(r"[a-z]{3,}", DOSE_WORDS.sub(" ", value), re.I):
                item.more = "the name of the medicine"
            if not item.more and not unknown and iid[0] == "C":
                item.more = lacks(item.text, value)
            item.status = "open" if item.more and item.tries < MAX_ASKS - 1 else "done"
            if iid[0] == "Q" and item.odd and _is(value, "no"):
                item.flag = "said no again, against what they told earlier"
            if item.more and item.status == "done":
                item.flag = f"still missing: {item.more}"
            if (iid[0] == "C" or iid in ("Q16a", "M1a")) and MEDICINE_NAME.search(item.text) and not re.match(rf"no\b|{DONT_KNOW[1:]}", value, re.I) and (like := medicines.doubts(value, KNOWN_WORDS)):
                item.flag = "; ".join([item.flag] * bool(item.flag) + [f'"{a}" may be {b}: check the name of the medicine' if b else f'"{a}" is on no list of medicines: check the name' for a, b in like])
            if item.status == "done" and item.text.startswith("If yes") and not re.match(rf"no\b|{DONT_KNOW[1:]}", value, re.I):
                # "When was that?" was answered with a date: then it did happen.
                kin = self.condition_of(iid).items if self.condition_of(iid) else self.form
                parent = next((i for i in reversed(kin[:kin.index(item)]) if not i.only_if), None)
                if parent and parent.status in ("open", "unanswered"):
                    parent.value, parent.status, parent.more, parent.flag = "yes", "done", "", ""
            if said and iid != "A4" and re.search(r"\b(?:19|20)\d\d\b", value) and not re.search(r"\d", said):
                item.flag = f"check the year: they said \"{said[:80]}\""
        for iid in _list(got.get("skip")):
            item = self.item(line_id(iid))
            if item and item.only_if and item.status == "open":
                item.status = "skipped"
        self._ask_list_again(asking, fresh)
        self._follow_on()
        self._told_medicine()
        if act in ("answer", "correct") and not fresh and not self.ended:
            self._look_for_illness(current, said)
        if not self.ended and not self.unplaced:
            self._wonder_about_medicine(current)
        # Asked often enough: left for a person, never asked for ever.
        cur = self.item(current)
        if cur and cur.status == "open" and (cur.asks >= 6 or (current != "R1" and cur.tries >= MAX_ASKS)):
            cur.check = ()
            if current in NAMES_CONDITION and cur.more:
                cur.status, cur.flag = "unanswered", "may have said yes, but not which condition"
            else:
                cur.status, cur.flag = ("done", cur.flag) if cur.value else ("unanswered", "asked and not answered")
            problems = [p for p in problems if not p.startswith(current + ":")]
        return problems

    def _put_right(self, item: Item, got: dict, said: str) -> None:
        """Replies the model reads wrongly again and again, settled by their words. Changes ``got``."""
        act, a = str(got.get("act") or "answer"), {line_id(k): v for k, v in got["a"].items()} if isinstance(got.get("a"), dict) else {}
        if act == "refuse" and said.isascii() and len(said.split()) < 3 and not REFUSES.search(said):
            act = "unclear"  # "Na bolat."
        if item.id not in ("A2", "R1", "D1") and not item.check and HOLLOW.match(said) and act != "stop":
            act, a = "unclear", {}  # "Okay." is no yes to a list of illnesses
            item.free += item.free < MAX_ASKS
        changed = any((i := self.item(k)) and i.value != str(v) for k, v in a.items() if k != item.id)
        if act in ("unclear", "correct", "complaint") and not changed and not got.get("new") and YES_OR_NO.match(item.text) and yes_no(said) == "no" and "?" not in said and (
                DENIES.search(said) or not re.search(r"\w", _ONLY_NO.sub(" ", said))):
            act, a = "answer", {item.id: "no"}  # "No, I said I don't have any of those"
        if act == "unclear" and ASKS_US.search(said):
            act = "question"
        # Height told where weight is asked, or the other way round.
        for here, there, unit, own in (("A7", "A6", _LONG, _HEAVY), ("A6", "A7", _HEAVY, _LONG)):
            told = str(a.get(here) or "") or (speech.digits(said) if item.id in ("A6", "A7") and act in ("unclear", "complaint", "question") else "")
            if re.search(rf"\d\W*{unit[2:]}", told, re.I) and not re.search(own, told, re.I):
                a.pop(here, None)
                a.setdefault(there, re.sub(r"^\D+", "", told)[:80].rstrip(" ."))
                act = "answer"
                self._reopen(there)
        if item.id == "A6" and "A6" not in a and re.search(rf"\d\W*{_LONG[2:]}", said, re.I) and act == "unclear":
            act, a = "answer", {**a, "A6": re.sub(r"^\D+", "", said)[:80].rstrip(" .")}
        back = next((k for k, words in OWN_LINES.items() if k != item.id and re.search(words, said, re.I) and self._reopen(k)), "")
        if back and item.id[0] == "A" and not re.search(r"\d", str(a.get(item.id) or "")):
            a.pop(item.id, None)
            act = act if a else "repeat"
        got["act"], got["a"] = act, a

    def _reopen(self, iid: str) -> bool:
        """A line about themselves that was left without an answer is asked again."""
        item = self.item(iid)
        if not item or item.status != "unanswered":
            return False
        item.status, item.asks, item.free, item.flag, item.odd = "open", 0, 0, "", []
        return True

    @staticmethod
    def _not_told(item: Item, value: str, said: str) -> bool:
        """Put down for a line nobody has asked yet, and not in what they said: the model's own. It is asked."""
        if item.id[0] != "C" or item.asks or re.search(DONT_KNOW, value, re.I):
            return False
        number = re.search(r"\d", speech.digits(said))
        if said and not number and re.search(r"\d\d" if len(said.split()) > 4 else r"\d", value):
            return True
        if "blood pressure reading" in item.text:
            return not re.search(r"\d", speech.digits(value))
        return bool(re.match(r"When\b", item.text)) and value.isascii() and not _WHEN.search(value) and not _SPAN.search(value)

    def _ask_list_again(self, item: Item | None, fresh: list) -> None:
        """"COVID" is no answer to "any ear, nose or eye problems?": once its own questions are done, that one is asked again."""
        if fresh and item and item.id in NAMES_CONDITION - SYMPTOMS - self.asked_twice and _is(item.value, "yes") and not any(
                c.card == UNIVERSAL or item.id in CARDS[c.card][0] for c in self.conditions if not c.dropped and (c in fresh or c.question == item.id)):
            self.asked_twice.add(item.id)
            item.value, item.more, item.flag, item.status, item.asks, item.free = "", "", "", "open", 0, 0

    # -- what a plain yes or no answers, when it is not the form's own question ----------------
    def _settle(self, item: Item, got: dict, said: str) -> list[str] | None:
        """Refusals, and the answer to something asked in between. Returns what is to be said now; None: read the reply as always (``got`` may be changed)."""
        answers = {line_id(k): v for k, v in got["a"].items()} if isinstance(got.get("a"), dict) else {}
        value, act = str(answers.get(item.id) or "").strip(), str(got.get("act") or "answer")
        kind, reply = item.check[0] if item.check else "", yes_no(said)
        if kind == "refuse":
            item.check = ()
            if only_yes(said) and not got.get("new"):
                return self._refused(item)
            if reply == "no" and len(said.split()) <= 5 and not got.get("new") and not REFUSES.search(said):
                item.free += 1
                return ["They are willing to answer after all. Thank them in two or three words and ask the question again."]
        if act not in ("stop", "human", "correct") and item.id != "R1" and not got.get("new") and (act == "refuse" or REFUSAL.match(value) or (REFUSES.search(said) and (not value or _is(value, "(?:yes|no)") and len(value.split()) == 1))):
            item.declined += 1
            if item.declined > 1:
                return self._refused(item)
            item.check, item.free = ("refuse",), item.free + 1
            return ['They would rather not answer this. Say in a kind way, in these words: "I understand. This is needed for your insurance application. Is it all right if I note that you prefer not to answer?" Say nothing else, and do NOT ask the form\'s question now.']
        if kind == "name" and act in ("answer", "correct", "unclear"):
            return self._name_settled(item, got, answers, value, said, reply)
        if kind == "told" and act in ("answer", "correct"):
            self._told_settled(item, got, answers, value, said, reply)
        return None

    def _refused(self, item: Item) -> list[str]:
        item.check, item.more, item.ask_as = (), "", ""
        if item.id in ("A2", "D1"):  # without their consent, or their declaration, it cannot be taken as given
            item.value, item.status = "no", "done"
        else:
            item.value, item.status, item.flag = "", "refused", DECLINED
        return []

    def _doubtful_name(self, item: Item, value: str, said: str) -> str:
        """A name on no list: asked once more, or spelled. A name they have spelled: read back, once."""
        if not MEDICINE_NAME.search(item.text) or re.match(rf"no\b|{DONT_KNOW[1:]}", value, re.I) or item.tries >= MAX_ASKS or self.next_id() != item.id:
            return ""  # another line comes next (an illness just told): a "yes" would answer that one, so the name is only flagged
        letters = next(iter(speech.spelled(said)), "")
        meant = next((n for n in (letters, letters[1:]) if n in medicines.NAMES), "") or (medicines.like(letters) if letters else "")
        found = [f for f in medicines.doubts(value, KNOWN_WORDS) if f[0] not in item.doubted and f[1] not in item.doubted]
        if meant and meant not in item.doubted and len(item.doubted) < 3:
            heard = letters
        elif found and len(item.doubted) < 2:
            heard, meant = found[0]
        else:
            return ""
        item.doubted.append(meant or heard)
        item.value, item.status, item.check, item.free = value, "open", ("name", heard, meant), item.free + 1
        item.more = "the name of the medicine, to be sure of it"
        ask = f'"I heard {meant.title()}. Is that right?"' if meant else f'"I heard {heard.title()}. Could you please say the name again, or spell it for me?"'
        return f"{item.id}: the name of the medicine is not certain. Ask only this, in these words: {ask} Never say what it is for."

    def _name_settled(self, item: Item, got: dict, answers: dict, value: str, said: str, reply: str) -> list[str] | None:
        """The answer to "I heard Glycomet. Is that right?" or to "Could you spell it?"."""
        _, heard, meant = item.check
        old, item.check, item.more = item.value, (), ""
        letters = next(iter(speech.spelled(said)), "")
        again = re.sub(r"^(?:yes|no)\b[\s,.]*|\b(?:it is|it's|i said|i take)\b", "", value, flags=re.I).strip(" .,")
        named = medicines.named(again) or medicines.named(said)
        if meant and reply == "yes" and not (named and meant not in named):
            name = meant
        elif letters:
            name = next((n for n in (letters, letters[1:]) if n in medicines.NAMES), "") or letters
        elif named:
            name = named[0]
        elif found := medicines.doubts(again or said, KNOWN_WORDS):
            name = found[0][1] or found[0][0]
        elif reply == "no" and meant and item.tries < MAX_ASKS:
            item.value, item.more, item.check, item.free = old, "the name of the medicine", ("name", heard, ""), item.free + 1
            return [f'{item.id}: it is not {meant.title()}. Say sorry in two words and ask them to say the name of the medicine again, or to spell it. Nothing else.']
        else:
            name = heard
        if heard.lower() not in old.lower():  # spelled one way, written down another ("folitraks")
            words = re.findall(r"[a-z]{4,}", old.lower())
            heard = next(iter(difflib.get_close_matches(heard, words, 1, 0.7) or difflib.get_close_matches(meant, words, 1, 0.7)), heard)
        if re.search(r"\d", again) and len(medicines.named(old)) < 2 and name.lower() in again.lower():
            full = again  # said again with its dose
        else:
            full, n = re.subn(r"\W+".join(map(re.escape, heard.split())), name.title(), old, count=1, flags=re.I)
            full = full if n or name.lower() in full.lower() else f"{name.title()} (heard as: {old})"
        if name.lower() != heard.lower():
            item.before.append(f"heard as: {old}")
        got["act"], got["a"], item.value, item.status = "answer", {**answers, item.id: full}, "", "open"
        got.pop("more", None)
        return None

    def _told_medicine(self) -> None:
        """A medicine they have told of already, for the illness that is being asked about now: "You mentioned Metformin 500 mg. Is that for your diabetes?" """
        item = self.item(self.next_id())
        c = self.condition_of(item.id) if item else None
        if not c or item.asks or item.value or item.ask_as or not MEDICINE_NAME.search(item.text):
            return
        for source in [i for i in self.all_items() if i is not item and i.status == "done" and MEDICINE_NAME.search(i.text)]:
            for m in medicines.named(source.value):
                if c.card not in medicines.telling(m) or self.condition_of(source.id) is c:
                    continue
                told = self._part(source.value, m)
                item.check = ("told", m, source.id)
                item.ask_as = f"You mentioned {told}. Is that for your {c.name}, and do you take anything else for it?"
                return

    @staticmethod
    def _part(value: str, name: str) -> str:
        """"Metformin 500 mg twice a day" out of a list of medicines."""
        words = r"\W+".join(map(re.escape, name.split()))
        m = re.search(rf"\b{words}\b", value, re.I)
        if not m:
            return name.title()
        rest = value[m.end():]
        ends = [x.start() for n in medicines.named(rest) if (x := re.search(re.escape(n.split()[0]), rest, re.I))]
        return re.sub(r"[\s,;.]*(?:\band\b)?[\s,;.]*$", "", value[m.start():m.end()] + rest[:min(ends, default=len(rest))])

    def _told_settled(self, item: Item, got: dict, answers: dict, value: str, said: str, reply: str) -> None:
        """The answer to "Is that for your diabetes, and do you take anything else for it?"."""
        _, name, where = item.check
        source, item.check, item.ask_as = self.item(where), (), ""
        rest = re.sub(r"^(?:yes|no)\b[\s,.]*", "", value, flags=re.I)
        if not source or (reply or yes_no(value)) == "no" or not (reply or yes_no(value) or name in medicines.named(value)):
            if not medicines.named(rest):  # "No": then what do they take for it? Asked in the form's own words
                answers.pop(item.id, None)
                item.free += 1
                got["a"] = answers
            return
        told, more = self._part(source.value, name), [m for m in medicines.named(rest) if m != name]
        got["act"], got["a"] = "answer", {**answers, item.id: "; ".join([told, *(self._part(rest, m) for m in more)])}
        c = self.condition_of(source.id)
        if c and c.card not in medicines.cards(name):  # it stood under the wrong illness
            source.before.append(source.value)
            left = [self._part(source.value, m) for m in medicines.named(source.value) if m != name]
            source.value, source.more, source.flag = "; ".join(left), "", ""
            self.flags = [f for f in self.flags if not f.startswith(f"{c.name}: {name.title()} is not usually")]
            if not left:
                source.status, source.asks, source.free, source.doubted, source.odd = "open", 0, 0, [], []
                source.ask_as = f"And which medicine do you take for your {c.name}, with its dosage and how often?"

    def _told_before(self, asked: Item) -> str:
        """What is on the form already that a "no" to this question goes against. ponytail: hospital stays, surgery and medicines only."""
        stay = re.search(r"hospitali[sz]", asked.text)
        pills = re.search(r"taking any medicines(?!.*not discussed)", asked.text)
        for c in self.conditions if stay or pills else []:
            for i in c.items if not c.dropped else []:
                low = i.value.lower()
                if i.status != "done" or re.match(rf"(?:no|none|never|not|nothing)\b|{DONT_KNOW[1:]}|non.?surg", low):
                    continue
                if stay and (re.search(r"\b(?:hospitali[sz]ed|admitted|inpatient|surg(?:ery|ical)|operat)", low) or (_is(low, "yes") and re.search(r"(?:been|you) hospitali[sz]ed(?! or)", i.text))):
                    return f"{'surgery' if re.search('surg|operat', low) else 'a hospital stay'} for {c.name}"
                if pills and "dosage" in i.text and re.search(r"[a-z]{4,}", low):
                    return f"a medicine for {c.name} ({i.value[:60]})"
        return ""

    def _wrong_medicine(self, item: Item, value: str) -> str:
        """A medicine that is never for this illness, by the official lists: misheard, or for another one. Asked about once."""
        c = self.condition_of(item.id)
        if not c or not MEDICINE.search(item.text) or c.card not in medicines.CARDS:
            return ""
        odd = [m for m in medicines.named(value) if medicines.telling(m) and c.card not in medicines.cards(m)]
        if not odd:
            return ""
        names = " and ".join(m.title() for m in odd)
        if item.odd:
            self._flag(f"{c.name}: {names} is not usually given for this. The applicant was asked about it once.")
            return ""
        item.odd.append(value)
        item.free += 1  # asked again because of us, not because they did not answer
        return (f"{item.id}: {names} was heard, as a medicine for {c.name}. It may have been misheard, or be for something else. It is NOT saved. "
                f"Say the name you heard and ask whether that is right, and what they take for {c.name}. Never say what {names} is for.")

    def medicines_told(self) -> list[tuple[str, frozenset]]:
        """Medicines they named that speak for an illness they did not tell of, with the conditions each is for."""
        cards = {c.card for c in self.conditions if not c.dropped}
        text = ". ".join([i.value for i in self.all_items() if i.status == "done" and (MEDICINE.search(i.text) or i.id[0] == "M")] + self.notes)
        return [(m, medicines.telling(m)) for m in medicines.named(text) if medicines.telling(m) and not medicines.telling(m) & cards]

    def _wonder_about_medicine(self, current: str) -> None:
        """"Glycomet", and no diabetes told: "Have you ever been diagnosed with diabetes?" comes next, once for each illness."""
        val = {i.id: i for i in self.form}
        if any(_is(val[p].value, "yes") and val[k].status == "open" for p, kids in AFTER_YES.items() for k in kids):
            return  # what it is for is about to be told
        for m, cards in self.medicines_told():
            card = next((c for c in ASK_ABOUT if c in cards and not (cards <= SHARED and c in self.wondered.values())), "")
            if not card or card in self.wondered.values() or any(val[q].status == "open" for q in CARDS[card][0]):
                continue  # its own question is still to come
            new = Item(f"Q{91 + len(self.wondered)}", f"You mentioned {m.title()}. Have you ever been diagnosed with {ASK_ABOUT[card]}?")
            self.wondered[new.id] = card
            at = next((n for n, i in enumerate(self.form) if i.status == "open" and i.id[0] != "A" and i.id != current), len(self.form))
            self.form.insert(at, new)
            return

    def _look_for_illness(self, current: str, said: str = "") -> None:
        """Sets ``unplaced`` where the answer names an illness or symptom that no condition stands for yet."""
        known = set().union(*(_illness_words(f"{c.name} {c.card}") for c in self.conditions if not c.dropped))
        if current[0] in "CM" and (medicines.named(said) or re.search(r"\b(?:tablets?|medicines?|medication|pills?|goli|mg)\b", said, re.I)):
            # "Metformin is for my sugar", whatever had been asked.
            named = [n for n in re.findall(r"\bfor (?:my |the )?([a-z ]{2,40}?)(?= tablets?\b| medicines?\b| i\b| and\b|[,;.]|$)", said.lower())
                     if _illness_words(n) and not _illness_words(n) & known and not re.search(rf"\b(?:{_N}|last|past|now|long|while|years?|months?|weeks?|days?|wife|husband|mother|father|son|daughter|it|that|this|them)\b", n)]
            if named:
                self.unplaced = "; ".join(named)
                return
        item = self.item(current)
        value = re.sub(r"^yes\W*", "", item.value, flags=re.I) if item else ""
        if not value or _is(item.value, "no") or re.search(DONT_KNOW, value, re.I):
            return
        if current in SYMPTOMS:
            named = [] if any(c.question == current and not c.dropped for c in self.conditions) else [value]
        elif current in MAY_NAME_ILLNESS:
            named = re.findall(r"\bfor (?:my |the |his |her )?([^,;.]+?)(?=[,;.]| and |$)", value) if "each medicine" in item.text else [value]
            named = [n for n in named if _illness_words(n) and not _illness_words(n) & known]
        elif current in NAMES_CONDITION and _is(item.value, "yes") and re.search(r"[a-z]{4,}", value, re.I):
            named = [] if _illness_words(value) & known or any(c.question == current or current in CARDS[c.card][0] for c in self.conditions if not c.dropped) else [value]
        else:
            return
        self.unplaced = "; ".join(named)

    def place(self, current: str) -> None:
        """The model was asked for the illness and named none: a symptom gets the general questions, the rest goes to a person."""
        if self.unplaced and current in SYMPTOMS:
            self.add_condition(UNIVERSAL, self.unplaced, current)
            self._follow_on()
        elif self.unplaced and current not in NAMES_CONDITION:  # there the form asks which condition it is
            self._flag(f"They said \"{self.unplaced}\": check whether questions about it are still to be asked.")
        self.unplaced = ""

    def _follow_on(self) -> None:
        """What one answer means for other questions - rules, not the model's to forget."""
        for c in self.conditions:
            _branches(c.items, c.name)
        val = {i.id: i for i in self.form}
        for q, card in self.wondered.items():
            if val[q].status == "done" and _is(val[q].value, "yes") and not any(c.card == card and not c.dropped for c in self.conditions):
                self.add_condition(card, re.sub(r"^an? | or another.*|, such.*", "", ASK_ABOUT[card]), q)
        for parent, kids in AFTER_YES.items():
            if val[parent].status in ("done", "refused"):
                for k in kids:
                    if not _is(val[parent].value, "yes") and val[k].status == "open":
                        val[k].status = "skipped"
                    elif _is(val[parent].value, "yes") and val[k].status == "skipped":
                        val[k].status = "open"
        gender = val["A5"]
        if gender.status == "done" and not re.search(r"\bfemale|\bwoman", gender.value, re.I) and _is(gender.value, "(?:male|man)"):
            for k, i in val.items():
                if k.rstrip("abcdefgh") in FEMALE:
                    i.status = "skipped"
        for k, i in val.items():
            if "currently pregnant" in i.text and _is(i.value, "yes"):
                self.add_condition(next((c for c in CARDS if "Pregnancy" in c), UNIVERSAL), "Pregnancy", k)
        if val["D1"].status == "done" and _is(val["D1"].value, "no"):
            self._flag("The applicant did not agree with the final declaration.")
        if val["A2"].status == "done" and _is(val["A2"].value, "no") and not self.ended:
            self.ended = "The applicant did not agree to go on."
            self._flag(self.ended)
        for q in NAMES_CONDITION:
            i = val[q]
            named = any(c.question == q and not c.dropped and (q not in self.asked_twice or c.card == UNIVERSAL or q in CARDS[c.card][0]) for c in self.conditions)
            if i.status == "done" and _is(i.value, "yes") and not named and i.asks < MAX_ASKS and not i.flag and not i.odd:
                # "Yes" to a list of illnesses says nothing until it is known which.
                told = any(q in CARDS[c.card][0] for c in self.conditions if not c.dropped)
                if not told:
                    i.status, i.more = "open", "which condition it is"
            elif i.status == "open" and i.more == "which condition it is" and named:
                i.status, i.more = "done", ""

    def _check(self, item: Item, value: str) -> str:
        """Why this value cannot be right, or "". Said again just the same, or a third time, it is kept and flagged."""
        why = ""
        n = re.search(r"\d+(?:\.\d+)?", value)
        if item.id in ("A6", "A7"):
            low, high, unit = (90, 230, "cm") if item.id == "A6" else (25, 250, "kg")
            if not n:
                why = "no number was heard"
            elif item.id == "A6" and re.search(r"\d\W*(?:feet|foot|ft)\b", value, re.I) and "cm" not in value:
                m = re.fullmatch(r"([4-7])(\d|1[01])", n[0])
                why = f"{n[0]} feet is not possible for an adult" + (f"; ask whether they mean {m[1]} feet {m[2]} inches" if m else "")
            elif not low <= float(n[0]) <= high:
                why = f"{n[0]} {unit} is not possible for an adult"
        elif item.id == "A4":
            m = re.fullmatch(r"(\d{4})-(\d\d?)-(\d\d?)", value)
            try:
                born = date(*map(int, m.groups())) if m else None
            except ValueError:
                born = None
            if m and born is None:
                why = "there is no such day in the calendar"
            elif born is None:
                why = "the full date (day, month and year) was not heard"
            elif not 0 <= (date.today() - born).days <= 115 * 366:
                why = "that date of birth is not possible"
        elif item.id[0] == "C" and "blood pressure reading" not in item.text:
            why = self._odd_time(item.text, value)
        elif "blood pressure reading" in item.text:
            wrong = [x for x in re.findall(r"\d+", value) if int(x) > 300]
            pair = re.search(r"(\d+)\s*(?:by|over|/|and|upon)\s*(\d+)", value, re.I)
            if pair and not wrong and not (50 <= int(pair[1]) <= 300 and 30 <= int(pair[2]) <= 200 and int(pair[1]) > int(pair[2])):
                why = f"{pair[0]} cannot be a blood pressure"
            if wrong:
                why = f"{wrong[0]} is not a blood pressure; it is two numbers, such as one over another"
        if not why:
            item.flag = ""
            return ""
        item.odd.append(value)
        if (n and item.odd.count(value) >= 2) or len(item.odd) >= MAX_ASKS:
            item.flag = f"unverified: {why}"
            return ""
        return f"{item.id}: {why} (heard: {value}). It is NOT saved. Say what you heard and ask again."

    def _times_again(self, born: str) -> list[str]:
        """The date of birth was put right: what was told before it is looked at once more ("diagnosed in 1998", born in 2001)."""
        out, now, self.item("A4").value = [], self.item("A4").value, born
        for c in self.conditions:
            for i in c.items if not c.dropped else []:
                why = self._odd_time(i.text, i.value) if i.status == "done" else ""
                if why:
                    i.before.append(i.value)
                    i.value, i.status, i.more, i.asks, i.free = "", "open", "", 0, 0
                    out.append(f"{i.id}: with the new date of birth, {why}. It is empty now. Say that in a few words and ask it again.")
        self.item("A4").value = now
        return out

    def _odd_time(self, text: str, value: str) -> str:
        """A time that cannot be: before they were born, still to come, or longer than their life."""
        today, born = date.today(), re.match(r"\d{4}", self.item("A4").value or "")
        born = int(born[0]) if born else 1900
        dated = re.search(r"\bwhen\b|\bdates?\b|consultation|diagnosed|since", text, re.I)
        for y in re.findall(r"\b\d{4,}\b(?!\s*(?:mg|mcg|ml|iu|units?|steps|cal))" if dated else r"\b(?:19|20)\d\d\b(?!\s*(?:mg|mcg|ml|iu|units?|steps|cal))", value, re.I):
            if not born <= int(y) <= today.year:
                return f"{y} cannot be the year" + (", it is still to come" if today.year < int(y) < 2200 else ", they were not born yet" if 1800 < int(y) < born else "")
        for m in re.finditer(rf"\b({'|'.join(_MONTHS)})[a-z]*\W+(?:\d\d?\w*\W+)?{today.year}\b|\b{today.year}-(\d\d)\b", value, re.I):
            if (int(m[2]) if m[2] else _MONTHS.index(m[1].lower()) + 1) > today.month:
                return f"{m[0]} is still to come"
        if dated and re.search(r"\b(?:tomorrow|next (?:week|month|year))\b", value, re.I) and not re.search(r"\b(?:last|ago|yesterday)\b", value, re.I):
            return "that day is still to come"
        for n in re.findall(rf"\b({_N})[\s-]*years?\b(?! old)", value, re.I):
            years = float(_NUMBERS.get(n.lower(), n))
            if years > today.year - born:
                return f"{n} years is longer than they have lived"
        return ""

    def _flag(self, text: str) -> None:
        if text not in self.flags:
            self.flags.append(text)

    # -- the report -------------------------------------------------------------------------
    def report(self) -> dict:
        def row(i: Item) -> dict:
            return {
                "id": i.id, "question": "Consent to proceed" if i.id == "A2" else "Final declaration" if i.id == "D1"
                else "Applicant confirmed the summary" if i.id == "R1" else i.text,
                "answer": i.value, "status": i.status, "needs_review": i.flag or i.more, "corrected_from": i.before,
            }

        rows = {i.id: row(i) for i in self.form}
        conditions = [
            {"id": c.id, "name": c.name, "script": c.card, "told_at": c.question, "withdrawn": c.dropped, "answers": [row(i) for i in c.items]}
            for c in self.conditions
        ]
        review = list(self.flags)
        for m, _ in self.medicines_told():
            review.append(f"They named {m.title()} ({', '.join(medicines.NAMES[m])}), a medicine for: {', '.join(medicines.uses(m)[:3])}. They told of no such illness.")
        for r, where in [(r, "") for r in rows.values()] + [(r, c["name"] + ": ") for c in conditions if not c["withdrawn"] for r in c["answers"]]:
            if r["status"] in ("open", "unanswered", "refused") or (r["status"] == "done" and (r["needs_review"] or _is(r["answer"], "(?:don'?t|do not|does not|not) (?:know|remember|sure)"))):
                review.append(f"{where}{r['question']} - {r['needs_review'] or ('not asked or not finished' if r['status'] == 'open' else r['answer'] or 'not answered')}")
        return {
            "applicant": {k: rows[i]["answer"] for k, i in (("name", "A3"), ("date_of_birth", "A4"), ("gender", "A5"), ("height", "A6"), ("weight", "A7"))},
            "consent": rows["A2"]["answer"],
            "screening": [r for k, r in rows.items() if k[0] == "Q"],
            "conditions": conditions,
            "additional": [r for k, r in rows.items() if k[0] == "M"],
            "confirmed": rows["R1"]["answer"], "declaration": rows["D1"]["answer"],
            "also_told": self.notes, "needs_review": review, "complete": not self.ended and self.next_id() == "END",
        }


def _list(x) -> list:
    return x if isinstance(x, list) else [x] if isinstance(x, (str, dict)) and x else []
