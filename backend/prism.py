"""Sarvam Prism, the decision model: a second opinion on what the language model decided.

It writes no text. It is given a state and questions, and answers each with one of the options named for it and a probability.
Here it only ever takes something back: an answer the reply did not give, an illness nobody told of, words that ask another
question than the one that is due. What it is not sure of stays as the language model read it.

Off unless TELEMER_PRISM is set (flow_brain.py):
    TELEMER_PRISM=on    the reply is read a second time, beside the language model: no waiting is added but for a slow answer
    TELEMER_PRISM=all   and the words about to be spoken are checked against the question that is due: they are held back until then

What is sent: the question asked and the applicant's reply, to Sarvam, which already hears and speaks the call.
Every use is counted, and stops at a number of rupees and of requests for one call: ``Budget``.
"""
import os

import aiohttp

from brain import API

URL = os.getenv("PRISM_URL", f"{API}/v2/systemone")
MODEL = "sarvam-prism"
#: Rupees a token of input; it has no output (docs.sarvam.ai, 24 Dec 2026, without GST).
PRICE = 4 / 1e6
#: How sure it must be before anything is taken back. Sarvam's own advice: act on 0.9, leave the rest to a person.
SURE = float(os.getenv("PRISM_SURE", "0.9"))
#: One request may take this long; and after the model's reading is there, the second opinion is waited for this long at most.
SECS, WAIT = float(os.getenv("PRISM_SECS", "2.5")), float(os.getenv("PRISM_WAIT", "0.6"))
#: For one call, at the most. A call of half an hour uses a few paise.
CALL_RUPEES, CALL_REQUESTS = float(os.getenv("PRISM_CALL_RUPEES", "2")), int(os.getenv("PRISM_CALL_REQUESTS", "400"))
#: This many requests in a row without an answer, and it is not asked again in that call.
MAX_FAILS = 3


def mode() -> str:
    """"" (off), "on" or "all". Read at each call, so no restart is needed."""
    v = os.getenv("TELEMER_PRISM", "").strip().lower()
    return "all" if v == "all" else "on" if v in ("on", "1", "yes", "true") else ""


class Budget:
    """What may still be spent. Nothing is asked once the rupees or the requests are used up, or after too many failures in a row."""

    def __init__(self, rupees: float = CALL_RUPEES, requests: int = CALL_REQUESTS):
        self.rupees, self.requests = rupees, requests
        self.tokens = self.asked = self.fails = 0

    def spent(self) -> float:
        return self.tokens * PRICE

    def open(self, about: int = 0) -> bool:
        """``about``: the tokens the next request is expected to use."""
        return self.fails < MAX_FAILS and self.asked < self.requests and (self.tokens + about) * PRICE < self.rupees


async def decide(http: aiohttp.ClientSession, key: str, state, questions: dict, secs: float = SECS) -> tuple[dict, int]:
    """One request. Returns (the answers by question, the tokens it was billed for); raises when it fails."""
    async with http.post(URL, headers={"api-subscription-key": key}, json={"model": MODEL, "state": state, "questions": questions},
                         timeout=aiohttp.ClientTimeout(total=secs)) as r:
        if r.status != 200:
            raise RuntimeError(f"Prism answered {r.status}: {(await r.text()).replace(key, '(key)')[:300]}")
        data = await r.json()
    answers = data.get("answers")
    if not isinstance(answers, dict):
        raise RuntimeError(f"Prism gave no answers: {str(data)[:200]}")
    return answers, int((data.get("usage") or {}).get("input_tokens") or 0)


# -- reading its answers ----------------------------------------------------------------------------
def top(answer) -> tuple[str, float]:
    """(the option it chose, how probable): ("", 0) where there is none."""
    if not isinstance(answer, dict) or not answer.get("choice"):
        return "", 0.0
    p = (answer.get("probabilities") or {}).get(answer["choice"])
    return str(answer["choice"]), float(p if p is not None else 0)


def yes(answer) -> float | None:
    """The probability of yes for a yes-or-no question; None where there is no answer."""
    v = answer.get("noul") if isinstance(answer, dict) else None
    return float(v) if isinstance(v, (int, float)) else None


# -- the questions ----------------------------------------------------------------------------------
DOING = {"type": "choice", "instructions": "What is the applicant doing in this reply to the examiner's question?", "criteria": {
    "answer": "They answer the question, fully or in part, even with other talk around it.",
    "repeat": "They ask to hear the question again, or say they did not hear or did not understand it.",
    "asks": "They only ask the examiner something or complain, and give no answer to the question.",
    "wait": "They ask for a moment to think, to recall or to look something up, and give no answer yet.",
    "refuse": "They do not want to answer this one question, or say they have answered it already. They do not ask for the call to end.",
    "stop": "They want the whole call to end or stop now, or say they will not go on with the call.",
    "person": "They ask to talk to a human being instead of this automated call.",
    "other": "Their words are not about the question at all: talk to somebody else, noise, or an unrelated remark.",
}}
ANSWER = {"type": "choice", "instructions": "The examiner's question can be answered with yes or no. What does the applicant's reply say to it?", "criteria": {
    "yes": "Their words mean yes to this question.",
    "no": "Their words mean no to this question.",
    "unknown": "They say that they do not know or do not remember.",
    "none": "Their words give neither a yes nor a no to this question: they are about something else, or ask something back.",
}}


def about_reply(question: str, said: str, yes_no: bool) -> tuple[dict, dict]:
    """(state, questions) for the second reading of a reply."""
    return {"The examiner asked": question, "The applicant replied": said}, {"doing": DOING, **({"answer": ANSWER} if yes_no else {})}


def about_conditions(question: str, said: str, names: list[str]) -> tuple[dict, dict]:
    """Did they say they have it? One yes-or-no question for each illness the model wants to put on the form."""
    return {"The examiner asked": question, "The applicant replied": said}, {
        f"c{n}": {"type": "noul", "instructions": f'In this reply, does the applicant say that they themselves have, or have had, this illness or symptom: "{name}"? '
                  "Naming a medicine they take is not saying so. Something a relative has is not theirs."} for n, name in enumerate(names)}


def about_words(question: str, words: str) -> tuple[dict, dict]:
    """Do the words about to be spoken ask the question that is due?"""
    return {"The question that must be asked now": question, "What the examiner is about to say": words}, {"asks": {
        "type": "choice", "instructions": "Does what the examiner is about to say ask the question that must be asked now?", "criteria": {
            "same": "It asks that question and no other question. It may be in other words or in another language, may leave out examples, and may begin with a short reaction or an explanation.",
            "other": "It asks a different question, or asks more than that one question.",
            "none": "It asks no question at all.",
        }}}


def about_names(said: str, words: list[str]) -> tuple[dict, dict]:
    """Is this word the name of a medicine? Asked before a name on no list is looked up anywhere."""
    return {"The applicant said": said}, {
        f"m{n}": {"type": "noul", "instructions": f'In what the applicant said, is "{w}" used as the name of a medicine, a brand or a drug? '
                  "An ordinary word, a name of a person or the name of an illness is not."} for n, w in enumerate(words)}


def weigh(head: dict, current: str, yes_no: bool, answers: dict, sure: float = SURE) -> tuple[dict, str, str]:
    """What the second reading changes in the model's reading of a reply: (the reading to use, why for the log, what the examiner is told).
    It only ever takes back; ("" , "") when it changes nothing."""
    doing, p = top(answers.get("doing"))
    read, pa = top(answers.get("answer"))
    act, mine = str(head.get("act") or "answer"), (head.get("answers") or {}) if isinstance(head.get("answers"), dict) else {}
    without = lambda: {k: v for k, v in mine.items() if k != current}  # noqa: E731
    if doing in ("stop", "person") and p >= sure and act not in ("stop", "human", "refuse"):  # not wanting to answer one question is not wanting the call to end
        return {**{k: v for k, v in head.items() if k not in ("answers", "new", "more")}, "act": "stop" if doing == "stop" else "human"}, f"they want to {doing}: {p:.2f}", ""
    if act != "answer" or current not in mine:
        return head, "", ""
    if doing == "wait" and p >= sure:  # "let me recall" is not "I don't know"
        return {**{k: v for k, v in head.items() if k not in ("new", "more")}, "answers": without(), "act": "wait"}, f"asked for a moment: {p:.2f}", ""
    if doing == "other" and p >= sure:
        return {**{k: v for k, v in head.items() if k not in ("answers", "new", "more")}, "act": "unclear"}, f"not about the question: {p:.2f}", ""
    if doing == "repeat" and p >= sure:
        return {**head, "answers": without(), **({} if without() else {"act": "repeat"})}, f"asked to hear it again: {p:.2f}", ""
    if not yes_no or pa < sure or read not in ("yes", "no", "none"):
        return head, "", ""
    first = str(", ".join(mine[current]) if isinstance(mine[current], list) else mine[current]).strip().lower()
    mine_is = "yes" if first.startswith("yes") else "no" if first.startswith("no") else ""
    if not mine_is or read == mine_is:
        return head, "", ""
    if read == "none":
        return {**head, "answers": without()}, f"read as {mine_is}, but the reply gives no yes or no: {pa:.2f}", (
            f"{current}: their words gave no clear yes or no to this question. It is NOT saved. Ask it again in other, simpler words.")
    return {**head, "answers": without()}, f"read as {mine_is}, a second reading says {read}: {pa:.2f}", (
        f"{current}: it is not certain whether they mean yes or no. It is NOT saved. Ask them once more, plainly, whether it is a yes or a no.")
