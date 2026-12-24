"""Checks for the call on the JSON script (flow.py): times that cannot be, medicines against the official lists,
and one look-up at Gemini for a name that is on no list.

Only the name of the medicine goes to Gemini: no name of a person, no answer, nothing else of the call.
"""
import calendar
import difflib
import json
import os
import re
from datetime import date

import aiohttp

import call_log
import form
import medicines
import speech

#: A time that cannot be is asked about this often; then it is kept as they said it, with a flag.
MAX_ODD = 3
_NAMES = "january february march april may june july august september october november december".split()
_MONTH = "|".join(_NAMES + [m[:3] for m in _NAMES if m != "may"] + ["sept"])
_NOT_A_YEAR = r"(?!\s*(?:mg|mcg|ml|iu|units?|steps|cal))"


def _day(y: int, m: int, d: int) -> bool:
    return 1 <= m <= 12 and 1 <= d <= calendar.monthrange(y, m)[1]


def birth(value: str, today: date | None = None) -> tuple[str, bool]:
    """(why this date of birth cannot be right, whether that is impossible rather than only incomplete); ("", False) when it is fine."""
    today = today or date.today()
    m = re.fullmatch(r"(\d{4})-(\d\d?)-(\d\d?)", value.strip())
    if not m:
        return "the full date of birth (day, month and year) was not heard", False
    y, mo, d = map(int, m.groups())
    if not _day(y, mo, d):
        return "there is no such day in the calendar", True
    if date(y, mo, d) > today:
        return "that date of birth is still to come", True
    if (today - date(y, mo, d)).days > 115 * 366:
        return "nobody is that old", True
    return "", False


def too_early(value: str, illness: str, year: int, today: date | None = None) -> str:
    """Why this time cannot be right for an illness nobody had before ``year`` (the script's "first_known"). "" if it can."""
    today = today or date.today()
    years = [int(y) for y in re.findall(r"\b(?:19|20)\d\d\b" + _NOT_A_YEAR, value, re.I)]
    years += [today.year - int(form._NUMBERS.get(n.lower(), n)) for n in re.findall(r"\b(\d{1,2}|[a-z]+)\s+years?\s+(?:ago|back|before)\b", value, re.I) if str(form._NUMBERS.get(n.lower(), n)).isdigit()]
    early = [y for y in years if y < year]
    return f"{early[0]} cannot be the year: {illness} was first known in {year}" if early else ""


def odd_time(question: str, kind: str, value: str, born: date | None, today: date | None = None) -> str:
    """Why a time in this answer cannot be right: not in the calendar, still to come, before they were born, or longer than they have lived. "" if none."""
    today = today or date.today()
    first = born.year if born else today.year - 120
    age = today.year - born.year - ((today.month, today.day) < (born.month, born.day)) if born else None
    dated = kind in ("date", "month") or bool(re.search(r"\bwhen\b|\bdates?\b|consultation|diagnosed|since", question, re.I))
    for y, m, d in re.findall(r"\b(\d{4})-(\d\d?)-(\d\d?)\b", value):
        if not _day(int(y), int(m), int(d)):
            return f"{y}-{m}-{d} is not a day in the calendar"
    for m in re.finditer(rf"\b(?:{_MONTH})\W+'?(\d\d)\b(?!\W*(?:\d|st\b|nd\b|rd\b|th\b))", value, re.I):
        if int(m[1]) > 31:  # "Jan 97": no day has that number, it is the year
            y = 2000 + int(m[1]) if 2000 + int(m[1]) <= today.year else 1900 + int(m[1])
            if y < first:
                return f"{y} cannot be the year, they were not born yet"
    for m in re.finditer(rf"\b(\d\d?)(?:st|nd|rd|th)?\s+(?:of\s+)?({_MONTH})\b(?:\W+(\d{{4}})\b)?|\b({_MONTH})\s+(\d\d?)(?:st|nd|rd|th)?\b(?:\W+(\d{{4}})\b)?", value, re.I):
        d, name, y = (m[1], m[2], m[3]) if m[1] else (m[5], m[4], m[6])
        if not m[1] and not y and int(d) > 31 and not re.search(r"\d(?:st|nd|rd|th)\b", m[0], re.I):
            continue  # a year in two figures, looked at above
        if not _day(int(y) if y else 2000, [n[:3] for n in _NAMES].index(name[:3].lower()) + 1, int(d)):
            return f"{m[0]} is not a day in the calendar"
    for y in re.findall((r"\b\d{4,}\b" if dated else r"\b(?:19|20)\d\d\b") + _NOT_A_YEAR, value, re.I):
        if not first <= int(y) <= today.year:
            return f"{y} cannot be the year" + (", it is still to come" if today.year < int(y) < 2200 else ", they were not born yet" if 1800 < int(y) < first else "")
    for m in re.finditer(rf"\b({_MONTH})\W+(?:\d\d?\w*\W+)?{today.year}\b|\b{today.year}-(\d\d)\b", value, re.I):
        if (int(m[2]) if m[2] else [n[:3] for n in _NAMES].index(m[1][:3].lower()) + 1) > today.month:
            return f"{m[0]} is still to come"
    if dated and re.search(r"\b(?:tomorrow|next (?:week|month|year))\b", value, re.I) and not re.search(r"\b(?:last|ago|yesterday)\b", value, re.I):
        return "that day is still to come"
    if age is None:
        return ""
    number = lambda n: float(form._NUMBERS.get(n.lower(), n))  # noqa: E731
    for n in re.findall(rf"\b({form._N})[\s-]*years?\b(?! old)", value, re.I):
        if number(n) > today.year - first:
            return f"{n} years is longer than they have lived"
    for n in re.findall(rf"\b(?:when i was|at (?:the )?age(?: of)?|aged?|i was)\s+(?:about |around |only )?({form._N})\b(?!\s*(?:mg|times?|days?|weeks?|months?|in\b))|\b({form._N})[\s-]*years? old\b", value, re.I):
        said = n[0] or n[1]
        if number(said) > age:
            return f"they are not {said} years old yet"
    return ""


def odd_measure(what: str, text: str) -> tuple[str, bool]:
    """(why this height or weight cannot be an adult's, whether that is impossible and not only incomplete)."""
    n = re.search(r"\d+(?:\.\d+)?", text)
    if not n:
        return "no number was heard", False
    value = float(n[0])
    if what == "height":
        feet = re.search(r"(\d+(?:\.\d+)?)\s*(?:feet|foot|ft\b|')\s*(?:and\s*)?(?:(\d+(?:\.\d+)?)\s*(?:inch(?:es)?|in\b|\")?)?", text, re.I)
        metres = re.search(r"(\d+(?:\.\d+)?)\s*(?:m\b|met(?:er|re)s?\b)", text, re.I)
        if feet and float(feet[2] or 0) >= 12:
            return f"{feet[0].strip()} cannot be: there are only 12 inches in a foot", True
        cm = float(feet[1]) * 30.48 + float(feet[2] or 0) * 2.54 if feet else float(metres[1]) * 100 if metres else value if value > 8 else value * 30.48
        return ("", False) if 90 <= cm <= 230 else (f"{text.strip()} is not possible as an adult's height", True)
    unit = re.search(r"\b(pounds?|lbs?|quintals?|stones?)\b", text, re.I)  # this line only: a kidney stone is no weight
    kg = value * {"p": 0.4536, "l": 0.4536, "q": 100, "s": 6.35}[unit[1][0].lower()] if unit else value
    return ("", False) if 25 <= kg <= 250 else (f"{text.strip()} is not possible as an adult's weight", True)


def odd_pressure(text: str) -> tuple[str, bool]:
    """A blood pressure is two numbers, the first the larger, and neither beyond what a person can have."""
    wrong = [x for x in re.findall(r"\d+", text) if int(x) > 300]
    if wrong:
        return f"{wrong[0]} is not a blood pressure; it is two numbers, such as one over another", True
    pair = re.search(r"(\d+)\s*(?:by|over|/|and|upon)\s*(\d+)", text, re.I)
    if pair and not (50 <= int(pair[1]) <= 300 and 30 <= int(pair[2]) <= 200 and int(pair[1]) > int(pair[2])):
        return f"{pair[0]} cannot be a blood pressure", True
    return "", False


# -- medicines ----------------------------------------------------------------------------------
#: The conditions of medicines.py (named after script.txt) and the same ones in the JSON script.
CARD_OF = {
    "Hypertension": "hypertension", "High Cholesterol": "high_cholesterol", "Deep Vein Thrombosis (DVT)": "deep_vein_thrombosis", "Diabetes": "diabetes",
    "Thyroid Disorder": "thyroid", "Hormonal Disorders (PCOS/PCOD, Adrenal or Pituitary)": "hormonal", "Asthma / Bronchitis / COPD": "asthma_copd",
    "Peptic Ulcer / Gastritis / GERD / IBS / Colitis": "peptic_ulcer_gastritis", "Cancer / Malignancy": "cancer", "Eczema / Psoriasis / Chronic Skin Conditions": "skin_condition",
    "Migraines / Chronic Headaches": "migraine_headache", "Epilepsy / Fits / Seizures": "epilepsy", "Mental Health Conditions": "mental_health", "Arthritis / Gout": "arthritis_gout",
    "Kidney Disease / Prostate / UTI": "kidney_prostate_uti", "Anaemia / Abnormal Blood Tests": "anaemia", "Food / Drug / Dust / Skin / Seasonal Allergies": "allergy",
    "Heart Attack / Coronary Artery Disease": "heart", "Stroke / TIA / Paralysis": "stroke", "Tuberculosis": "tuberculosis", "Fever / COVID-19 / Dengue / Typhoid": "fever_covid_dengue_typhoid",
}
_OLD = {new: old for old, new in CARD_OF.items()}
#: What is asked about when a medicine speaks for an illness nobody told of, the first that fits.
ASK = {CARD_OF[card]: words for card, words in form.ASK_ABOUT.items() if card in CARD_OF}
#: Questions whose answer names medicines.
MED_LINE = re.compile(r"medic|tablet|dosage|inhaler|eye drops|insulin|blood thinner|antivir|steroid", re.I)


def speaks_for(name: str) -> set[str]:
    """The conditions a medicine on the lists speaks for: those of each thing in it that is for nothing else."""
    return {CARD_OF[c] for c in medicines.telling(name) if c in CARD_OF}


def never_for(name: str, kind: str) -> bool:
    """By the lists, this medicine is never given for that condition."""
    old = _OLD.get(kind)
    return bool(old in medicines.CARDS and medicines.telling(name) and old not in medicines.cards(name))


def from_uses(uses: list[str]) -> set[str]:
    """The same, for a medicine that only Gemini knew: by the illnesses it named."""
    cards = {c for c, (use, _) in medicines.CARDS.items() if any(re.search(use, str(u), re.I) for u in uses)}
    return {CARD_OF[c] for c in cards} if cards and cards <= medicines.TELLING else set()


#: The same conditions in plain words: Gemini is asked to choose among them.
KINDS = {
    "hypertension": "high blood pressure", "high_cholesterol": "high cholesterol", "deep_vein_thrombosis": "blood clots", "diabetes": "diabetes", "thyroid": "a thyroid disorder",
    "hormonal": "a hormonal disorder", "asthma_copd": "asthma, bronchitis or COPD", "peptic_ulcer_gastritis": "ulcer, gastritis or acidity", "cancer": "cancer",
    "skin_condition": "eczema, psoriasis or another skin condition", "migraine_headache": "migraine", "epilepsy": "epilepsy or fits", "mental_health": "depression, anxiety or another mental illness",
    "arthritis_gout": "arthritis or gout", "kidney_prostate_uti": "kidney disease, prostate or urinary infection", "anaemia": "anaemia", "allergy": "allergy", "heart": "heart disease",
    "stroke": "stroke", "tuberculosis": "tuberculosis", "fever_covid_dengue_typhoid": "fever or an infection",
}
_TELLING = {CARD_OF[c] for c in medicines.TELLING}


def gemini_kinds(found: dict) -> set[str]:
    """The conditions Gemini gave for a medicine, among ours."""
    return {c for c in found.get("conditions") or [] if c in KINDS} or from_uses(found.get("uses") or [])


def gemini_speaks_for(found: dict) -> set[str]:
    """Those of them it speaks for: only where it is for little else, as with the lists."""
    kinds = gemini_kinds(found)
    return kinds if kinds and kinds <= _TELLING and len(kinds) <= 2 else set()


#: Ordinary words that stand where a name could ("the same as the earlier ones", "I also take"): never the name of a medicine.
ORDINARY = frozenset(
    "also earlier later same ones besides along together both each every those them they then than have takes used into over under again already even less most "
    "everything because until while whose been being were will would shall should might must done doing give getting known thought said says saying mean means meant "
    "right wrong correct fine good well really first second third time times thrice yearly noon today tomorrow yesterday number numbers frequency strength "
    "mentioned noted listed above below previous previously apart except including plus dont know sure asked answer question".split())


def near(word: str, said: set[str]) -> bool:
    """The word is among those they said, or sounds like one of them ("Zorvanix", written down for "Zorvanex")."""
    return word in said or any(medicines.sound(word) == medicines.sound(w) for w in said if w[:1] == word[:1]) or bool(difflib.get_close_matches(word, said, 1, 0.8))


def doubts(text: str) -> list[tuple[str, str]]:
    """What was heard as the name of a medicine and is on no list, with the one it sounds like, or "": ("amlo difeen", "amlodipine"), ("zorvanex", "").
    medicines.py leaves a name it does not know alone where there is no list of brands; here Gemini can still be asked."""
    out = medicines.doubts(text, form.KNOWN_WORDS | ORDINARY)
    if medicines._local:
        return out
    for part in re.split(r"[,;.&+/]| and | plus | also ", speech.roman(text).lower()):
        new = [w for w in re.findall(r"[a-z]+", part) if len(w) > 3 and w not in medicines.PLAIN and w not in form.KNOWN_WORDS and w not in ORDINARY and not re.search(r"(?:ly|ing|ed)$", w)]
        if new and not medicines.named(part) and all(new[0] != heard for heard, _ in out):
            out.append((new[0], medicines.like(new[0])))
    return out


# -- Gemini, for a name on no list ------------------------------------------------------------------
GEMINI_URL = os.getenv("GEMINI_URL", "https://generativelanguage.googleapis.com/v1beta/interactions")  # another address only in tests
GEMINI_MODEL = "gemini-3.8-flash"
#: For one call: names looked up at Gemini at the most (for now: to be decided), and how long one request may take.
#: A request that brings no answer is made once more, and that is all: two requests a name at the very most.
MAX_LOOKUPS, LOOKUP_SECS, LOOKUP_TRIES = 10, 6, 2
#: Said while Gemini is asked, so that the line is not silent.
CHECKING = ("Let me check this medicine.", "Let me check these medicines.")
QUESTION = (
    'Is "{name}" the name of a medicine sold in India, a brand or a generic? It was heard on a phone call and may be misspelt. '
    'Answer with one JSON object and nothing else: {{"known": true or false, "name": "its usual spelling", "generic": "what is in it", '
    '"uses": ["at most three illnesses it is mainly prescribed for, in plain words"], "conditions": ["those of the ids below it is mainly prescribed for; none if none fits"]}}. '
    'If you are not sure that it is a medicine, "known" is false. Never guess.\nIds: ' + "; ".join(f"{k} = {v}" for k, v in KINDS.items())
)


def gemini_key() -> str:
    env = call_log.ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8-sig").splitlines():
            name, _, value = line.partition("=")
            if name.strip() == "GEMINI_API_KEY" and value.strip():
                return value.strip().strip("\"'")
    return os.getenv("GEMINI_API_KEY", "").strip()


def _kept() -> dict:
    """Names looked up before, on this computer: never asked twice."""
    path = call_log.CALLS / "medicines_looked_up.json"
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (ValueError, OSError):
        return {}


async def gemini_medicine(http: aiohttp.ClientSession, key: str, name: str) -> dict:
    """What Gemini says of a name, from what it knows itself: {"known", "name", "generic", "uses", "conditions"}. One request; raises when it fails.
    Our lists are not shown to it. "conditions" only puts its answer into the words of the form, so that code can compare it."""
    name = " ".join(re.findall(r"[a-z0-9]+", name.lower()))[:60]
    kept = _kept()
    if name in kept:
        return {**kept[name], "asked_before": True}
    async with http.post(GEMINI_URL, headers={"x-goog-api-key": key, "Api-Revision": "2026-05-20"}, timeout=aiohttp.ClientTimeout(total=LOOKUP_SECS), json={
        "model": GEMINI_MODEL, "input": [{"type": "text", "text": QUESTION.format(name=name)}],
        "store": False,  # Google keeps requests for days otherwise
        "generation_config": {"max_output_tokens": 400, "thinking_level": "low"},
    }) as r:
        status, body = r.status, await r.text()
    if status != 200:
        raise RuntimeError(f"Gemini answered {status}: {body.replace(key, '(key)')[:200]}")
    data = json.loads(body)
    text = "".join(c.get("text") or "" for s in data.get("steps") or [] if s.get("type") == "model_output" for c in s.get("content") or [] if c.get("type") == "text")
    start = text.find("{")
    found, _ = json.JSONDecoder().raw_decode(text[start:]) if start >= 0 else ({}, 0)
    if not isinstance(found, dict) or "known" not in found:
        raise RuntimeError(f"Gemini gave no answer that can be read: {text[:120]}")
    out = {"known": found["known"] is True, "name": str(found.get("name") or name)[:60], "generic": str(found.get("generic") or "")[:120],
           "uses": [str(u)[:60] for u in found.get("uses") or [] if u][:3], "conditions": [c for c in found.get("conditions") or [] if c in KINDS][:4], "source": "gemini"}
    try:
        call_log.CALLS.mkdir(parents=True, exist_ok=True)
        (call_log.CALLS / "medicines_looked_up.json").write_text(json.dumps({**kept, name: out}, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass
    return out
