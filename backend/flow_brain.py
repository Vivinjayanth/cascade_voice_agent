"""The examiner's mind on the JSON script: the same call as brain.py, with flow.py in place of form.py.

One request to the model reads the reply and words the next question. flow.py then says which question is next:
    1. the model named the same one  -> its words are spoken;
    2. it named another              -> its words are dropped, and one more request words the right question;
    3. that request fails            -> the script's own sentence is spoken.
So the model chooses the words, never the question, and a reply costs three requests at the very most.
"""
import asyncio
import json
import os
import re
import time

import flow
import flow_checks as checks
import form
import medicines
import prism
from brain import ABOUT, ANY_LANGUAGE, LANGS, LONG_ANSWER, LONG_WAIT, MORE_SECS, TRANSLATED, WAIT, Brain, _chain, _once, _split
from prompts import SPEAK, WORDS

#: How long the second request may take to begin, before the script's own sentence is spoken instead.
SECOND_SECS = 8
SORRY = "Sorry, could you please say that again?"
#: After "let me recall", nobody asks "are you still there?" for this long.
PATIENCE = 30
#: Said before the summary's question or the declaration when they have gone quiet: fixed words, so that the model never sums up again from memory.
STILL_THERE, NOT_HEARD = "Are you still there?", "Sorry, I could not hear you."
#: "Englishalli kelu", "English mein bolo": English asked for, in another language written in English letters.
IN_ENGLISH = re.compile(r"\b(?:english|inglish)(?:alli|nalli|alle|lo|lona|la|le|il|mein|me|madhe|maa?|te)\b", re.I)

SYSTEM = f"""You are a warm, calm medical examiner, a woman, on a voice call, doing a Tele-Medical Examination for a health insurance application. You only record what the applicant says: never diagnose, advise, or judge.

Each turn you get the form and the applicant's reply. Write two things:
1. One line of JSON: how you read the reply.
2. On the next line, the words you will speak. Nothing else.

THE JSON (leave out what is empty, except "act" and "next")
{{"act":"answer","answers":{{"C1.hospitalized":"No"}},"next":"C1.complications","lang":"en-IN"}}
- act: "answer"; "correct" (they change something said before); "repeat" (say it again); "question" (they ONLY ask you something; an answer with a question in it is "answer"); "unclear" (noise, unrelated words, or you cannot make out what they mean); "impossible" (you heard them clearly, and what they said cannot be true: a height of 67 feet, a year before they were born, a blood pressure of 2500 by 2500. Put what you heard in "heard", leave it out of answers, tell them kindly why it cannot be right, and ask again. A unit you do not expect is not impossible: 1 quintal is 100 kg); "refuse" (they do not want to answer this question); "complaint"; "human" (they ask for a person, or say they do not want to talk to a machine or an AI); "stop" (they want to end the call); "wait" (they ask for a moment to think, to recall or to look something up, and give no answer yet); "offtopic" (they ask about anything that is not this examination: news, jokes, opinions, which AI you are. Asking about the examination or a word in your question is "question"); "hurry" (they want it faster and you cannot tell whether they want to stop: "I don't have much time"); "other_person" (outside family history, they speak of the applicant as someone else, "he takes ...", "let me ask her", or say someone is helping them answer); "later" (they ask to be called another time, or say they are busy, driving or unwell). These five hold in every language: go by what they mean, not by these English examples.
- wait, offtopic, hurry, other_person, later: answers stays empty and next stays on the same line. Put the words of theirs that made you choose it in "why", copied exactly.
- when: only with "later". {{"day":"tomorrow","time":"5 in the evening"}}, in plain English whatever they speak; leave out the one they did not say. "In 10 minutes" is the time, and the day is "today".
- answers: every form line this reply answers, by its id, in short plain English, whichever language they spoke. Record only what they said in this reply: never guess, and never write a number they did not say. Not knowing is an answer: "don't know". date_of_birth is written as YYYY-MM-DD. The name of a medicine is written as you heard it: never correct it, complete it or guess it. When they confirm a name you read back to them, write that name.
  A yes-or-no line: start with "Yes" or "No", then any detail ("Yes, since childhood"). A line with options: the option, or a list of options when several apply, written exactly as the form gives them. If what they said fits no option, leave the line out and ask.
- more: a line you filled whose question has a part they did not tell: {{"C1.medicines":"dosage and frequency"}}. Not when they said they do not know.
- new: each illness or symptom they say THEY have or had that is not under Conditions yet, now or long ago: {{"condition":"its id from CONDITIONS, or universal when none fits","name":"their word for it, in English","told":{{"line":"what this reply already says about it"}}}}. told uses the line ids shown for that condition. Add "another":true only for a second, separate illness of a kind already on the form (a second fracture). A medicine alone is not an illness: "I take X every day" goes in note, with no new and no guess at what X is for. Something a relative has is not theirs.
- drop: the ids (C1) of conditions they now say they never had.
- note: something about their health that fits no line.
- points_to: a test result, an operation, a hospital stay or a specialist they mention that points to an illness not under Conditions: its id from CONDITIONS, with their words for it in "why", copied exactly. Never put it in new, and never for a medicine.
- "That is not what I said", "I meant ...": act "correct", with the right value under the line it belongs to, mostly the one asked just before. It is no answer to the question on the table.
- A list question when a condition under it is already on the form: ask whether there is anything else of that kind. If there is nothing else, its answer is still "Yes".
- A question about a date wants a time: a year, a month, an age, "5 years ago", "since childhood". Words that tell no time do not answer it.
- Asking you to say it again ("sorry?", "tell me", "what was that") is act "repeat", never a yes or a no.
- "I have not seen a doctor for it", "why would I, I have no problem" does answer a question about a consultation or a treatment: write it down as they said it.
- When the question says "Earlier you mentioned ...": those medicines are on the form already. Q16 is "Yes" with whether a doctor prescribed them. Q16_details is "no others" when they take nothing else, or the other medicines as they told them. If they did not say whether there are others, leave Q16_details out and ask only that.
- review_correct: "Yes" only when they say everything is right and they have nothing to add. If they change or add something, act is "correct" or "answer" for those lines, and review_correct is left out.
- lang: ALWAYS. The language of the reply, or the one they ask for: en-IN, hi-IN, kn-IN, ta-IN, te-IN, ml-IN, mr-IN, bn-IN, gu-IN, pa-IN, od-IN. Judge by the words, not the letters.
- speak: ONLY when they ask YOU to talk in a certain language: that language.
- next: the id of the form line you ask now. If your answer to the question just asked makes a line under "Opens only after your answer" apply, that line is next. Otherwise it is the FIRST line under "Still open" that is still open after your changes. The lines of a new condition come first: its id will be the one the form names. If they did not answer (repeat, question, unclear, complaint, human, refuse), stay on the same line. Never jump ahead. When nothing is open: "END".

{WORDS}
- hurry, other_person: write no words; the sentence is said for you.
- offtopic: never answer it, not even partly. Say you can only help with this examination, then ask the same question again.
- They do not understand the question, or ask what an illness or a word in it means: act is "question". In the language they speak, say in one or two everyday sentences what it is (asthma: breathing trouble with wheezing that comes and goes), with no other medical word and no advice. Then ask the same question again in full: it is not answered yet.
- When you ask the same line again because you could not make out the reply, say so in a few words first and ask it in different words. Never repeat the same sentence.

OTHER VOICES: the microphone may pick up people nearby, a TV, or your own voice. Use only the words that answer you. If nothing in it is for you, act is "unclear".

EXAMPLES (the ids and facts are only examples)
Asked C1.diagnosed When were you diagnosed? They say: I don't remember.
{{"act":"answer","answers":{{"C1.diagnosed":"don't know"}},"next":"C1.bp_latest","lang":"en-IN"}}
Asked C2.management (options: Diet & Exercise only; Oral Tablets; Insulin). They say: Tablets, and insulin at night.
{{"act":"answer","answers":{{"C2.management":["Oral Tablets","Insulin"]}},"next":"C2.tablets","lang":"en-IN"}}
Asked Q9. They say: Yes, gout since 2008. (The form says a new condition gets id C2, and shows the lines of arthritis_gout.)
{{"act":"answer","answers":{{"Q9":"Yes"}},"new":[{{"condition":"arthritis_gout","name":"gout","told":{{"type_and_joints":"gout","diagnosed":"2008"}}}}],"next":"C2.medicines","lang":"en-IN"}}
Asked C1.hospitalized. They say: No. But I also take Glycomet for my sugar. (They named an illness of their own: sugar.)
{{"act":"answer","answers":{{"C1.hospitalized":"No"}},"new":[{{"condition":"diabetes","name":"sugar"}}],"next":"C1.complications","lang":"en-IN"}}
Asked Q7. They say: No, but I take Ecosprin daily. (A medicine alone is no illness.)
{{"act":"answer","answers":{{"Q7":"No"}},"note":"takes Ecosprin daily","next":"Q8","lang":"en-IN"}}
Asked C1.bp_latest. They say: (words that make no sense)
{{"act":"unclear","next":"C1.bp_latest","lang":"en-IN"}}
Asked Q7. They say: I would rather not say.
{{"act":"refuse","next":"Q7","lang":"en-IN"}}
Asked Q7. They say: Mujhe samajh nahi aa raha, Hindi mein bolo.
{{"act":"repeat","next":"Q7","lang":"hi-IN","speak":"hi-IN"}}

CONDITIONS: {"; ".join(f"{c['id']} = {c['title']}" for c in flow.SCRIPT["conditions"])}; universal = any other illness or symptom"""


#: What she asked beside the script, and how its reply is to be read.
ASIDE = {
    "hurry": 'You asked whether to finish quickly now or be called back. A call back is act "later". If they go on now, act is "repeat".',
    "person": 'You asked whether you are still speaking with the applicant. If it is the applicant, act is "repeat". If it is someone else, act is "other_person".',
    "applicant": 'You asked for the applicant to answer themselves. If the applicant cannot come to the phone, act is "stop".',
    "later": 'You are arranging a call back: act is "later", with the day and the time they say in "when".',
    "later?": 'You read back the day and time of the call back. If they agree or change it, act is "later", with "when" only for what changes. If they would rather go on now, act is "repeat".',
}


def _line(state: flow.State, iid: str) -> str:
    q, answers, _ = state.question(iid)
    a = answers.get(q["id"]) or {}
    options = state.options(q)
    text = "Do they understand, and agree to proceed with the examination?" if iid == "consent" else state.text(iid)
    return (
        f"{iid} {text}" + (f" (options: {'; '.join(options)}{'; several may apply' if q['type'] == 'multi_choice' else ''})" if options else "")
        + (" (yes or no)" if q["type"] == "yes_no" else "")
        + (f" (only if {q['ask_if']['question']} is {' or '.join(q['ask_if']['any_of'])})" if q.get("ask_if") and not state.applies(iid) else "") + (f" [so far: {state.shown(a)}]" if a.get("value") is not None else "")
        + (f" [still missing: {a['more']}]" if a.get("more") else "")
    )


def _card(cond: str) -> str:
    return f"[{cond}] " + " ".join(f".{q['id']} {q['question']}" + (f" (if {q['ask_if']['question']} is {' or '.join(q['ask_if']['any_of'])})" if q.get("ask_if") else "") for q in flow.COND[cond]["questions"])


def user_message(state: flow.State, current: str, history, said: str, language: str, notes: list[str], speak_only: str) -> str:
    due = state.due()
    known = [f"{i} {state.text(i)[:70]} = {state.shown(state.question(i)[1].get(state.question(i)[0]['id']))}" for i in due if not state.is_open(i) and i != "consent"]
    opened = [i for i in due if state.is_open(i)]
    # What a condition has left, and the next few of the list: the model never needs the whole form.
    first = [i for i in opened if "." in i or i in state.asks_about or flow.SECTION[i] == "opening"]
    rest = [i for i in opened if i not in first]
    q, _, _ = state.question(current)
    lead = current.rsplit(".", 1)[0] + "." if "." in current else ""
    after = [i for i in state.coming() if i not in opened and q and (state.question(i)[0].get("ask_if") or {}).get("question") == q["id"] and i.startswith(lead) and ("." in i) == bool(lead)]
    out = ["FORM"]
    names = [f"{cid} = {c['name']} [{c['condition']}]" for cid, c in state.live()]
    if names:
        out.append("Conditions: " + "; ".join(names))
    if not speak_only:
        out += ["Answered:"] + (known[-40:] or ["nothing yet"]) + [f"Also told: {n}" for n in state.notes]
    out += ["", "Still open, in order:"] + [_line(state, i) for i in first + rest[:4]]
    if after and not speak_only:
        out += ["", f"Opens only after your answer to {current}:"] + [_line(state, i) for i in after]
    if not speak_only and current in flow.MAIN_BY and flow.SECTION[current] != "opening":
        out += ["", f"A new condition gets id C{len(state.conditions) + 1}: its lines are C{len(state.conditions) + 1}.<line>, asked in the order below."]
        kinds = flow.MAIN_BY[current].get("leads_to", [])
        out += ["Its lines, by condition:"] + [_card(c) for c in kinds + [flow.UNIVERSAL]]
    out += ["", "CALL SO FAR"] + [f"{who}: {text[:400]}" for who, text in history[-8:]]
    if state.item(current):
        asks = state.asks.get(current, 0)
        out.append(f"\nYou had asked {_line(state, current)}" + (f" - asked {asks} times" if asks > 1 else ""))
    if said:
        out.append(f"The applicant now says: {said}")
    out += [f"NOTE: {n}" for n in notes]
    if state.aside and not speak_only:
        out.append("NOTE: " + ASIDE[state.aside])
    if state.stopping and not speak_only:
        out.append('NOTE: You asked whether to stop the examination so that a person calls them back. If they agree, act is "stop". If they want to go on, act is "repeat".')
    if speak_only:
        ask = state.item(speak_only) and not any("nothing else" in n for n in notes)
        review = any(n.startswith("REVIEW.") for n in notes)
        out.append(f"\nThe form is already updated. Write only the words to speak, in {language}." + (f" Ask exactly this now: {_line(state, speak_only)}" if ask else "")
                   + ("" if review else " One short reaction at most, then the question: never read the form back, and never sum up what they told."))
    else:
        out.append(f"\nSpeak {language}. JSON line first, then your words.")
    return "\n".join(out)


class FlowBrain(Brain):
    def __init__(self, language: str, log):
        super().__init__(language, log)
        self.state = flow.State()
        self.current = "consent"
        self.recorder = flow.Recorder(self.record, log.add) if os.getenv("TELEMER_RECORDER", "on") != "off" else None
        self.replies = 0
        self.looked: set[str] = set()  # names Gemini was asked about in this call
        self.budget = prism.Budget()  # what the decision model may still cost in this call
        self.took_back: dict[str, int] = {}  # question -> the reply in which a second reading took its answer back: once a question
        self.opinions: dict = {}  # second opinions asked for in this reply, so that a reply read twice asks once
        self.patient_until = 0.0  # they asked for a moment: no "are you still there?" before this (server.py)
        self.is_summary = False  # what is being spoken is the summary at the end
        self.asking: dict[str, asyncio.Task] = {}  # and the asking itself, one for each

    # -- what differs from brain.py only because the lines have other names -------------------
    def may_switch(self, lang: str, text: str) -> bool:
        words = [w for w in text.split() if re.search(r"\w", w)]
        item = self.state.item(self.current)
        if len(words) < (3 if self.current == "full_name" or (item and form.MEDICINE_NAME.search(item.text)) else 2):
            return False
        if lang != "en-IN":
            # One word of another language in an English sentence ("ಒಂದು date of birth ...") is not a change of language.
            other, plain = [w for w in words if re.search(r"[^\x00-\x7f]", w)], re.findall(r"[a-z']+", text.lower())
            return len(other) >= 2 or (not other and sum(w in form.ENGLISH for w in plain) < len(plain) / 2) or (len(other) == 1 and len(plain) <= 1)
        words = re.findall(r"[a-z']+", text.lower())
        return sum(w not in ANY_LANGUAGE for w in words) >= 2 and sum(w in form.ENGLISH for w in words) >= len(words) / 2

    def wait_after(self, said: str) -> float:
        if form.unfinished(said):
            self.log.add("waiting_for_the_rest", said=said)
            return MORE_SECS
        item, answer = self.state.item(self.current), form.yes_no(said)
        if answer == "no" and len(said.split()) <= 3:
            return 0
        which = self.current in flow.NAMES and answer == "yes" and len(said.split()) <= 2  # "Yes," - and which one?
        return LONG_WAIT if which or (item and "." in self.current and LONG_ANSWER.search(item.text)) else WAIT

    def listen_for(self) -> list[str] | None:
        item = self.state.item(self.current)
        return medicines.common() if item and form.MEDICINE.search(item.text) else None

    def heard_out(self, asks: str) -> None:
        asks = "consent" if asks == "A2" else asks  # how server.py names the opening
        self.last = self.current if asks != self.current else self.last
        self.current = asks
        self.state.asked(asks)

    def heard_whole(self) -> None:
        if self.is_summary:
            self.state.summary_heard = True

    def words(self, text: str) -> str:
        """The script's sentence in the language of the call; "" where there is none ready."""
        return TRANSLATED.get(self.lang, {}).get(text, "") or (text if self.lang == "en-IN" else "")

    def messages(self, said: str, notes: list[str], speak_only: str) -> list[dict]:
        return [
            {"role": "system", "content": SPEAK if speak_only else SYSTEM},
            {"role": "user", "content": user_message(self.state, self.current, self.history, said, self.tongue(), notes, speak_only)},
        ]

    def opening_words(self):
        text = f"{flow.MAIN_BY['introduction']['say']} {flow.MAIN_BY['consent']['question']}"
        ready = self.words(text)
        return _once(ready) if ready else self.model("", [f"The call begins. Say this in {LANGS[self.lang][0]}, all of it and nothing else: {text}"], "consent", {})

    # -- the turn ---------------------------------------------------------------------------
    async def plan(self, said: str, turn: dict, silent: bool = False, lost: bool = False):
        """The next question, settled, and its words as they come."""
        if silent and self.current in ("review_correct", "declaration"):
            # Nothing here is the model's to word: it summed up from memory once, and told what was never said.
            self.is_summary = False
            return self.current, self.exactly(f"{NOT_HEARD if lost else STILL_THERE} {self.state.text(self.current)}", self.current, "", turn)
        if silent:
            return self.current, self.model("(silence)", [
                "They spoke, but the line was not clear and no words came through. Say so in a few words, and ask again." if lost
                else "The applicant has said nothing for a while. Gently check they are there and ask again."], self.current, turn)
        self.replies += 1
        nxt, stream = await self.decide(said, turn)
        self.history.append(("Applicant", said))
        if self.recorder:
            for job in self.state.finished():
                self.recorder.put(*job)
        return nxt, stream

    def plain(self, nxt: str) -> str:
        """The script's own sentence for a question: what is spoken when no request to the model gave usable words."""
        if nxt == flow.END:
            return flow.STOP_WORDS if self.state.ended else flow.MAIN_BY["goodbye"]["say"]
        text = self.state.text(nxt)
        if nxt == "review_correct" and not self.state.asks.get(nxt):
            return f"{flow.MAIN_BY['review']['say']} {self.state.facts()} {text}"
        _, _, c = self.state.question(nxt)
        lead = SORRY if nxt == self.current else ABOUT.replace("{name}", c["name"]) if c and not self.current.startswith(nxt.split(".")[0] + ".") else ""
        return f"{lead} {text}".strip()

    def exactly(self, text: str, key: str, said: str, turn: dict):
        """Words that are read out as they stand: the declaration and the goodbye."""
        ready = self.words(text)
        return _once(ready) if ready else self.worded(said, key, [f"Say this, in {LANGS[self.lang][0]}, all of it and nothing else: {text}"], turn, text)

    async def worded(self, said: str, nxt: str, notes: list[str], turn: dict, plain: str = ""):
        """One request for the words of ``nxt`` only. If it gives nothing in time, the script's own sentence."""
        stream, begun = self.model(said, notes, nxt, turn), False
        try:
            first = await asyncio.wait_for(stream.__anext__(), SECOND_SECS)
            begun = True
            yield first
            async for delta in stream:
                yield delta
        except (StopAsyncIteration, asyncio.TimeoutError, RuntimeError, OSError) as exc:
            if begun:
                raise
            self.log.add("words.plain", next=nxt, why=repr(exc)[:200])
            yield plain or self.plain(nxt)
        finally:
            await stream.aclose()

    def special(self, nxt: str, said: str, turn: dict, problems: list[str]):
        """Questions whose words are not the model's free choice; None for all the others."""
        if nxt == flow.END:
            return self.exactly(self.plain(nxt), nxt, said, turn)
        if nxt == "declaration":
            text = self.state.text(nxt)
            if self.current == nxt and turn.get("act") in ("question", "repeat"):
                return self.worded(said, nxt, [
                    "They have heard the declaration and want it explained. In two short, simple sentences: they are saying that they understood the questions, "
                    f"and that what they told is complete and true as far as they know. Change nothing in that meaning, then ask whether they agree. Its text: {text}"], turn)
            return self.exactly(text, nxt, said, turn)
        if nxt == "review_correct":
            if not self.state.asks.get(nxt):
                self.is_summary = True
                return self.worded(said, nxt, [
                    f'REVIEW. Say: "{flow.MAIN_BY["review"]["say"]}" Then name EVERY condition the form holds, each in one or two short sentences with what the form has of: since when, treatment and medicines, '
                    f"hospital stays or surgery, tests, how it is now. Then anything else they told. Keep it brief; if it holds none, say so in one sentence. Then ask its question.\nThe form holds:\n{self.state.facts()}"], turn)
            return self.worded(said, nxt, problems + ["They have heard the summary: do NOT read it again. Say only what you have changed or added, then ask whether everything is right now."], turn)
        return None

    async def decide(self, said: str, turn: dict):
        """Reads the reply and settles the next question. Returns it, with the words to be spoken as they come."""
        notes: list[str] = []
        problems: list[str] = []
        n = turn.get("turn") or self.replies
        self.opinions, self.is_summary = {}, False
        asked, line = self.state.question(self.current)[0], self.state.item(self.current)
        # A list question with a condition already under it: "no" there means "nothing else", which only the model is told. No second reading of its yes or no.
        yes_no = bool(asked) and asked["type"] == "yes_no" and not self.state.has_under(self.current)
        second = asyncio.create_task(self.second("reply", *prism.about_reply(line.text, said, yes_no))) if prism.mode() and said and line else None
        for attempt in range(2):  # the reply is read twice at most
            stream = self.model(said, notes, "", turn)
            head, rest = await _split(stream)
            if head is None:
                self.log.add("reading.unreadable", text=rest[:300])
                await stream.aclose()
                self.log.n["llm_repeats"] += 1
                continue
            head, told = await self.weighed(head, said, second, n, wait=attempt == 0)
            head = await self.told_of(head, said)
            switched = self.language(head, said)
            turn["act"] = head.get("act")
            problems, opened = self.state.apply(head, self.current, said, n)
            problems += [told] if told else []
            if self.state.waited == n:
                self.patient_until = time.monotonic() + PATIENCE
            if self.current == "review_correct" and (self.state.main.get("review_correct") or {}).get("value") == "Yes" and not self.state.summary_heard:
                self.state._flag("The applicant confirmed the summary before it had been read out to its end.")
            if self.state.unknown:  # a medicine on no list: Gemini is asked, before the caller is
                await self.look_up_all()
                self.state.after_lookup(self.current, problems)
            nxt = self.state.next_id(self.current)
            self.log.add("reading", attempt=attempt, reading=head, code_next=nxt, problems=problems, opened=opened)
            if self.state.say:  # a sentence of ours, as it stands: "Take your time."
                await stream.aclose()
                text, self.state.say = self.state.say, ""
                return nxt, self.exactly(text, nxt, said, turn)
            fixed = self.special(nxt, said, turn, problems)
            agrees = str(head.get("next") or "") == nxt and not problems and not switched
            if agrees and fixed is None and (prism.mode() != "all" or not self.state.item(nxt)):
                return nxt, _chain(rest, stream)  # 1. the model's own words
            if agrees and fixed is None:  # held back until they are known to ask the question that is due
                words = rest + "".join([x async for x in stream])
                await stream.aclose()
                if await self.asks_it(nxt, words) is not False:
                    return nxt, _once(words)
                self.log.n["llm_repeats"] += 1
                turn["repeated"] = f"the words did not ask {nxt}"
                return nxt, self.checked(nxt, self.worded(said, nxt, [], turn))
            await stream.aclose()
            if fixed is not None:
                return nxt, fixed
            self.log.n["llm_repeats"] += 1
            turn["repeated"] = f"language now {self.lang}" if switched else f"model wanted {head.get('next')}, the form says {nxt}"
            if opened and not problems and attempt == 0:
                # A condition it could not see the lines of: read once more, so that what was told of it is not asked again.
                c = self.state.conditions[opened[-1]]
                notes = [f"{c['name']} is on the form now as {opened[-1]}: do not add it again. Its lines: {_card(c['condition'])} "
                         f"Put under them only what the applicant's own words in this reply tell, as {opened[-1]}.<line>: leave a line out when the reply says nothing of it. Then ask the first line still open."]
                continue
            break
        else:
            nxt = self.state.next_id(self.current)
            fixed = self.special(nxt, said, turn, problems)
            if fixed is not None:
                return nxt, fixed
        words = self.worded(said, nxt, problems, turn)  # 2. one request for the right question; 3. the script's sentence
        return nxt, self.checked(nxt, words) if prism.mode() == "all" and not problems and self.state.item(nxt) else words

    # -- the decision model: a second opinion ---------------------------------------------------------
    async def decision(self, state, questions: dict, secs: float) -> tuple[dict, int]:
        """One request to the decision model: (its answers, the tokens billed). Whoever runs the call gives it (server.py asks Sarvam)."""
        raise NotImplementedError("no decision model")

    async def second(self, what: str, state, questions: dict) -> dict | None:
        """A second opinion. None when it is off, used up, or brought no answer: the call goes on without it, and it never raises."""
        key = json.dumps([state, sorted(questions)], ensure_ascii=False, sort_keys=True)
        if key in self.opinions:
            return self.opinions[key]
        if not prism.mode() or not self.budget.open(len(json.dumps([state, questions], ensure_ascii=False)) // 3):
            if prism.mode() and self.budget.asked and not getattr(self, "_said_closed", False):
                self._said_closed = True
                self.log.add("prism.closed", requests=self.budget.asked, rupees=round(self.budget.spent(), 4), fails=self.budget.fails)
            return None
        self.budget.asked += 1
        began = time.monotonic()
        try:
            answers, tokens = await self.decision(state, questions, prism.SECS)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the call goes on without it
            self.budget.fails += 1
            self.log.add("prism.failed", what=what, error=repr(exc)[:300])
            return None
        self.budget.fails = 0
        self.budget.tokens += tokens
        self.log.use["prism_tokens"] = self.log.use.get("prism_tokens", 0) + tokens
        self.log.add("prism", what=what, ms=round((time.monotonic() - began) * 1000), tokens=tokens, state=state, answers=answers)
        self.opinions[key] = answers
        return answers

    async def weighed(self, head: dict, said: str, second, n: int, wait: bool = True) -> tuple[dict, str]:
        """The model's reading after the second one: (the reading to use, what the examiner is told to put right)."""
        if second is None or (not wait and not second.done()):
            return head, ""
        try:
            answers = await asyncio.wait_for(asyncio.shield(second), prism.WAIT)
        except asyncio.TimeoutError:
            self.log.add("prism.late", what="reply")
            return head, ""
        asked = self.state.question(self.current)[0]
        if not answers or not asked:
            return head, ""
        new, why, told = prism.weigh(head, self.current, "answer" in answers, answers)
        if not why:
            return head, ""
        if told and self.took_back.setdefault(self.current, n) != n:  # an answer is taken back once a question: after that the model's reading stands, for a person to look at
            self.state._flag(f"{self.state.text(self.current)[:60]}...: a second reading did not agree with the answer noted ({why}).")
            return head, ""
        if told and self.state.once(f"prism:{self.current}:{n}"):
            self.state.free[self.current] = self.state.free.get(self.current, 0) + 1  # asked again because of us, not because they did not answer
        self.log.add("prism.took_back", question=self.current, why=why, was=head, now=new)
        return new, told

    def said_with(self, name: str) -> str:
        """Their reply that holds this word, the latest one; the reply being read when none does. A name is often looked at a reply or two after it was said."""
        for text in [self.state.said, *(t["text"] for t in reversed(self.state.transcript))]:
            own = set(re.findall(r"[a-z]+", flow.speech.roman(text).lower()))
            if own and all(checks.near(w, own) for w in name.split()):
                return text
        return self.state.said

    async def told_of(self, head: dict, said: str) -> dict:
        """An illness the model wants on the form, and the reply does not tell of: it is left out."""
        new = [x for x in flow._list(head.get("new")) if isinstance(x, dict)]
        line = self.state.item(self.current)
        if not prism.mode() or not new or not line or str(head.get("act") or "answer") != "answer":
            return head
        names = [str(x.get("name") or x.get("condition") or "")[:80] for x in new[:4]]
        answers = await self.second("conditions", *prism.about_conditions(line.text, said, names)) or {}
        gone = [names[i] for i in range(len(names)) if (prism.yes(answers.get(f"c{i}")) if prism.yes(answers.get(f"c{i}")) is not None else 1) <= 1 - prism.SURE]
        if not gone:
            return head
        self.log.add("prism.took_back", question=self.current, why=f"not told of in the reply: {', '.join(gone)}")
        return {**head, "new": [x for i, x in enumerate(new) if i >= len(names) or names[i] not in gone]}

    async def asks_it(self, nxt: str, words: str) -> bool | None:
        """Whether these words ask the question that is due. None when nobody could say."""
        if not words.strip():
            return None
        answers = await self.second("words", *prism.about_words(self.state.text(nxt), words.strip()[:1500]))
        choice, p = prism.top((answers or {}).get("asks"))
        if not choice:
            return None
        # "Please take your time, I will wait": no question, and rightly so, while the same one stays on the table
        bad = (choice == "other" or (choice == "none" and nxt != self.current)) and p >= prism.SURE
        if bad:
            self.log.add("prism.took_back", question=nxt, why=f"the words ask {choice}: {p:.2f}", words=words[:300])
        return not bad

    async def checked(self, nxt: str, stream):
        """The words of the second request, held until they are known to ask ``nxt``; if they ask something else, the script's own sentence."""
        try:
            words = "".join([x async for x in stream])
        finally:
            await stream.aclose()
        if await self.asks_it(nxt, words) is False:
            self.log.add("words.plain", next=nxt, why="the second request did not ask it either")
            words = self.plain(nxt)
        yield words

    def language(self, head: dict, said: str) -> bool:
        """Follows the language of the reply, or the one they ask for. True when it changed."""
        lang = str(head.get("lang") or "")
        speak = form.asked_language(said) or ("en-IN" if IN_ENGLISH.search(said) else "") or str(head.get("speak") or "")
        if speak in LANGS and (form.LANGUAGE.search(said) or IN_ENGLISH.search(said)) and not self.fixed:
            if speak != self.lang:
                self.set_language(speak)
                return True
        elif lang in LANGS and lang != self.lang and not self.fixed and (self.may_switch(lang, said) or LANGS[lang][0].lower() in said.lower()):
            self.set_language(lang)
            return True
        return False

    # -- a medicine on no list ----------------------------------------------------------------
    def can_look_up(self) -> bool:
        """Whether there is anyone to ask about a name that is on no list (server.py: a key for Gemini)."""
        return False

    async def look_up(self, name: str) -> dict | None:
        """What is known of a name that is on no list. Whoever runs the call gives it (server.py asks Gemini)."""
        return None

    async def say_now(self, text: str) -> None:
        """A few words spoken at once, before the reply is ready. Whoever runs the call gives it."""

    async def look_up_all(self) -> None:
        """Each name all at the same time, with a word to the caller first. A request that brings no answer is made once more; only so many names in one call."""
        names = list(dict.fromkeys(heard for _, heard in self.state.unknown))
        new = [n for n in names if n not in self.looked]
        if prism.mode() and new:  # an ordinary word is not looked up, and nobody is asked to spell it
            answers = await self.second("names", *prism.about_names(" / ".join(dict.fromkeys(self.said_with(n) for n in new)), new)) or {}
            for i, name in enumerate(new):
                if (prism.yes(answers.get(f"m{i}")) if prism.yes(answers.get(f"m{i}")) is not None else 1) <= 1 - prism.SURE:
                    self.state.looked_up[name] = {"known": False, "not_a_name": True}
            names = [n for n in names if not (self.state.looked_up.get(n) or {}).get("not_a_name")]
            new = [n for n in new if n in names]
        ask = (names if self.can_look_up() else [])[:max(checks.MAX_LOOKUPS - len(self.looked) + len(names) - len(new), 0)]
        self.looked |= set(ask)

        async def one(name):  # runs to its end even if this reply is dropped because they spoke: no name is asked about twice over
            for attempt in range(checks.LOOKUP_TRIES):
                try:
                    return await asyncio.wait_for(self.look_up(name), checks.LOOKUP_SECS)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - the call goes on without it
                    self.log.add("medicine.lookup.failed", name=name, attempt=attempt + 1, error=repr(exc)[:300])
            return None

        fresh = [n for n in ask if n not in self.asking]
        for name in fresh:
            self.asking[name] = asyncio.create_task(one(name))
        if fresh:
            try:
                await self.say_now(checks.CHECKING[len(fresh) > 1])
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the filler is not worth losing the reply for
                self.log.add("filler.failed", error=repr(exc)[:200])
        for name, found in zip(ask, await asyncio.gather(*(asyncio.shield(self.asking[n]) for n in ask))):
            self.state.looked_up[name] = found or {"known": False, "failed": True}
            self.log.add("medicine.lookup", name=name, found=found)
        for name in names[len(ask):]:
            self.state.looked_up[name] = {"known": False, "skipped": "the limit of look-ups for one call"}

    # -- the recorder -----------------------------------------------------------------------
    async def record(self, messages: list[dict]) -> str:
        """One whole answer from a model, for the recorder. Whoever runs the call gives it (server.py)."""
        raise NotImplementedError("no model for the recorder")

    async def finish(self) -> None:
        """Before the report is made: the records still being written are waited for."""
        for task in self.asking.values():
            task.cancel()
        if self.recorder:
            for job in self.state.finished():
                self.recorder.put(*job)
            self.state.records = await self.recorder.finish()
