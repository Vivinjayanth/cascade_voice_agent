"""The examiner's mind: languages, the next question, and the words for it. The rules themselves are in form.py.

server.py (our own wiring) and agent.py (Pipecat) both run a call with it.
"""
import copy
import json
import os
import re

import form
import medicines
from call_log import HERE, Log
from prompts import SPEAK, SYSTEM, user_message

API = os.getenv("SARVAM_URL", "https://api.sarvam.ai")  # another address only in test_app.py
#: Made for live talk, and never "thinks" first: on /v2, sarvam-105b spent all its tokens thinking and said nothing.
LLM_MODEL = "sarvam-105b-conversations"
#: v4 Flash has no Malayalam or Odia voices; v3 has.
V4, V3 = ("bulbul:v4-flash", "simran_en_customer"), ("bulbul:v3", "ishita")
LANGS = {
    "en-IN": ("English", V4), "hi-IN": ("Hindi", V4), "kn-IN": ("Kannada", V4), "ta-IN": ("Tamil", V4),
    "te-IN": ("Telugu", V4), "ml-IN": ("Malayalam", V3), "mr-IN": ("Marathi", V4), "bn-IN": ("Bengali", V4),
    "gu-IN": ("Gujarati", V4), "pa-IN": ("Punjabi", V4), "od-IN": ("Odia", V3),
}
SCRIPTS = [
    ("hi-IN", 0x0900, 0x097F), ("bn-IN", 0x0980, 0x09FF), ("pa-IN", 0x0A00, 0x0A7F), ("gu-IN", 0x0A80, 0x0AFF),
    ("od-IN", 0x0B00, 0x0B7F), ("ta-IN", 0x0B80, 0x0BFF), ("te-IN", 0x0C00, 0x0C7F), ("kn-IN", 0x0C80, 0x0CFF),
    ("ml-IN", 0x0D00, 0x0D7F),
]
#: Sarvam hands over what was said after a pause of this long. Then she waits on (seconds), in case more comes: everywhere, where people stop to think or
#: read from a strip of tablets, and after a sentence that is not finished ("Metformin for my"). Only a plain "no" is answered at once.
PAUSE_MS, WAIT, LONG_WAIT, MORE_SECS = 600, 0.6, 1.2, 2.0
LONG_ANSWER = re.compile(r"medic|dosage|name|date of birth|reading|describe|cause and nature", re.I)
FILLER = re.compile(r"^(?:h+m+|m+h*m*|uh+|um+|ah+|ok(?:ay)?|हम्म|हूँ|हूं|ಹೂಂ|ಹ್ಞೂ|ಹ್ಞೂಂ|ಹ್ಮ್|ம்ம்)[\s.,!।]*$", re.I)
SILENT_SECS = 12
ABOUT = "Now, about your {name}."
#: The document's questions in the other languages, made once by translate.py.
TRANSLATED = {f.stem: json.loads(f.read_text(encoding="utf-8")) for f in (HERE / "languages").glob("*.json")}
#: How sure Sarvam must be that a sound is speech (its default is 0.3).
VOICE_AT = 0.5
#: A reply is held back for more words this often, then given: people talking nearby must not keep her silent.
MAX_HOLDS = 2
#: The same in every language: "No, nothing." does not show that they now want English.
ANY_LANGUAGE = set("yes yeah yep no nope ok okay nothing sir madam thank thanks you sorry hello hi please right".split())


def language_of(text: str, spoken: str) -> str:
    """The voice's language: from the script of what is about to be said."""
    for ch in text:
        for lang, low, high in SCRIPTS:
            if low <= ord(ch) <= high:
                return "mr-IN" if lang == "hi-IN" and spoken == "mr-IN" else lang
    return spoken


class Brain:
    """What is known, what is asked next and in which words. It hears text and gives text: how the sound travels is not its business.
    Whoever runs the call adds ``model(said, notes, speak_only, turn)``, one request to the language model, as text that comes bit by bit."""

    def __init__(self, language: str, log: Log):
        self.fixed = language in LANGS
        self.lang = language if self.fixed else "en-IN"
        self.languages = [self.lang]
        self.pinned = False  # they asked for this language: kept, whatever they speak themselves
        self.log, self.state = log, form.State()
        self.history: list[tuple[str, str]] = []
        self.current = "A2"
        self.last = ""  # the line asked before this one: what a "that is wrong" is mostly about

    def may_switch(self, lang: str, text: str) -> bool:
        """One word never changes the language: it is often read in the wrong one. Two do; three where a name is told, which has no language."""
        words = [w for w in text.split() if re.search(r"\w", w)]
        item = self.state.item(self.current)
        if len(words) < (3 if self.current == "A3" or (item and form.MEDICINE_NAME.search(item.text)) else 2):
            return False
        if lang != "en-IN":
            return True
        # Sarvam calls Hindi written in English letters English ("Aapko Hindi nahi aata kya?"): only real English counts.
        words = re.findall(r"[a-z']+", text.lower())
        return sum(w not in ANY_LANGUAGE for w in words) >= 2 and sum(w in form.ENGLISH for w in words) >= len(words) / 2

    def follow_language(self, lang, text: str) -> None:
        lang = str(lang or "").replace("or-IN", "od-IN")
        if not self.fixed and not self.pinned and lang in LANGS and lang != self.lang and self.may_switch(lang, text):
            self.set_language(lang)

    def tongue(self) -> str:
        name = LANGS[self.lang][0]
        return name if self.lang == "en-IN" else f"{name}, written in {name} letters and never in English letters"

    def set_language(self, lang: str) -> None:
        self.log.add("language", was=self.lang, now=lang)
        self.lang = lang
        if lang not in self.languages:
            self.languages.append(lang)

    async def plan(self, said: str, turn: dict, silent: bool = False, lost: bool = False):
        """The next question, settled, and its words as they come."""
        if silent:
            return self.current, self.model("(silence)", [
                "They spoke, but the line was not clear and no words came through. Say so in a few words, and ask again." if lost
                else "The applicant has said nothing for a while. Gently check they are there and ask again."], self.current, turn)
        nxt, stream = await self.decide(said, turn)
        explained = nxt == self.current == "D1" and turn.get("act") in ("question", "repeat")
        if stream is not None and (explained or nxt == "D1"):
            await stream.aclose()
        if explained:
            stream = self.model(said, [
                f"They have heard the declaration and want it explained. In two short, simple sentences: they are saying that they understood the questions, and that what they told is complete and true as far as they know. "
                f"Change nothing in that meaning, then ask whether they agree. Its text: {form.TEXTS['D1']}"], "D1", turn)
        elif nxt == "D1":  # read out word for word, never the model's version of it
            stream = self.fixed_words("D1", said, turn)
        elif nxt == "END":
            stream = self.fixed_words("STOP" if self.state.ended else "END", said, turn)
        self.history.append(("Applicant", said))
        return nxt, stream

    def opening_words(self):
        ready = self.words(form.TEXTS["A2"])
        return _once(ready) if ready else self.model(
            "", [f"The call begins. Say this in {LANGS[self.lang][0]}, all of it and nothing else: {form.TEXTS['A2']}"], "A2", {})

    def messages(self, said: str, notes: list[str], speak_only: str) -> list[dict]:
        return [
            {"role": "system", "content": SPEAK if speak_only else SYSTEM},
            {"role": "user", "content": user_message(self.state, self.current, self.history, said, self.tongue(), notes, speak_only)},
        ]

    def heard_out(self, asks: str) -> None:
        """``asks`` is being said aloud: from now on, what they say answers that."""
        self.last = self.current if asks != self.current else self.last
        self.current = asks
        self.state.asked(asks)

    def heard_whole(self) -> None:
        """What was just spoken was played to its end, with nobody talking over it."""

    def spoken_over(self) -> None:
        self.state.not_heard(self.current)
        if self.history and self.history[-1][0] == "Agent":
            self.history[-1] = ("Agent", self.history[-1][1] + " - (the applicant spoke over this)")

    def wait_after(self, said: str) -> float:
        """How long she waits on after ``said`` (seconds, on top of PAUSE_MS), in case there is more to come."""
        if form.unfinished(said):
            self.log.add("waiting_for_the_rest", said=said)
            return MORE_SECS
        item, answer = self.state.item(self.current), form.yes_no(said)
        if answer == "no" and len(said.split()) <= 3:
            return 0
        which = self.current in form.NAMES_CONDITION and answer == "yes" and len(said.split()) <= 2  # "Yes," - and which one?
        return LONG_WAIT if which or (item and self.current[0] != "Q" and self.current != "A2" and LONG_ANSWER.search(item.text)) else WAIT

    def listen_for(self) -> list[str] | None:
        """Names of medicines, for speech to text, only where one may come: with the list always on, a short "Male" was heard as "Vildagliptin"."""
        item = self.state.item(self.current)
        return medicines.common() if item and form.MEDICINE.search(item.text) else None

    def words(self, text: str) -> str:
        """The document's words in the language of the call; "" where translate.py has not made them."""
        ready = TRANSLATED.get(self.lang, {}).get(text, "")
        return ready or (text if self.lang == "en-IN" and (form.is_question(text) or text in form.TEXTS.values() or text == ABOUT) else "")

    async def ask(self, lead, name: str, text: str):
        """The model's short reaction, if it is only that, then the document's own question."""
        said = ""
        if lead is not None:
            try:
                async for delta in lead:
                    said += delta
                    if re.search(r"[.!?।](?:\s|$)", said) or len(said) > 100:
                        break
            finally:
                await lead.aclose()
            m = re.match(r"\s*([^?]{2,90}?[.!।])(?:\s|$)", said)
            said = _clean(m[1], True) if m else ""
        about = self.words(ABOUT).replace("{name}", name) if name and not said else ""
        yield " ".join(x for x in (said, about, text) if x)

    def fixed_words(self, key: str, said: str, turn: dict):
        text = form.TEXTS[key]
        ready = self.words(text)
        return _once(ready) if ready else self.model(said, [f"Say this, in {LANGS[self.lang][0]}, all of it and nothing else: {text}"], key, turn)

    async def decide(self, said: str, turn: dict):
        """Reads the reply and settles the next question. Returns it, with the words to be spoken as they come."""
        notes: list[str] = []
        last = self.state.item(self.last)
        if form.CORRECTS.search(said) and last and last.value and self.current != "R1":
            notes = [f'They may be saying that something was written down wrong. The last thing put down was {last.id} {last.text} = {last.value}. If they correct that, or another line of the form, '
                     f'act is "correct": put what is right under THAT line, in English, leave {self.current} out unless they answered it too, add no new condition for it, and ask {self.current} again.']
        for attempt in range(2):
            stream = self.model(said, notes, "", turn)
            head, rest = await _split(stream)
            if head is None:
                self.log.add("reading.unreadable", text=rest[:300])
                await stream.aclose()
                self.log.n["llm_repeats"] += 1
                continue
            lang, switched = str(head.get("lang") or ""), False
            speak = form.asked_language(said) or str(head.get("speak") or "")
            if speak in LANGS and form.LANGUAGE.search(said) and not self.fixed:
                self.pinned = True
                if speak != self.lang:
                    self.set_language(speak)
                    switched = True
            elif lang in LANGS and lang != self.lang and not self.fixed and not self.pinned and (
                self.may_switch(lang, said) or LANGS[lang][0].lower() in said.lower()
            ):
                self.set_language(lang)
                switched = True
            before = len(self.state.conditions)
            untouched = copy.deepcopy(self.state)
            turn["act"] = head.get("act")
            problems = self.state.apply(head, self.current, said)
            if self.state.unplaced and attempt == 0:
                # Said, and about to be lost: the reply is read once more, for that only.
                await stream.aclose()
                self.log.add("reading", attempt=attempt, reading=head, unplaced=self.state.unplaced)
                self.log.n["llm_repeats"] += 1
                turn["repeated"] = "an illness was named and not put down"
                notes += [f'They named "{self.state.unplaced}", and it is not under Conditions. If THEY have it, put it in "new" with a short English name and what they told of it. If it is someone else\'s, or is there already under another name, leave "new" out. Never make an illness out of words that correct something told before.']
                self.state = untouched  # read afresh, not on top of the first reading
                continue
            self.state.place(self.current)
            nxt = self.state.next_id()
            self.log.add("reading", attempt=attempt, reading=head, code_next=nxt, problems=problems)
            if nxt == "END":
                await stream.aclose()
                return nxt, None
            agrees = form.line_id(head.get("next")) == nxt and not problems and not switched
            text = "" if problems or nxt == "R1" else self.words(self.state.script(nxt))
            was = self.state.item(self.current)
            if text and self.current[0] in "QM" and was and re.match(r"no\b", was.value, re.I):
                agrees = False  # after a plain "no" the next question comes at once: no "Noted." twenty times
            elif nxt == "R1" or self.state.item(nxt).ask_as:
                agrees = False  # the summary is asked for on its own: the model tends to leave it out otherwise
            if text and (agrees or len(self.state.conditions) == before or attempt):
                if not agrees:
                    await stream.aclose()
                return nxt, self.ask(_chain(rest, stream) if agrees else None, self.state.opens(nxt), text)
            if agrees:
                return nxt, _chain(rest, stream)
            # The model would have asked something else: nobody hears it.
            await stream.aclose()
            self.log.n["llm_repeats"] += 1
            turn["repeated"] = f"language now {self.lang}" if switched else f"model wanted {head.get('next')}, form says {nxt}"
            if len(self.state.conditions) > before and not problems and attempt == 0:
                notes = [
                    f"The new condition is on the form now; do not add it again. Its next line is {nxt} {self.state.item(nxt).text} "
                    f"If the reply already tells that, put it in \"a\" and go to the line after."
                ]
                continue
            if nxt == self.current == "R1" and head.get("act") != "repeat":
                problems = [p + " Do not read the summary again, and nothing else." for p in problems if p.startswith("R1:")] or problems + ["They have heard the summary: do NOT read it again. Say only what was changed or is unclear, in one short sentence, then ask whether everything else is correct, and nothing else."]
            return nxt, self.model(said, problems, nxt, turn)
        nxt = self.state.next_id()
        return nxt, None if nxt == "END" else self.model(said, notes, nxt, turn)


async def _once(text: str):
    yield text


async def _chain(first: str, stream):
    try:
        if first:
            yield first
        async for x in stream:
            yield x
    finally:
        await stream.aclose()


async def _no_json(stream):
    """Whatever JSON the words start with is left out: it must never be read aloud."""
    head = ""
    try:
        async for delta in stream:
            if head is None:
                yield delta
                continue
            head += delta
            text = head.lstrip("` \n").removeprefix("json").lstrip()
            if not text:
                continue
            if text[0] == "{":
                try:
                    _, end = json.JSONDecoder().raw_decode(text)
                except json.JSONDecodeError:
                    continue
                text = text[end:]
            head = None
            if text:
                yield text
    finally:
        await stream.aclose()


async def _split(stream):
    """Reads the stream up to the end of its JSON line: (the JSON, the text after it so far) or (None, what came)."""
    buf = ""
    async for delta in stream:
        buf += delta
        start = buf.find("{")
        if start < 0:
            if len(buf) > 200:
                break
            continue
        if "}" not in delta and "}" not in buf[start:]:
            continue
        try:
            head, end = json.JSONDecoder().raw_decode(buf[start:])
        except json.JSONDecodeError:
            continue
        if isinstance(head, dict):
            return head, buf[start + end:]
    return None, buf


async def phrases(stream):
    """The words in whole phrases, cleaned: the voice sounds natural, and the first one is out early."""
    stream, buf, first = _no_json(stream), "", True
    try:
        async for delta in stream:
            buf += delta
            cut = max((m.end() for m in re.finditer(r"[.?!।,;:](?=\s)|\n", buf)), default=0)
            if cut and len(buf[:cut].strip()) >= 12:
                piece, buf = _clean(buf[:cut], first), buf[cut:]
                if piece:
                    first = False
                    yield piece
        piece = _clean(buf, first)
        if piece:
            yield piece
    finally:
        await stream.aclose()


def _clean(text: str, first: bool = False) -> str:
    text = re.sub(r"```(?:json)?|[*_#`]+", " ", text)
    text = re.sub(r"^\s*(?:Agent|SAY)\s*:\s*", "", text)
    text = re.sub(r"\b(?:Q\d+[ab]?|C\d+\.\d+)\b", "", text)  # the form's own numbers
    text = " ".join(text.split())
    # "No dental problems noted.": her echo of a plain no, before every question.
    if first and re.fullmatch(r"No (?!problem\b|worries)[^.?!]{3,110}[.!]", text):
        return ""
    # "No, I understand." / "ಇಲ್ಲ, ಸರಿ.": sounds as if she were answering the question herself.
    bare = re.sub(r"^(?:No|Yes|ಇಲ್ಲ|ಹೌದು|नहीं|हाँ|हां)[,.]\s+", "", text) if first else text
    return text if bare == text else bare[:1].upper() + bare[1:]
