"""The call on the JSON script (telemer_script.json): what is known, what is asked next, and the record for the report.

No network and no model in this file (flow_checks.py has the look-up of a medicine that is on no list). flow_brain.py puts a model's reading of each reply in with ``State.apply`` and
asks ``State.next_id`` what comes next; the Recorder is handed the model to call.

    main          answers to the script's own questions, by id ("Q1", "full_name")
    conditions    C1, C2 ...: each condition the applicant told of, pointing to its follow-ups in the script
    queue         those conditions in the order they were told: finished one by one, before the list goes on
    transcript    every reply, tagged with the lines it answered

Nothing is taken out when it is done: a line with an answer is simply not open any more, so a correction can change it
and the next question follows from the state as it then is.
"""
import asyncio
import hashlib
import json
import re
import unicodedata
from datetime import date
from pathlib import Path

import flow_checks as checks
import form
import medicines
import speech

SCRIPT = json.loads(Path(__file__).with_name("telemer_script.json").read_text(encoding="utf-8"))
MAIN = [q for s in SCRIPT["sections"] for q in s["questions"]]
MAIN_BY = {q["id"]: q for q in MAIN}
SECTION = {q["id"]: s["id"] for s in SCRIPT["sections"] for q in s["questions"]}
UNIVERSAL = "universal"
COND = {c["id"]: c for c in SCRIPT["conditions"]}
COND[UNIVERSAL] = {"id": UNIVERSAL, "title": "Any other condition", "names": [], "questions": SCRIPT["universal_followups"]["questions"]}
CARD = {cid: {q["id"]: q for q in c["questions"]} for cid, c in COND.items()}
#: Screening questions where a yes must name a condition.
NAMES = {q["id"] for q in MAIN if q.get("leads_to") or q.get("use_universal_for")}
END = "END"
STOP_WORDS = MAIN_BY["consent"]["on_answer"]["No"]["say"]
#: A question is asked this often before it is left for a person; and heard this often at most, whatever they say.
MAX_ASKS, MAX_HEARD = 3, 6
#: Replies that are no answer and no failed try: they asked something back.
#: Replies about the call itself, not about the question: something else altogether, in a hurry, someone else speaking, call me later.
ASIDE = ("offtopic", "hurry", "other_person", "later")
FREE = ("repeat", "question", "complaint", "human", "stop", "wait") + ASIDE
#: A question from a test, an operation or a specialist is put in this often in a call.
MAX_SIGNS = 3
HURRY = "Would you like to finish quickly now, or shall I call you back at a better time?"
STILL_YOU = "Just to check, am I still speaking with {name}?"
CALL_BACK = "Thank you. We will call you back {when}, and carry on from where we stopped. Have a good day."
NO_ANSWER = FREE + ("unclear", "impossible")
#: They ask to hear it again: never a yes or a no, whatever was read into it.
ASKS_BACK = re.compile(r"\b(?:tell me|say (?:it|that) again|come again|repeat|pardon|what (?:did you|was (?:that|the question))|didn'?t (?:get|hear|understand|catch))\b|^\W*(?:(?:ah+|oh+|uh+|hm+)\W+)?sorry\b", re.I)
SAYS_YES_OR_NO = re.compile(r"\b(?:yes|yeah|yep|no|nope|not|never|none|nothing|haan?|nahin?|illa|howdu|haudu)\b|नहीं|हाँ|हां|ಇಲ್ಲ|ಹೌದು", re.I)
#: A time, for a question that asks when.
_TIME = re.compile(rf"\d|\b(?:ago|years?|months?|weeks?|days?|born|birth|child|since|last|recent|yesterday|today|decade|long|young|teen|age|school|college|never|not yet|haven'?t|{checks._MONTH}|{form._N})\b", re.I)
NONE_MORE = re.compile(r"^\W*(?:no(?:ne| others?| more)?|nothing(?: else)?|that'?s all|only these)\b", re.I)
#: "No, that's all" and nothing more: said after "anything else?", it adds nothing and takes nothing away.
ONLY_NONE = re.compile(r"^\W*(?:no(?:ne)?(?: others?| more| other (?:medicines?|tablets?))?|nothing(?: else| more)?|that'?s (?:all|it)|only (?:these|those))\W*$", re.I)
#: It never happened ("no scans", "I have not had one"): an answer to a question that asks when.
NEVER = re.compile(r"^\W*(?:no|none|not|never|nil|nothing)\b\W+\w|\b(?:did ?n'?t|have ?n'?t|has ?n'?t|was ?n'?t|were ?n'?t)\b|\bnot (?:done|had|taken|been|yet)\b", re.I)
#: They said no in their own words, whatever else they told.
SAID_NO = re.compile(r"^\W*(?:no|nope|nah|nahin?|illa|ille|ledu|alla|beda)\b|^\W*(?:नहीं|ಇಲ್ಲ|లేదు|இல்லை|ഇല്ല)", re.I)
#: They want the call itself to stop.
ENDS_CALL = re.compile(r"\b(?:end|cut|stop|disconnect|finish|close)\s+(?:(?:the|this|my)\s+)?(?:call|phone|line)\b|\bhang up\b", re.I)
_NOT_THAT = re.compile(r"\b(?:don'?t|do not|not|never)\W+(?:\w+\W+)?(?:end|cut|stop|disconnect|finish|close|hang)\b", re.I)
#: A note that only says which medicines they take.
_TAKES = re.compile(r"^\W*(?:(?:he|she|they|applicant)\W+)?(?:takes?|taking|is on|on|uses?|using)\b", re.I)
#: They ask for a moment to think: "just a second, let me recall". No answer, no failed try, and nobody is to hurry them.
WAITS = re.compile(r"\blet me (?:just )?(?:recall|remember|recollect|think|check|see|look)\b|\b(?:just|give me|wait|one|a|1) (?:a |one |1 )?(?:second|sec|minute|min|moment)s?\b"
                   r"|\bhold on\b|\b(?:trying|try) to (?:recall|remember|recollect)\b|\bstill (?:recalling|remembering|thinking)\b|\b(?:ek|ondu|oka|oru) (?:minute|nimisha|nimisham|nimidam)\b", re.I)
#: Words that say nothing by themselves around "I don't know" ("I don't know the exact name").
_FILL = frozenset("i the a an exact exactly name names date dates dose doses dosage value values number numbers that it this those them really quite sorry uh um of about at all any what when how "
                  "much many was is were are just no yes right now sure actually honestly its it's for my".split())
DONT_KNOW = re.compile(r"\b(?:don'?t|do not|does not|doesn'?t|not|can'?t|cannot) (?:know|remember|recall|sure)\b|\bno idea\b|\bforgot\b", re.I)
SHOWN = {"answered": "done", "does_not_know": "done", "partial": "open", "refused": "refused", "unclear": "unanswered"}
LABEL = {"consent": "Consent to proceed", "declaration": "Final declaration", "review_correct": "Applicant confirmed the summary"}


def _norm(text) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(text).lower()).strip()


def _spoken(text) -> str:
    """Their words in any script, without the marks between them: for finding what the model copied in what they said."""
    return " ".join("".join(ch if unicodedata.category(ch)[0] in "LMN" else " " for ch in str(text).casefold()).split())


def _words(text) -> set[str]:
    return {w for w in _norm(text).split() if len(w) > 3 and w not in ("pain", "problem", "problems", "issue", "issues", "disease", "condition")}


def only_unknown(text) -> bool:
    """They said they do not know, and nothing else of substance: "I don't know the name" - but not "Metformin 20 mg, and the dose of the other I don't know"."""
    text = ", ".join(map(str, text)) if isinstance(text, (list, tuple)) else str(text if text is not None else "")
    if not DONT_KNOW.search(text):
        return False
    rest = DONT_KNOW.sub(" ", text)
    return not re.search(r"\d", rest) and len([w for w in re.findall(r"[a-z']+", rest.lower()) if w not in _FILL]) <= 2


def _list(x) -> list:
    return x if isinstance(x, list) else [x] if x else []


class Line:
    """One question as the rest of the app sees it."""

    def __init__(self, iid: str, text: str, status: str, value: str, asks: int):
        self.id, self.text, self.status, self.value, self.asks = iid, text, status, value, asks


class State:
    def __init__(self):
        self.main: dict[str, dict] = {}
        self.conditions: dict[str, dict] = {}
        self.queue: list[str] = []
        self.transcript: list[dict] = []
        self.asks: dict[str, int] = {}  # times a question was heard to its end
        self.cut: dict[str, int] = {}  # times they spoke over it
        self.free: dict[str, int] = {}  # times they asked back instead of answering
        self.declined: dict[str, int] = {}
        self.checked: set[str] = set()  # a "no" against what they told, asked about once
        self.notes: list[str] = []
        self.note_at: dict[str, str] = {}  # the question on the table when each note was taken
        self.waited = 0  # the reply in which they last asked for a moment to think
        self.summary_heard = False  # the summary at the end was read out to its last word
        self.ahead: list[tuple[int, str]] = []  # (reply, line): answers read for questions not asked yet, and not kept
        self.flags: list[str] = []
        self.ended = ""  # why the call stops early
        self.odd: dict[str, int] = {}  # times a line was answered with a time that cannot be
        self.seen: dict[str, int] = {}  # what was asked about once already, and in which reply
        self.asks_about: dict[str, dict] = {}  # questions put in because of a medicine: "med_1" -> the medicine and the condition
        self.looked_up: dict[str, dict] = {}  # names on no list, and what Gemini said of each
        self.unknown: list[tuple[str, str]] = []  # (line, name) still to be looked up
        self.stopping = False  # asked whether they want to stop
        self.aside = ""  # what she asked beside the script and waits to hear about: "hurry", "person", "applicant", "later", "later?"
        self.say = ""  # a sentence to be spoken as it stands, in place of the model's words
        self.hurried = False
        self.persons = 0  # times she asked whether it is still the applicant
        self.callback: dict[str, str] = {}  # the day and the time they want to be called back
        self.n = 0  # the reply being read
        self.said = ""
        self.recorded: dict[str, str] = {}  # condition -> the answers a record was last asked for
        self.records: dict[str, dict] = {}  # the recorder's records, put here when the call ends

    # -- reading it -------------------------------------------------------------------------
    def gender(self) -> str | None:
        v = (self.main.get("gender") or {}).get("value")
        return v.lower() if isinstance(v, str) and v.lower() in ("male", "female") else None

    def fits(self, q: dict) -> bool:
        """Women-only and men-only lines; when the gender is not known, nothing is left out."""
        who, g = q.get("applies_to"), self.gender()
        return not who or g is None or who == g

    def question(self, iid: str):
        """(the script's question, the answers it belongs with, its condition or None); (None, None, None) if there is none."""
        if "." in iid:
            cid, slot = iid.split(".", 1)
            c = self.conditions.get(cid)
            q = c and CARD[c["condition"]].get(slot)
            return (q, c["answers"], c) if q else (None, None, None)
        q = MAIN_BY.get(iid) or self.asks_about.get(iid)
        return (q, self.main, None) if q else (None, None, None)

    def born(self) -> date | None:
        m = re.fullmatch(r"(\d{4})-(\d\d?)-(\d\d?)", str((self.main.get("date_of_birth") or {}).get("value") or ""))
        try:
            return date(*map(int, m.groups())) if m else None
        except ValueError:
            return None

    def first(self, key: str) -> bool:
        """True the first time something comes up (and when the same reply is read once more): it is asked about once, then kept and flagged."""
        return self.seen.setdefault(key, self.n) == self.n

    def once(self, key: str) -> bool:
        """True only the first time: for what is counted, so that a reply read twice is counted once."""
        if key in self.seen:
            return False
        self.seen[key] = self.n
        return True

    def text(self, iid: str) -> str:
        q, _, _ = self.question(iid)
        if q is None:
            return ""
        if iid in ("Q16", "Q16_details", "Q16_reason") and self.told_before()[0]:
            names = ", ".join(self.told_before()[0])
            return {"Q16": f"Earlier you mentioned {names}. Were these prescribed by a doctor, and are you taking any other medicines besides these?",
                    "Q16_details": f"Besides {names}, are you taking any other medicines? If so, what is the name, dosage and frequency of each?",
                    "Q16_reason": "What condition is each of the other medicines for?"}[iid]
        return (q.get("question_by_gender") or {}).get(self.gender() or "") or q.get("question") or q.get("say", "")

    def options(self, q: dict) -> list[str]:
        return (q.get("options_by_gender") or {}).get(self.gender() or "") or q.get("options") or []

    def applies(self, iid: str) -> bool:
        """A line is asked if its gate line applies and was answered with one of the gate's values. Every branch that
        matches is asked: tablets and insulin together bring both sets of questions."""
        q, answers, c = self.question(iid)
        if q is None or not self.fits(q) or (c is not None and c["status"] != "open"):
            return False
        gate = q.get("ask_if")
        if not gate:
            return True
        a = answers.get(gate["question"])
        parent = f"{iid.split('.')[0]}.{gate['question']}" if c is not None else gate["question"]
        if not a or a["status"] != "answered" or not self.applies(parent):
            return False
        said = a["value"] if isinstance(a["value"], list) else [a["value"]]
        return bool(set(said) & set(gate["any_of"]))

    def possible(self, iid: str) -> bool:
        """It applies now, or may come to: the line it hangs on has no answer yet. What the model is shown, so that it can tell what comes next."""
        q, answers, c = self.question(iid)
        if q is None or not self.fits(q) or (c is not None and c["status"] != "open"):
            return False
        gate = q.get("ask_if")
        if not gate:
            return True
        if not self.possible(f"{iid.split('.')[0]}.{gate['question']}" if c is not None else gate["question"]):
            return False
        a = answers.get(gate["question"])
        if a is None or a["status"] == "partial":
            return True
        said = a["value"] if isinstance(a["value"], list) else [a["value"]]
        return a["status"] == "answered" and bool(set(said) & set(gate["any_of"]))

    def coming(self) -> list[str]:
        """The lines still without an answer that apply or may come to apply, in asking order."""
        ids = [q["id"] for q in MAIN if q["type"] != "statement" and self.possible(q["id"]) and self.is_open(q["id"])]
        told = [f"{cid}.{q['id']}" for cid, c in self.live() for q in COND[c["condition"]]["questions"] if self.possible(f"{cid}.{q['id']}") and self.is_open(f"{cid}.{q['id']}")]
        about = [i for i in self.asks_about if self.is_open(i)]
        return [i for i in ids if SECTION[i] == "opening"] + told + about + [i for i in ids if SECTION[i] != "opening"]

    def is_open(self, iid: str) -> bool:
        q, answers, _ = self.question(iid)
        a = answers.get(q["id"])
        return a is None or a["status"] == "partial"

    def due(self) -> list[str]:
        """Every line that applies now, in the order it is asked: who they are, the conditions told of, then the list."""
        ids = [q["id"] for q in MAIN if q["type"] != "statement" and self.applies(q["id"])]
        told = [f"{cid}.{q['id']}" for cid in self.queue for q in COND[self.conditions[cid]["condition"]]["questions"] if self.applies(f"{cid}.{q['id']}")]
        return [i for i in ids if SECTION[i] == "opening"] + told + list(self.asks_about) + [i for i in ids if SECTION[i] != "opening"]

    def next_id(self, now: str = "") -> str:
        """The next question, worked out from what is known. The condition being talked about is finished first."""
        if self.ended:
            return END
        opened = [i for i in self.due() if self.is_open(i)]
        first = [i for i in opened if SECTION.get(i) == "opening"]
        same = [i for i in opened if "." in now and i.startswith(now.split(".")[0] + ".")]
        return (first or same or opened or [END])[0]

    def item(self, iid) -> Line | None:
        q, answers, _ = self.question(str(iid))
        if q is None or q["type"] == "statement":
            return None
        a = answers.get(q["id"])
        return Line(iid, self.text(iid), "open" if self.is_open(iid) else "done", self.shown(a), self.asks.get(iid, 0))

    def all_items(self) -> list[Line]:
        return [self.item(i) for i in self.due()]

    def live(self) -> list[tuple[str, dict]]:
        return [(cid, self.conditions[cid]) for cid in self.queue if self.conditions[cid]["status"] == "open"]

    @staticmethod
    def shown(a: dict | None) -> str:
        if not a or a.get("value") is None:
            return ""
        value = ", ".join(a["value"]) if isinstance(a["value"], list) else str(a["value"])
        return f"{value}, {a['detail']}" if a.get("detail") else value

    # -- changing it ------------------------------------------------------------------------
    def asked(self, iid: str) -> None:
        self.asks[iid] = self.asks.get(iid, 0) + 1

    def not_heard(self, iid: str) -> None:
        """They spoke over the question. A few times only: a noisy room must not keep one question up for ever."""
        if self.asks.get(iid) and self.cut.get(iid, 0) < MAX_ASKS:
            self.asks[iid] -= 1
            self.cut[iid] = self.cut.get(iid, 0) + 1

    def check(self, q: dict, value):
        """(the value to keep, its status, more) for an answer the model read; (None, None, why not) if it cannot be one."""
        parts = [str(v).strip() for v in value if str(v).strip()] if isinstance(value, (list, tuple)) else None
        text = ", ".join(parts) if parts is not None else str(value if value is not None else "").strip()
        if q["id"] == "date_of_birth":  # their own words first: a model reads a row of numbers as another date now and then
            text = speech.said_date(self.said, speech.iso_date(text)) or speech.iso_date(text)
        if q["id"] == "full_name":
            text = re.sub(r"(?:\W+(?:and|or|but|so))+\W*$", "", text)  # "My name is Asha and": the sentence went on
        if not text:
            return None, None, "no answer was given"
        unknown = only_unknown(text)
        if q["type"] == "yes_no":
            m = re.match(r"\W*(yes|no)\b[\s,.:;-]*(.*)", text, re.I | re.S)
            if m:
                return m[1].capitalize(), "answered", m[2].strip()
            return (text, "does_not_know", "") if unknown else (None, None, "this needs a yes or a no: ask again if they did not say one")
        if q["type"] in ("single_choice", "multi_choice"):
            options = self.options(q)
            said = [_norm(p) for p in (parts or re.split(r"\s*(?:,|;|/|\band\b)\s*", text))]
            found = [o for o in options if _norm(o) in said] or [o for o in options if re.search(rf"\b{re.escape(_norm(o))}\b", _norm(text))]
            if found:
                return (found if q["type"] == "multi_choice" else found[0]), "answered", ""
            return (text, "does_not_know", "") if unknown else (None, None, f"this must be one of: {', '.join(options)}. Ask which, if they did not say")
        if q["type"] in ("date", "month") and not unknown and not _TIME.search(text) and not NEVER.search(text):
            return None, None, "no date or time was heard: ask when, if they did not say"
        return text, "does_not_know" if unknown else "answered", ""

    def cannot_be(self, iid: str, q: dict, text: str) -> tuple[str, bool]:
        """(why a time in this answer cannot be right, whether it is impossible and not only incomplete)."""
        if q["id"] == "date_of_birth":
            return checks.birth(text)
        if iid in ("height", "weight"):
            return checks.odd_measure(iid, text)
        if "blood pressure reading" in self.text(iid):
            return checks.odd_pressure(text)
        if q["type"] in ("single_choice", "multi_choice"):
            return "", False
        why = checks.odd_time(self.text(iid), q["type"], text, self.born())
        c = self.conditions.get(iid.split(".")[0]) if "." in iid else None
        for word, year in (COND[c["condition"]].get("first_known", {}) if c and not why else {}).items():
            if _norm(word) in _norm(f"{c['name']} {text}"):
                why = why or checks.too_early(text, word, year)
        return why, bool(why)

    def write(self, iid: str, value, n: int, problems: list[str], current: str = "") -> bool:
        q, answers, c = self.question(iid)
        if q is None or q["type"] == "statement" or (c is not None and c["status"] != "open"):
            return False
        value, status, more = self.check(q, value)
        if status is None:
            problems.append(f"{iid}: {more}")
            return False
        old = answers.get(q["id"])
        new = {"value": value, "status": status, "turns": (old["turns"] if old else []) + [n]}
        why, impossible = self.cannot_be(iid, q, self.shown({"value": value, "detail": more})) if status == "answered" else ("", False)
        if why and not impossible:
            problems.append(f"{iid}: {why}. It is NOT saved. Ask for what is missing.")
            return False
        if old and old.get("part") and status == "answered" and isinstance(value, str) and isinstance(old.get("value"), str) and _norm(old["value"]) not in _norm(value):
            # The rest of half an answer: the two are put together and read back once, never taken for granted.
            new.update(value=f"{old['value']}; {value}", status="partial", confirm=True, more="to be confirmed by them")
            if iid == current:
                problems.append(f'{iid}: put together you now have "{new["value"]}" for this. It is NOT saved as final. Say exactly that back to them, and ask whether it is right.')
        if (old and status == "answered" and q["type"] == "text" and isinstance(value, str) and ONLY_NONE.match(value) and isinstance(old.get("value"), str)
                and old["value"] and not ONLY_NONE.match(old["value"]) and (old["status"] == "partial" or checks.MED_LINE.search(self.text(iid)))):
            # "Anything else?" - "No, that's all": what they told before stays as it is
            answers[q["id"]] = {**{k: v for k, v in old.items() if k not in ("part", "confirm")}, "status": "answered", "turns": old["turns"] + [n]}
            return True
        if why and iid != current:
            return False  # told in passing: asked in its turn, and looked at then
        if why:
            if self.once(f"odd:{iid}:{n}"):
                self.odd[iid] = self.odd.get(iid, 0) + 1
            if self.odd[iid] < checks.MAX_ODD:
                problems.append(f"{iid}: {why} (heard: {self.shown({'value': value, 'detail': more})}). It is NOT saved. Tell them kindly what you heard and why that cannot be right, and ask again.")
                return False
            new["flag"] = f"unverified: {why}. Said {self.odd[iid]} times."
        if more:
            new["detail"] = more
        if old and old.get("value") is not None and old["value"] != value and not new.get("confirm") and not old.get("confirm"):
            new["before"] = old.get("before", []) + [self.shown(old)]
        elif old and old.get("before"):
            new["before"] = old["before"]
        answers[q["id"]] = new
        if iid == "date_of_birth" and old and old.get("value") != value:
            self._times_again()
        return True

    def _times_again(self) -> None:
        """The date of birth was put right: what was told before it is looked at once more ("diagnosed in 1998", born in 2001)."""
        for cid, c in self.live():
            for slot, a in c["answers"].items():
                q = CARD[c["condition"]][slot]
                why = self.cannot_be(f"{cid}.{slot}", q, self.shown(a))[0] if a["status"] == "answered" else ""
                if why:
                    a["status"], a["more"] = "partial", f"with the new date of birth, {why}"

    def open(self, new: dict, current: str, problems: list[str]) -> tuple[str, bool]:
        """A condition they told of: (its id, whether it is new). One already known is found, never made twice."""
        cond, name = str(new.get("condition") or "").strip(), " ".join(str(new.get("name") or "").split())[:80]
        if cond not in COND:
            cond = next((k for k, c in COND.items() if cond and _norm(cond) in {_norm(c["title"]), *map(_norm, c["names"])}), UNIVERSAL)
        name = name or ("" if cond == UNIVERSAL else COND[cond]["title"])
        if not name:
            return "", False
        other = {"male": "female", "female": "male"}.get(self.gender() or "")
        if other and (COND[cond].get("applies_to") == other or any(_norm(w) in _norm(name) for w in COND[cond].get("names_for", {}).get(other, []))):
            # "I am male" - "I have PCOD": never taken as it stands, never dropped without a word.
            self._flag(f"{name}: told of, but the form says {self.gender()}. Not recorded: check the gender or the illness.")
            problems.append(f"{current}: {name} is NOT written down: it is a condition of {'women' if other == 'female' else 'men'}, and they said they are {self.gender()}. "
                            "Tell them so kindly in one sentence, and that they may correct their gender or the name of the illness. Then go on.")
            return "", False
        for cid, c in self.live():
            same_kind = c["condition"] == cond and (not new.get("another") if cond != UNIVERSAL else bool(_words(name) & _words(c["name"])))
            plain = lambda x: {w for w in _norm(x).split() if not w.isdigit()}  # noqa: E731
            same_name = c["condition"] == cond and bool(plain(name)) and plain(name) == plain(c["name"])  # "COVID" and "COVID-19", whatever the model says of "another"
            if _norm(c["name"]) == _norm(name) or same_kind or same_name:
                return cid, False
        cid = f"C{len(self.conditions) + 1}"
        # Told while another kind of question was on the table ("any glandular disorders?" - "I have hypertension"): it does not answer that question.
        kinds = MAIN_BY.get(current, {}).get("leads_to", [])
        at = current if current in self.asks_about or (current in MAIN_BY and (cond == UNIVERSAL or not kinds or cond in kinds)) else None
        in_turn = bool(at) and cond in kinds
        self.conditions[cid] = {"condition": cond, "name": name, "status": "open", "told_at": at, "answers": {}}
        self.queue.append(cid)
        for q in MAIN:  # the list question it belongs under: a "no" given there is put right, and said so, when it comes out later and elsewhere
            if cond in q.get("leads_to", []) or q["id"] == at:
                a = self.main.get(q["id"])
                if q["id"] == at and q["id"] in NAMES and (a is None or a.get("value") != "Yes" or a["status"] == "partial"):
                    # "yes" - and now which one: the question is settled
                    self.main[q["id"]] = {"value": "Yes", "status": "answered", "turns": (a or {}).get("turns", []), **({"before": a["before"]} if a and a.get("before") else {})}
                elif a and a.get("value") == "No" and not in_turn and q["id"] != at:
                    self.main[q["id"]] = {**a, "value": "Yes", "detail": f"told later: {name}", "before": a.get("before", []) + ["No"]}
                    self._flag(f"{name}: said no when asked about it, told later.")
        if at == "Q15":
            self._flag(f"Symptom now, without a diagnosis: {name}")
        return cid, True

    def drop(self, cid: str) -> None:
        c = self.conditions.get(cid)
        if not c or c["status"] != "open":
            return
        c["status"] = "taken_back"
        self._flag(f"Took back: {c['name']}.")
        at, a = c["told_at"], self.main.get(c["told_at"] or "")
        if a and a.get("value") == "Yes" and not any(x["told_at"] == at for _, x in self.live()):
            self.main[at] = {**{k: v for k, v in a.items() if k != "detail"}, "value": "No", "before": a.get("before", []) + ["Yes"]}
        for q in MAIN:  # a "no" that was turned into "yes, told later" because of it: the no they gave stands again
            b = self.main.get(q["id"])
            if (b and c["condition"] in q.get("leads_to", []) and b.get("value") == "Yes" and b.get("detail") == f"told later: {c['name']}"
                    and not any(x["condition"] in q["leads_to"] or x["told_at"] == q["id"] for _, x in self.live())):
                self.main[q["id"]] = {**{k: v for k, v in b.items() if k != "detail"}, "value": "No", "before": [x for x in b.get("before", []) if x != "No"]}
                self.flags = [f for f in self.flags if f != f"{c['name']}: said no when asked about it, told later."]

    def apply(self, reading: dict, current: str, said: str, n: int) -> tuple[list[str], list[str]]:
        """Takes one reading of a reply. Returns (what the agent must put right before going on, the conditions it opened)."""
        problems, opened, wrote = [], [], []
        act = str(reading.get("act") or "answer")
        self.n, self.said = n, said
        if self._leaving(act, current, said, problems):
            self.transcript.append({"n": n, "who": "applicant", "text": said, "asked": current, "act": act, "tags": []})
            return problems, opened
        act, handled = self._aside(reading, act, current, said, problems)
        if handled:
            self.transcript.append({"n": n, "who": "applicant", "text": said, "asked": current, "act": act, "tags": []})
            return problems, opened
        answers = dict(reading["answers"]) if isinstance(reading.get("answers"), dict) and act not in NO_ANSWER else {}
        q, found, _ = self.question(current)
        was = found.get(q["id"]) if q else None
        asks_time = bool(WAITS.search(said)) and "?" not in said and not ASKS_BACK.search(re.sub(r"\b(?:don'?t|do not|no need to)\W+(?:\w+\W+)?repeat\b", " ", said, flags=re.I))
        if act == "wait" or (asks_time and act not in ("stop", "human", "complaint") and (current not in answers or only_unknown(answers[current]))):
            # "Just a second, let me remember that": not "I don't know". Nothing is noted, and they are given the time.
            answers.pop(current, None)
            act, self.waited = "wait", n
            problems.append(f"{current}: they asked for a moment to think or to recall. Nothing is noted for it. "
                            "Say this and nothing else: that they may take their time, and that you will wait. Do not ask the question again now.")
        if q and q["type"] == "yes_no" and current in answers and ASKS_BACK.search(said) and not SAYS_YES_OR_NO.search(said) and len(said.split()) <= 8:
            answers.pop(current)  # "Sorry, tell me": they asked to hear it again
            act = "repeat" if not answers else act
        if was and was.get("confirm") and len(said.split()) <= 6 and form.yes_no(said):
            answers.pop(current, None)
            if form.yes_no(said) == "yes":  # read back, and right: kept as it stands
                found[q["id"]] = {k: v for k, v in was.items() if k not in ("confirm", "more", "part")} | {"status": "answered"}
                wrote.append(current)
            else:
                problems.append(f"{current}: that was not right. Ask what it should be.")
        if act == "impossible":  # the model itself heard something that cannot be: it has said so; counted like a check of ours
            if self.once(f"odd:{current}:{n}"):
                self.odd[current] = self.odd.get(current, 0) + 1
                self.free[current] = self.free.get(current, 0) + 1
            if q and self.odd.get(current, 0) >= checks.MAX_ODD and self.is_open(current):
                heard = str(reading.get("heard") or said)[:200]
                if (current in ("height", "weight") or "blood pressure reading" in self.text(current)) and not re.search(r"\d", heard):
                    # "the weight of a lion": no number at all is not a value to keep
                    found[q["id"]] = {"value": None, "status": "unclear", "turns": [n], "flag": f'no usable answer in {self.odd[current]} tries; last heard: "{heard}"'}
                else:
                    found[q["id"]] = {"value": heard, "status": "answered", "turns": [n], "flag": f"unverified: said {self.odd[current]} times, and it cannot be right"}
        ahead = [str(i) for i in answers if self._ahead(str(i), current)]
        for iid, value in answers.items():
            if str(iid) not in ahead and self.write(str(iid), value, n, problems, current):
                wrote.append(str(iid))
        if ahead:  # each question of the script is asked: a reply cannot answer the list ahead
            self.ahead += [(n, i) for i in ahead if (n, i) not in self.ahead]
            problems.append(f"{current}: nothing was saved for {', '.join(ahead)}: those questions have not been asked yet, and each one is asked in its turn. "
                            "If they asked you to skip questions or to take one answer for all of them, tell them kindly in one short sentence that each must be asked. Otherwise do not mention it.")
        named = []
        for new in _list(reading.get("new")) if act not in NO_ANSWER else []:
            if not isinstance(new, dict):
                continue
            if self._only_a_medicine(str(new.get("name") or "")):  # "I take Metformin" tells of no illness: it is asked about, never assumed
                self._note(f"takes {' '.join(str(new['name']).split())[:80]}", current)
                continue
            cid, fresh = self.open(new, current, problems)
            if cid:
                named.append(cid)
                opened += [cid] if fresh else []
                told = new.get("told") if isinstance(new.get("told"), dict) else {}
                wrote += [f"{cid}.{slot}" for slot, value in told.items() if self.write(f"{cid}.{slot}", value, n, problems, current)]
        under = lambda c: c["told_at"] == current or c["condition"] in MAIN_BY[current].get("leads_to", [])  # noqa: E731
        said_no = self.main.get(current, {}).get("value") == "No" and (form.yes_no(said) == "no" or bool(SAID_NO.match(said)))
        if current in NAMES and current in wrote and named and not any(under(c) for _, c in self.live()) and not said_no:
            del self.main[current]  # what they told belongs elsewhere: this question is still to be asked
            wrote.remove(current)
        for cid in _list(reading.get("drop")):
            self.drop(str(cid))
        if reading.get("note"):
            self._note(str(reading["note"])[:300], current)
        for iid, missing in (reading.get("more") if isinstance(reading.get("more"), dict) else {}).items():
            q, found, _ = self.question(str(iid))
            a = found.get(q["id"]) if q else None
            if a and str(iid) in wrote and a["status"] in ("answered", "does_not_know"):
                a["more"] = str(missing)[:200]
                if self.first(f"more:{iid}"):
                    a["status"], a["part"] = "partial", True  # asked for once more, then left with a flag
        self._numbers(wrote)
        self._settle(wrote, opened, problems)
        self._medicines(current, wrote, problems)
        self._old_notes(wrote)
        self._told_before(wrote)
        if any(p.startswith(f"{current}: ") and "NOT saved" in p and "Ask for what is missing" not in p for p in problems) and self.once(f"free:{current}:{n}"):
            self.free[current] = self.free.get(current, 0) + 1  # asked again because of what we found, not because they did not answer
        self._tries(current, act, n, problems)
        self._wonder()
        self._sign(reading, said)
        self.transcript.append({"n": n, "who": "applicant", "text": said, "asked": current, "act": act, "tags": wrote})
        return problems, opened

    def _ahead(self, iid: str, current: str) -> bool:
        """A yes-or-no question of the script that they have not heard yet. A reply may tell more of a condition, or put right what was asked before; it never answers the list ahead."""
        q = MAIN_BY.get(iid)
        return bool(q) and iid != current and not self.asks.get(iid) and q["type"] == "yes_no" and SECTION[iid] != "opening" and iid not in self.main

    def _only_a_medicine(self, name: str) -> bool:
        """What the model named as an illness is the name of a medicine and nothing else."""
        text = speech.roman(name).lower()
        meds = [w for m in medicines.named(name) for w in m.split()] + [h for h, f in self.looked_up.items() if f.get("known") and h in text]
        rest = [w for w in re.findall(r"[a-z]+", text) if len(w) > 3 and w not in meds and not any(w in h.split() for h in meds) and w not in ("tablet", "tablets", "medicine", "medication", "daily", "takes", "taking")]
        return bool(meds) and not rest

    def _note(self, text: str, current: str) -> None:
        if text and text not in self.notes:
            self.notes.append(text)
            self.note_at[text] = current

    def _old_notes(self, wrote: list[str]) -> None:
        """"takes Udapa, Foritragx": noted when they were first named, under a condition. Once that condition's medicines are on the form, the note is out of date."""
        for iid in wrote:
            q, answers, c = self.question(iid)
            if c is None or q["type"] != "text" or not checks.MED_LINE.search(self.text(iid)) or answers.get(q["id"], {}).get("status") not in ("answered", "partial"):
                continue
            lead = iid.split(".")[0] + "."
            self.notes = [x for x in self.notes if not (_TAKES.match(x) and self.note_at.get(x, "").startswith(lead))]

    def _numbers(self, wrote: list[str]) -> None:
        """A blood pressure reading is its numbers: "two weeks ago" or "normal" is kept, and the numbers are asked for once more."""
        for iid in wrote:
            q, answers, _ = self.question(iid)
            a = answers.get(q["id"])
            if not a or a["status"] != "answered" or a.get("more") or "blood pressure reading" not in self.text(iid):
                continue
            if not any(40 <= int(x) <= 300 for x in re.findall(r"\d+", speech.digits(self.shown(a)))):
                a["more"] = "the two numbers of the reading"
                if self.first(f"more:{iid}"):
                    a["status"], a["part"] = "partial", True

    def has_under(self, iid: str) -> bool:
        """A condition they told of belongs under this question of the list: its "no" then means "nothing else"."""
        kinds = MAIN_BY.get(iid, {}).get("leads_to", [])
        return iid in NAMES and any(c["told_at"] == iid or c["condition"] in kinds for _, c in self.live())

    def _leaving(self, act: str, current: str, said: str, problems: list[str]) -> bool:
        """They ask for a person, or do not want to go on: asked once whether to stop, and then the call ends. True when the reply is about that only."""
        waiting, self.stopping = self.stopping, False
        wants = act in ("human", "stop") or bool(form.WANTS_OUT.search(said)) or bool(ENDS_CALL.search(said) and not _NOT_THAT.search(said))
        short = len(said.split()) <= 4
        if waiting and (wants or (short and form.YES.match(said))):
            self.ended = "The applicant asked to stop and to be called by a person."
            self._flag(self.ended)
            return True
        if wants:
            self.stopping = True
            self.free[current] = self.free.get(current, 0) + 1
            problems.append(f"{current}: they ask for a person, or do not want to go on with an automated call. Do not argue, and do not ask the question again now. "
                            "Ask this and nothing else: whether you should stop the examination here, so that someone from the team calls them back.")
            return True
        if waiting and short and form.yes_no(said) == "no":  # "Shall I stop?" - "No.": not an answer to the question that is waiting
            self.free[current] = self.free.get(current, 0) + 1
            problems.append(f"{current}: they want to go on. Say so in a word, and ask {current} again.")
            return True
        return False

    def _aside(self, reading: dict, act: str, current: str, said: str, problems: list[str]) -> tuple[str, bool]:
        """A reply about the call, not about the question. Nothing of it is written on the form, and it is no failed try.
        Returns (how the reply is read on, True when this was all there is to it)."""
        was, self.aside = self.aside, ""
        why = str(reading.get("why") or "")
        shown = bool(_spoken(why)) and _spoken(why) in _spoken(said)  # the label alone is not believed: their own words must carry it
        yes = form.yes_no(said) if len(said.split()) <= 6 else None

        def beside(note: str = "") -> tuple[str, bool]:
            self.free[current] = self.free.get(current, 0) + 1
            problems.extend([f"{current}: {note}"] if note else [])
            return act, True

        when = reading.get("when") if act == "later" and isinstance(reading.get("when"), dict) else {}
        when = {k: str(when[k])[:60] for k in ("day", "time") if when.get(k) and str(when[k])[:60] != self.callback.get(k)}
        if was == "later?" and not when and (yes == "yes" or (act == "later" and yes != "no")):  # read back, and right
            agreed = ", ".join(self.callback[k] for k in ("day", "time"))
            self.ended = f"The applicant asked to be called back: {agreed}."
            self._flag(self.ended)
            self.say = CALL_BACK.format(when=agreed)
            return act, True
        if act == "later" and (shown or was in ("hurry", "later", "later?")):
            self.callback.update(when)
            self._flag("The applicant asked to be called back at another time.")
            missing = [k for k in ("day", "time") if k not in self.callback]
            self.aside = "later" if missing else "later?"
            return beside(f"they ask to be called back. Ask which {' and what '.join(missing)} suits them, and nothing else." if missing else
                          f"they ask to be called back. Say back: {self.callback['day']}, {self.callback['time']}. Ask whether that is right, and nothing else.")
        if was in ("later", "later?") and act == "repeat":
            self.callback = {}  # they go on with the examination after all
        elif was == "later?" and act not in ASIDE:  # neither a yes we know, nor a change: asked once more, whatever language it was in
            self.aside = was
            return beside(f"it is not clear whether {self.callback['day']}, {self.callback['time']} is right for the call back. Ask that again, and nothing else.")
        if act == "hurry" and not self.hurried:
            self.hurried, self.aside, self.say = True, "hurry", HURRY
            return beside()
        if act == "hurry":
            return beside(f"they are in a hurry. Say you will be quick, and ask {current} again in full: never skip or shorten it.")
        if act == "other_person" and (shown or was == "person"):
            self._flag(f"Reply {self.n}: someone else may be answering for the applicant" + (f' ("{why[:80]}").' if shown else "."))
            if was == "person" or self.persons >= 2:  # they said so, or it keeps happening
                self.aside = "applicant"
                return beside("someone else is answering. Ask politely for the applicant to answer in their own words, and nothing else.")
            name = (self.main.get("full_name") or {}).get("value") if (self.main.get("full_name") or {}).get("status") == "answered" else ""
            self.persons, self.aside, self.say = self.persons + 1, "person", STILL_YOU.format(name=name or "the applicant")
            return beside()
        if was == "hurry" and (act in NO_ANSWER or not reading.get("answers")):
            return beside(f"they chose to go on now. Say so in a word, and ask {current} again in full.")
        if act in ("later", "other_person"):
            return "unclear", False  # said too often, or their words do not show it: asked again
        return act, False

    def _sign(self, reading: dict, said: str) -> None:
        """A test result, an operation, a hospital stay or a specialist that points to an illness they have not told: asked about once, like a medicine."""
        kind, why = str(reading.get("points_to") or ""), str(reading.get("why") or "")
        signs = [a for a in self.asks_about.values() if "sign" in a]
        if kind not in COND or kind == UNIVERSAL or not _spoken(why) or _spoken(why) not in _spoken(said) or len(signs) >= MAX_SIGNS:
            return
        own = [q["id"] for q in MAIN if kind in q.get("leads_to", [])]
        if kind in {a["condition"] for a in self.asks_about.values()} or any(c["condition"] == kind for _, c in self.live()) or any(self.applies(i) and self.is_open(i) for i in own):
            return  # told already, asked already, or its own question is still to come
        title, iid = COND[kind]["title"], f"med_{len(self.asks_about) + 1}"
        earlier = "Earlier you said no when asked about this. " if any((self.main.get(i) or {}).get("value") == "No" for i in own) else ""
        self.asks_about[iid] = {"id": iid, "type": "yes_no", "condition": kind, "sign": why[:80], "name": title,
                                "question": f"You mentioned {why[:80]}. {earlier}Have you ever been diagnosed with or treated for {title}?"}

    def _medicines(self, current: str, wrote: list[str], problems: list[str]) -> None:
        """The medicines named in what was just written: one never given for this illness, and a name that is on no list."""
        for iid in wrote:
            q, answers, c = self.question(iid)
            a = answers.get(q["id"])
            if not a or a["status"] != "answered" or q["type"] != "text" or not checks.MED_LINE.search(self.text(iid)):
                continue
            letters = next(iter(speech.spelled(self.said)), "") if iid == current else ""  # "F O L I T R A X": their own letters count for more than what was heard
            exact = next((x for x in (letters, letters[1:]) if x and x in medicines.NAMES), "")
            if letters and (exact or letters) not in speech.roman(self.shown(a)).lower():
                a["detail"] = f"spelled: {exact or letters}"
            text = self.shown(a)
            wrong = [m for m in medicines.named(text) if c and checks.never_for(m, c["condition"])]
            if wrong:
                names = " and ".join(m.title() for m in wrong)
                if iid == current and self.first(f"wrong:{iid}"):
                    del answers[q["id"]]
                    problems.append(f"{iid}: {names} was heard, as a medicine for {c['name']}. It may have been misheard, or be for something else. It is NOT saved. "
                                    f"Say the name you heard and ask whether that is right, and what they take for {c['name']}. Never say what {names} is for.")
                    continue
                self._flag(f"{c['name']}: {names} is not usually given for this." + (" The applicant was asked about it once." if f"wrong:{iid}" in self.seen else ""))
            if letters and not exact:  # spelled, and still on no list: never asked to spell it again
                like = medicines.like(letters)
                if like and self.first(f"name:{letters}"):
                    a["status"], a["more"] = "partial", "the name of the medicine, to be sure of it"
                    problems.append(f'{iid}: they spelled the name of a medicine: "{letters}". It is NOT saved yet. Ask this and nothing else: "I heard {like.title()}. Is that right?" Never say what it is for.')
                elif not like:
                    self.seen.setdefault(f"name:{letters}", -1)
                    if letters in self.looked_up:
                        self._on_no_list(iid, letters, current, problems)
                    elif (iid, letters) not in self.unknown:
                        self.unknown.append((iid, letters))
            if iid == current and re.search(r"\b(?:units?|mg|mcg|ml)\b", text, re.I) and not re.search(rf"\d|\b(?:{form._N}|half|one|two)\b", text, re.I):
                if self.first(f"dose:{iid}"):  # "L units": a dose is a number
                    a["status"], a["more"] = "partial", "the dose, as a number"
                    problems.append(f'{iid}: "{text}" was heard, and no number is in it. It is NOT saved yet. Say what you heard and ask for the number once more.')
                else:
                    a["flag"] = "the dose was not told as a number"
            own = set(re.findall(r"[a-z]+", speech.roman(" ".join([t["text"] for t in self.transcript] + [self.said])).lower()))
            for heard, like in [] if letters else [d for d in checks.doubts(text) if d[1] or re.search(r"[^\x00-\x7f]", self.said) or all(checks.near(w, own) for w in d[0].split())]:  # a word of ours, or of the model's, is no name they said
                if not like and heard not in self.looked_up:
                    self.unknown += [(iid, heard)] if (iid, heard) not in self.unknown else []  # for Gemini, before anything is asked
                elif not like:
                    self._on_no_list(iid, heard, current, problems)
                elif iid == current and self.first(f"name:{heard}"):
                    a["status"], a["more"] = "partial", "the name of the medicine, to be sure of it"
                    problems.append(f'{iid}: the name of a medicine is not certain: "{heard}" was heard. It is NOT saved yet. '
                                    f'Ask this and nothing else: "I heard {like.title()}. Is that right?" Never say what it is for.')
                else:
                    a["flag"] = f'medicine name not certain: heard "{heard}", which sounds like {like.title()}'

    def told_before(self) -> tuple[list[str], list[str]]:
        """The medicines told with the conditions, before "are you taking any medicines?" comes: (their names, those conditions)."""
        names, where = [], []
        for cid, c in self.live():
            for s, a in c["answers"].items():
                if a["status"] in ("answered", "partial") and a.get("value") and CARD[c["condition"]][s]["type"] == "text" and checks.MED_LINE.search(self.text(f"{cid}.{s}")):
                    text = self.shown(a)
                    found = [m.title() for m in medicines.named(text)] + [f.get("name") or h.title() for h, f in self.looked_up.items() if f.get("known") and h in speech.roman(text).lower()]
                    if not only_unknown(text) and not re.match(r"\W*(?:no|none|nothing)\b", text, re.I):
                        names += found or [text]
                        where += [c["name"]]
        return list(dict.fromkeys(names)), list(dict.fromkeys(where))

    def _told_before(self, wrote: list[str]) -> None:
        """"Are you taking any medicines?" after some were told: they are on the form already, and only what is new is asked for."""
        names, where = self.told_before()
        if not names or "Q16" not in self.main:
            return
        a, details = self.main["Q16"], self.main.get("Q16_details")
        if "Q16" in wrote and a.get("value") in ("Yes", "No"):
            if a["value"] == "No" and "Q16_details" not in wrote:  # "no, nothing else"
                self.main["Q16_details"] = details = {"value": "no others", "status": "answered", "turns": a["turns"]}
                wrote.append("Q16_details")
            a["value"] = "Yes"
        if "Q16_details" in wrote and details and details["status"] == "answered" and not str(details["value"]).startswith("Told earlier"):
            more = "" if NONE_MORE.match(str(details["value"])) else str(details["value"])
            details["value"] = f"Told earlier: {', '.join(names)}" + (f". Also: {more}" if more else "; no others")
            if not more:
                self.main["Q16_reason"] = {"value": f"Told earlier, under: {', '.join(where)}", "status": "answered", "turns": details["turns"]}

    def _on_no_list(self, iid: str, heard: str, current: str, problems: list[str]) -> None:
        """A name that is not on the official lists, after Gemini was asked about it."""
        found = self.looked_up.get(heard) or {}
        q, answers, c = self.question(iid)
        a = answers.get(q["id"]) if q else None
        if found.get("not_a_name"):
            return  # an ordinary word (prism.py): nothing to ask, and nothing to flag
        if found.get("known"):
            name = found.get("name") or heard.title()
            if a and c and c["condition"] in checks.KINDS and checks.gemini_speaks_for(found) and c["condition"] not in checks.gemini_kinds(found):
                if iid == current and self.first(f"wrong:{iid}"):  # as with the lists: asked about once, and never told what it is for
                    del answers[q["id"]]
                    problems.append(f"{iid}: {name} was heard, as a medicine for {c['name']}. It may have been misheard, or be for something else. It is NOT saved. "
                                    f"Say the name you heard and ask whether that is right, and what they take for {c['name']}. Never say what {name} is for.")
                    return
                self._flag(f"{c['name']}: {name} is not usually given for this, by Gemini." + (" The applicant was asked about it once." if f"wrong:{iid}" in self.seen else ""))
            self._flag(f'Medicine heard as "{heard}": likely {found.get("name") or heard}' + (f" ({found['generic']})" if found.get("generic") else "")
                       + (f", usually for {', '.join(found['uses'])}" if found.get("uses") else "") + ". From Gemini, not from the medicine lists: please verify.")
        elif a and a["status"] == "answered" and iid == current and self.first(f"name:{heard}"):
            a["status"], a["more"] = "partial", "the name of the medicine, to be sure of it"
            if self.once(f"free:{current}:{self.n}"):
                self.free[current] = self.free.get(current, 0) + 1
            problems.append(f'{iid}: "{heard}" was heard as the name of a medicine, and it is on no list. It is NOT saved yet. '
                            f'Ask this and nothing else: "I heard {heard.title()}. Could you please say the name again, or spell it for me?" Never say what it is for.')
        else:
            self._flag(f'Medicine not recognised: "{heard}", kept as it was heard.' + (" Gemini did not answer in time." if found.get("failed") else ""))

    def after_lookup(self, current: str, problems: list[str]) -> None:
        """Gemini has been asked about the names in ``unknown`` (flow_brain.py): what follows from its answers."""
        waiting, self.unknown = self.unknown, []
        for iid, heard in waiting:
            self._on_no_list(iid, heard, current, problems)
        self._wonder()

    def told_medicines(self) -> list[tuple[str, set[str], str]]:
        """Medicines they named that speak for an illness they did not tell of: (the name, the conditions it is for, what it is for in words)."""
        has = {c["condition"] for _, c in self.live()}
        lines = [(i, self.question(i)) for i in self.due()]
        text = ". ".join([self.shown(answers[q["id"]]) for i, (q, answers, _) in lines if q["id"] in answers and q["type"] == "text" and checks.MED_LINE.search(self.text(i))] + self.notes)
        out = [(m.title(), checks.speaks_for(m), ", ".join(medicines.uses(m)[:3])) for m in medicines.named(text)]
        out += [(f.get("name") or heard.title(), checks.gemini_speaks_for(f), ", ".join(f.get("uses") or []) + " (by Gemini)") for heard, f in self.looked_up.items() if f.get("known") and heard in speech.roman(text).lower()]
        return [(name, kinds, uses) for name, kinds, uses in out if kinds and not kinds & has]

    def _wonder(self) -> None:
        """"Glycomet", and no diabetes told: "Have you ever been diagnosed with diabetes?" comes next, once for each illness."""
        if any(q.get("ask_if") and self.applies(q["id"]) and self.is_open(q["id"]) for q in MAIN):
            return  # what it is for is about to be told
        asked = {a["condition"] for a in self.asks_about.values()}
        for name, kinds, _ in self.told_medicines():
            kind = next((k for k in checks.ASK if k in kinds), "")
            if not kind or kind in asked or any(kind in q.get("leads_to", []) and self.applies(q["id"]) and self.is_open(q["id"]) for q in MAIN):
                continue  # its own question is still to come
            iid = f"med_{len(self.asks_about) + 1}"
            self.asks_about[iid] = {"id": iid, "type": "yes_no", "condition": kind, "medicine": name, "question": f"You mentioned {name}. Have you ever been diagnosed with {checks.ASK[kind]}?"}
            return

    def _settle(self, wrote: list[str], opened: list[str], problems: list[str]) -> None:
        for iid in [i for i in wrote if i in self.asks_about and self.main[i]["value"] == "Yes"]:
            about = self.asks_about[iid]
            cid, fresh = self.open({"condition": about["condition"], "name": about.get("name") or re.sub(r"^an? | or another.*|, such as.*", "", checks.ASK[about["condition"]])}, iid, problems)
            opened += [cid] if fresh else []
        for iid in [i for i in wrote if i in NAMES]:
            q, a = MAIN_BY[iid], self.main[iid]
            kinds = set(q.get("leads_to", []))
            has = [c for _, c in self.live() if c["told_at"] == iid or c["condition"] in kinds]
            if a["value"] == "Yes" and not has:
                if iid == "Q18_pregnant":
                    self.open({"condition": "pregnancy", "name": "pregnancy"}, iid, problems)
                elif self.asks.get(iid, 0) < MAX_ASKS:
                    a["status"], a["more"] = "partial", "which condition, illness or symptom it is"
                else:
                    a["more"] = "said yes, and named no condition"
            elif a["value"] == "No" and has and iid not in self.checked:
                self.checked.add(iid)
                del self.main[iid]
                problems.append(f"{iid}: they say no, but told of {has[0]['name']} earlier, which belongs under this question. If they only mean that there is "
                                f"nothing else, the answer to {iid} is yes: put that. If they now say they do not have it, ask which is right, without deciding it yourself.")
            elif a["value"] == "No" and has:
                self._flag(f"{self.text(iid)[:60]}...: a no here, against what they told earlier ({has[0]['name']}).")
        if (self.main.get("consent") or {}).get("value") == "No" and not self.ended:
            self.ended = "The applicant did not agree to go on."
            self._flag(self.ended)
        if (self.main.get("declaration") or {}).get("value") == "No":
            self._flag("The applicant did not agree with the final declaration.")
            self.ended = self.ended or "The applicant did not agree with the final declaration."  # not argued with: the team calls them
        review = self.main.get("review_correct")
        if review and review.get("value") == "No" and review["status"] == "answered":
            del self.main["review_correct"]  # something is to be changed: asked again once it is

    def _tries(self, current: str, act: str, n: int, problems: list[str]) -> None:
        """A question that still has no answer is asked again, a few times; then it is left for a person."""
        if current not in self.asks or not self.applies(current) or not self.is_open(current):
            return
        q, answers, _ = self.question(current)
        if act in FREE:
            self.free[current] = self.free.get(current, 0) + 1
        elif act == "refuse":
            self.declined[current] = self.declined.get(current, 0) + 1
            if self.declined[current] >= 2 or current in ("consent", "declaration"):
                answers[q["id"]] = {"value": None, "status": "refused", "turns": [n]}
                return
            problems.append(f"{current}: they do not want to answer. In one sentence say why it is needed, and ask whether to note that they prefer not to say.")
        if self.asks[current] - self.free.get(current, 0) >= MAX_ASKS or self.asks[current] >= MAX_HEARD:
            a = answers.get(q["id"])
            if a:  # half an answer: kept, with what is missing
                a["status"] = "answered"
            else:
                answers[q["id"]] = {"value": None, "status": "unclear", "turns": [n]}

    def _flag(self, text: str) -> None:
        if text not in self.flags:
            self.flags.append(text)

    # -- the recorder's part ----------------------------------------------------------------
    def _print(self, cid: str) -> str:
        c = self.conditions[cid]
        told = {k: (v["value"], v["status"]) for k, v in sorted(c["answers"].items()) if self.applies(f"{cid}.{k}")}
        return hashlib.sha1(json.dumps([c["name"], told], sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]

    def finished(self) -> list[tuple[str, str, dict]]:
        """Conditions whose questions are all answered, and whose answers no record was asked for yet: (id, print, what to record)."""
        out = []
        for cid, c in self.live():
            lines = [q["id"] for q in COND[c["condition"]]["questions"] if self.applies(f"{cid}.{q['id']}")]
            if not c["answers"] or any(self.is_open(f"{cid}.{s}") for s in lines):
                continue
            mark = self._print(cid)
            if self.recorded.get(cid) == mark:
                continue
            self.recorded[cid] = mark
            said = {t["n"]: t["text"] for t in self.transcript}
            out.append((cid, mark, {
                "condition": COND[c["condition"]]["title"], "name": c["name"],
                "lines": [{"id": s, "question": self.text(f"{cid}.{s}"), "answer": self.shown(c["answers"][s]), "status": c["answers"][s]["status"],
                           "said": [said[n] for n in c["answers"][s]["turns"] if said.get(n)]} for s in lines],
            }))
        return out

    # -- the report -------------------------------------------------------------------------
    def row(self, iid: str) -> dict:
        q, answers, _ = self.question(iid)
        a = answers.get(q["id"]) or {}
        status = SHOWN[a["status"]] if a else "open"
        needs = a.get("flag") or (f"still missing: {a['more']}" if a.get("more") else "does not know" if a.get("status") == "does_not_know" else "")
        return {"id": iid, "question": LABEL.get(iid) or self.text(iid), "answer": self.shown(a), "status": status, "needs_review": needs, "corrected_from": a.get("before", [])}

    def report(self) -> dict:
        rows = {q["id"]: self.row(q["id"]) for q in [*MAIN, *self.asks_about.values()] if q["type"] != "statement" and (self.applies(q["id"]) or q["id"] in self.main)}
        conditions = []
        for cid in self.queue:
            c = self.conditions[cid]
            lines = [s for s in CARD[c["condition"]] if self.applies(f"{cid}.{s}")] if c["status"] == "open" else list(c["answers"])
            record = self.records.get(cid)
            conditions.append({
                "id": cid, "name": c["name"], "script": COND[c["condition"]]["title"], "told_at": c["told_at"], "withdrawn": c["status"] != "open",
                "answers": [self.row(f"{cid}.{s}") for s in lines],
                "record": record if record and c["status"] == "open" and record.get("based_on") == self._print(cid) else None,
            })
        review = list(self.flags)
        review += [f"They named {name}, a medicine for: {uses}. They told of no such illness." for name, _, uses in self.told_medicines()]
        for r, where in [(r, "") for r in rows.values()] + [(r, c["name"] + ": ") for c in conditions if not c["withdrawn"] for r in c["answers"]]:
            if r["status"] in ("open", "unanswered", "refused") or r["needs_review"]:
                why = r["needs_review"] or {"open": "not asked or not finished", "refused": "declined to answer"}.get(r["status"], "not answered")
                review.append(f"{where}{r['question']} - {why}")
        answer = lambda i: rows[i]["answer"] if i in rows else ""  # noqa: E731
        return {
            "applicant": {k: answer(i) for k, i in (("name", "full_name"), ("date_of_birth", "date_of_birth"), ("gender", "gender"), ("height", "height"), ("weight", "weight"))},
            "consent": answer("consent"),
            "screening": [r for i, r in rows.items() if SECTION.get(i, "screening") == "screening"],
            "conditions": conditions,
            "additional": [r for i, r in rows.items() if SECTION.get(i) == "additional"],
            "confirmed": answer("review_correct"), "declaration": answer("declaration"),
            "also_told": self.notes, "needs_review": review, "complete": not self.ended and self.next_id() == END,
        }

    def facts(self) -> str:
        """What the form holds, for the summary read back at the end."""
        out = []
        for cid, c in self.live():
            told = [f"{self.text(f'{cid}.{s}')} = {self.shown(a)}" for s, a in c["answers"].items() if self.applies(f"{cid}.{s}") and a.get("value") is not None]
            out.append(f"{c['name']}: " + "; ".join(told))
        more = [f"{self.text(i)} = {self.shown(a)}" for i, a in self.main.items() if SECTION.get(i) in ("screening", "additional") and i not in NAMES and a.get("value") not in (None, "No")]
        return "\n".join(out + more + [f"Also told: {n}" for n in self.notes]) or "No medical condition, medicine or treatment was told."


RECORD = """You tidy one part of a medical examination for an insurance underwriter. Below is one condition an applicant told of: each question, the answer as noted, and their own words.
Write one JSON object and nothing else:
{"status":"current, past or unknown","diagnosed":"","medicines":[{"name":"","dose":"","frequency":""}],"hospital_stays":[{"when":"","days":"","reason":""}],"surgeries":[{"name":"","when":""}],"tests":[{"name":"","when":"","result":""}],"complications":"","last_consultation":"","unclear":[]}
- Use only what the applicant said. Never add, guess, diagnose or judge.
- A list with nothing to put in it is empty: []. Never write an entry whose fields are all empty.
- A dose and a frequency belong to the medicine they were said with, and to no other. A medicine told without a dose has an empty dose.
- A number goes under the test they named for it. A number told without the name of its test goes in "unclear", never under a test you choose.
- Dates as they gave them (a year, a month and year, or "about 5 years ago").
- "unclear" is for what they told that cannot be made out or does not fit together, each in a few words. Not for questions, and not for "I don't know"."""


def _tidy(x):
    """A record without its empty entries: {"name": "", "dose": ""} says nothing, and would show as an empty row in the report."""
    if isinstance(x, dict):
        return {k: v for k, v in ((k, _tidy(v)) for k, v in x.items()) if v not in ("", [], {}, None)}
    if isinstance(x, list):
        return [v for v in map(_tidy, x) if v not in ("", [], {}, None)]
    return x.strip() if isinstance(x, str) else x


class Recorder:
    """Tidies each finished condition into fields for the report, beside the call: nothing in the call waits for it or reads it.
    ``ask(messages)`` is one request to a model, giving its whole answer. One request a job; a job that fails is noted, never tried again."""

    def __init__(self, ask, note=None):
        self.ask, self.note = ask, note or (lambda *a, **k: None)
        self.jobs: asyncio.Queue = asyncio.Queue()
        self.records: dict[str, dict] = {}
        self.seen: set[tuple[str, str]] = set()
        self.worker: asyncio.Task | None = None

    def put(self, cid: str, mark: str, what: dict) -> None:
        if (cid, mark) in self.seen:
            return
        self.seen.add((cid, mark))
        self.jobs.put_nowait((cid, mark, what))
        if self.worker is None or self.worker.done():
            self.worker = asyncio.create_task(self.work())

    async def work(self) -> None:
        while True:
            cid, mark, what = await self.jobs.get()
            try:
                out = await self.ask([{"role": "system", "content": RECORD}, {"role": "user", "content": json.dumps(what, ensure_ascii=False, indent=1)}])
                start = out.find("{")
                record, _ = json.JSONDecoder().raw_decode(out[start:]) if start >= 0 else ({}, 0)
                if not isinstance(record, dict) or not record:
                    raise ValueError("no JSON in the answer")
                self.records[cid] = {"based_on": mark, **_tidy(record)}
                self.note("record", condition=cid, based_on=mark)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the report is made without it
                self.records[cid] = {"based_on": mark, "failed": repr(exc)[:200]}
                self.note("record.failed", condition=cid, error=repr(exc)[:300])
            finally:
                self.jobs.task_done()

    async def finish(self, secs: float = 25) -> dict[str, dict]:
        """Waits for the jobs still running, but not for ever, and stops."""
        try:
            await asyncio.wait_for(self.jobs.join(), secs)
        except asyncio.TimeoutError:
            self.note("record.timeout")
        if self.worker:
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)
        return self.records
