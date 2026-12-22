"""Tele-MER voice agent in the browser. Run:  python backend/server.py   then open http://localhost:8771

Browser mic -> Sarvam speech-to-text -> Sarvam LLM -> Sarvam text-to-speech -> browser. The model reads a reply and
says what it would ask next; form.py checks that before a word is spoken.
"""
import asyncio
import base64
import copy
import csv
import json
import os
import re
import statistics
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode, urlparse

import aiohttp
from aiohttp import web

import form
import medicines
from prompts import SPEAK, SYSTEM, user_message

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent  # the key (.env) and the logs (calls) stay outside the code
PAGE = ROOT / "frontend" / "index.html"
CALLS = ROOT / "calls"
PORT = 8771
API = os.getenv("SARVAM_URL", "https://api.sarvam.ai")  # another address only in test_app.py
#: Made for live talk, and never "thinks" first: on /v2, sarvam-105b spent all its tokens thinking and said nothing.
LLM_MODEL = "sarvam-105b-conversations"
#: Rupees, pay as you go, without GST (docs.sarvam.ai pricing page, 22 Dec 2026).
PRICE = {
    "llm_in": 10 / 1e6, "llm_cached": 0.25 / 1e6, "llm_out": 25 / 1e6, "stt_minute": 0.49,
    "bulbul:v4-flash": 2 / 1000, "bulbul:v3": 3 / 1000,
}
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
#: How long a pause ends the caller's turn. Longer where people stop to think or read from a strip of tablets.
PAUSE_MS, LONG_PAUSE_MS = 600, 1000
LONG_ANSWER = re.compile(r"medic|dosage|name|date of birth|reading|describe|cause and nature", re.I)
FILLER = re.compile(r"^(?:h+m+|m+h*m*|uh+|um+|ah+|ok(?:ay)?|हम्म|हूँ|हूं|ಹೂಂ|ಹ್ಞೂ|ಹ್ಞೂಂ|ಹ್ಮ್|ம்ம்)[\s.,!।]*$", re.I)
SILENT_SECS = 12
SPARE_SECS = 25
ABOUT = "Now, about your {name}."
#: The document's questions in the other languages, made once by translate.py.
TRANSLATED = {f.stem: json.loads(f.read_text(encoding="utf-8")) for f in (HERE / "languages").glob("*.json")}
#: How sure Sarvam must be that a sound is speech (its default is 0.3).
VOICE_AT = 0.5
#: A reply is held back for more words this often, then given: people talking nearby must not keep her silent.
MAX_HOLDS = 2
#: Waited after a sentence that is not finished ("Metformin for my"), on top of the pause.
MORE_SECS = 1.5


def api_key() -> str:
    """Read at every call, so a key added to .env works without a restart."""
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8-sig").splitlines():
            name, _, value = line.partition("=")
            if name.strip() == "SARVAM_API_KEY" and value.strip():
                return value.strip().strip("\"'")
    return os.getenv("SARVAM_API_KEY", "").strip()


def language_of(text: str, spoken: str) -> str:
    """The voice's language: from the script of what is about to be said."""
    for ch in text:
        for lang, low, high in SCRIPTS:
            if low <= ord(ch) <= high:
                return "mr-IN" if lang == "hi-IN" and spoken == "mr-IN" else lang
    return spoken


class Log:
    """Everything about one call: log.jsonl as it happens; summary.json, report.json and a line in calls.csv at the end."""

    def __init__(self):
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S_%f")[:-3]
        self.dir = CALLS / stamp
        self.dir.mkdir(parents=True)
        self.file = open(self.dir / "log.jsonl", "a", encoding="utf-8")
        self.start = time.monotonic()
        self.turns: list[dict] = []
        self.n = {"llm": 0, "llm_repeats": 0, "llm_cancelled": 0, "tts": 0, "stt_connections": 0, "errors": 0, "interruptions": 0}
        self.use = {"prompt": 0, "cached": 0, "output": 0, "stt_seconds": 0.0, "bulbul:v4-flash": 0, "bulbul:v3": 0}
        self.estimated = False

    def add(self, event: str, **data) -> None:
        if not self.file.closed:
            line = json.dumps({"at": round(time.monotonic() - self.start, 3), "event": event, **data}, ensure_ascii=False)
            key = api_key()  # an error's text can hold the request's headers
            self.file.write((line.replace(key, "(key)") if len(key) > 8 else line) + "\n")
            self.file.flush()

    def cost(self) -> dict:
        u = self.use
        parts = {
            "speech_to_text": u["stt_seconds"] / 60 * PRICE["stt_minute"],
            "llm": (u["prompt"] - u["cached"]) * PRICE["llm_in"] + u["cached"] * PRICE["llm_cached"] + u["output"] * PRICE["llm_out"],
            "text_to_speech": sum(u[m] * PRICE[m] for m in ("bulbul:v4-flash", "bulbul:v3")),
        }
        total, mins = sum(parts.values()), max(time.monotonic() - self.start, 1) / 60
        return {**{k: round(v, 3) for k, v in parts.items()}, "total": round(total, 3), "per_minute": round(total / mins, 3)}

    def summary(self) -> dict:
        def stats(key):
            v = sorted(t[key] for t in self.turns if t.get(key) is not None)
            return {"median": round(statistics.median(v)), "p90": round(v[min(len(v) - 1, int(len(v) * 0.9))]), "max": round(v[-1])} if v else None

        return {
            "seconds": round(time.monotonic() - self.start, 1), "turns": len(self.turns), "api_calls": self.n,
            "api_calls_total": self.n["llm"] + self.n["tts"] + self.n["stt_connections"],
            "usage": {**self.use, "stt_seconds": round(self.use["stt_seconds"], 1)},
            "cost_rupees": self.cost(), "cost_note": "Approximate: list prices without GST." + (" Some token counts are estimates." if self.estimated else ""),
            "latency_ms": {k: stats(k) for k in ("reply_delay", "stt", "llm_first_token", "check", "tts_first_audio")},
        }

    def close(self, state: form.State, reason: str, languages: list[str]) -> tuple[dict, dict]:
        summary, report = {**self.summary(), "ended": reason, "languages": languages}, state.report()
        self.add("call.end", **summary)
        self.file.close()
        for name, data in (("summary", summary), ("report", report)):
            (self.dir / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        book = CALLS / "calls.csv"
        row = {
            "call": self.dir.name, "seconds": summary["seconds"], "turns": summary["turns"], "api_calls": summary["api_calls_total"],
            "llm_calls": self.n["llm"], "llm_repeats": self.n["llm_repeats"], "errors": self.n["errors"], "cost_rupees": summary["cost_rupees"]["total"],
            "rupees_per_minute": summary["cost_rupees"]["per_minute"], "median_delay_ms": (summary["latency_ms"]["reply_delay"] or {}).get("median"),
            "max_delay_ms": (summary["latency_ms"]["reply_delay"] or {}).get("max"), "complete": report["complete"],
            "languages": " ".join(languages), "ended": reason,
        }
        new = not book.exists()
        with open(book, "a", newline="", encoding="utf-8-sig" if new else "utf-8") as f:
            w = csv.DictWriter(f, row)
            if new:
                w.writeheader()
            w.writerow(row)
        with open(book, encoding="utf-8-sig") as f:
            summary["call_number"] = sum(1 for _ in f) - 1
        return summary, report


class Call:
    def __init__(self, browser: web.WebSocketResponse, http: aiohttp.ClientSession, key: str, language: str):
        self.browser, self.http, self.key = browser, http, key
        self.fixed = language in LANGS
        self.lang = language if self.fixed else "en-IN"
        self.languages = [self.lang]
        self.pinned = False  # they asked for this language: kept, whatever they speak themselves
        self.other: str | None = None  # a language heard once, too short to be sure of
        self.log, self.state = Log(), form.State()
        self.history: list[tuple[str, str]] = []
        self.current = "A2"
        self.stt = None
        self.spare: tuple[str, aiohttp.ClientWebSocketResponse] | None = None
        self.task: asyncio.Task | None = None  # the reply being made
        self.jobs: list[asyncio.Task] = []
        self.audio_started = self.speaking = False
        self.opening = True  # the disclaimer is heard to its end: nobody can talk over it
        self.closing = False  # nor over the last words
        self.said = ""  # what the reply being made answers
        self.snapshot = None
        self.last = ""  # the line asked before this one: what a "that is wrong" is mostly about
        self.hints = True  # the names of medicines, for speech to text
        self.speech_end = self.quiet_since = self.spoke_at = time.monotonic()
        self.pause = PAUSE_MS
        self.silences = self.turn_no = self.holds = 0
        self.played, self.over = asyncio.Event(), asyncio.Event()
        self.reason = "The call was closed."

    # -- to the browser ---------------------------------------------------------------------
    async def tell(self, t: str, **data) -> None:
        if not self.browser.closed:
            try:
                await self.browser.send_json({"t": t, **data})
            except (ConnectionError, RuntimeError):
                pass

    async def show_form(self) -> None:
        nxt = self.state.item(self.current)
        items = self.state.all_items()
        await self.tell(
            "form", report=self.state.report(), current=self.current, question=nxt.text if nxt else "",
            done=sum(i.status != "open" for i in items), total=len(items), cost=self.log.cost(), calls=self.log.n,
        )

    async def fail(self, text: str, end: bool = False, **data) -> None:
        self.log.n["errors"] += 1
        self.log.add("error", text=text, **data)
        await self.tell("error", text=text)
        if end:
            self.reason = text
            self.over.set()

    # -- hearing ----------------------------------------------------------------------------
    async def listen(self) -> None:
        """Speech to text for the whole call; connects again if the line drops."""
        failures = 0
        while not self.over.is_set():
            q = {
                "language_code": self.lang.replace("od-", "or-") if self.fixed else "auto", "model": "saaras:v4", "stream_type": "fast",
                "mode": "codemix", "encoding": "linear16", "sample_rate": 16000, "threshold": VOICE_AT, "min_speech_duration_ms": 300, "silence_duration_ms": self.pause,
            }
            if self.hints:
                q["keyterms"] = json.dumps(medicines.common())
            try:
                async with self.http.ws_connect(
                    f"{API.replace('http', 'ws', 1)}/speech-to-text-realtime/ws?{urlencode(q)}", headers={"api-subscription-key": self.key},
                ) as ws:
                    self.stt = ws
                    self.log.n["stt_connections"] += 1
                    async for m in ws:
                        if m.type != aiohttp.WSMsgType.TEXT:
                            continue
                        e = json.loads(m.data)
                        failures = 0 if e.get("event") != "error" else failures
                        if e.get("event") == "error" and self.hints and "keyterm" in str(e).lower():
                            self.hints = False  # connects again without them
                            self.log.add("stt.keyterms_refused", raw=e)
                            break
                        if e.get("event") == "error" and e.get("is_fatal"):
                            bad_key = e.get("code") == "invalid_subscription_key"
                            await self.fail("Sarvam did not accept the API key. Check it in the .env file." if bad_key else f"Speech to text: {e.get('message')}", end=bad_key, raw=e)
                        else:
                            await self.heard(e)
            except aiohttp.WSServerHandshakeError as exc:
                if exc.status in (401, 402, 403):
                    await self.fail("Sarvam credits are finished." if exc.status == 402 else "Sarvam did not accept the API key. Check it in the .env file.", end=True, status=exc.status)
                    return
                self.log.add("stt.refused", status=exc.status)
                self.hints = self.hints and exc.status not in (400, 422)  # perhaps for the list of names: again without
            except (aiohttp.ClientError, OSError) as exc:
                self.log.add("stt.dropped", error=type(exc).__name__)
            self.stt = None
            failures += 1
            if failures > 5:
                await self.fail("Speech to text keeps failing. Check the internet connection and try again.", end=True)
                return
            if not self.over.is_set():
                await asyncio.sleep(min(0.3 * failures, 2))

    async def heard(self, e: dict) -> None:
        kind, text = e.get("event"), " ".join(str(e.get("text") or "").split())
        if kind != "transcript.partial":
            self.log.add("stt." + str(kind), **{k: v for k, v in e.items() if k != "event"})
        if kind == "vad.speech_start":
            self.quiet_since = time.monotonic() + 30  # talking: not silent
            await self.tell("status", status="hearing")
        elif kind == "vad.speech_end":
            self.speech_end = self.quiet_since = time.monotonic()
        elif kind == "transcript.partial" and text:
            await self.tell("partial", text=text)
            if self.opening or self.closing:
                return
            if self.speaking and len(text.split()) >= 2:
                await self.interrupt()
            elif self.task and not self.task.done() and not self.audio_started and self.holds < MAX_HOLDS:
                # They went on talking before she answered: what they said so far waits for the rest.
                await self.take_back()
        elif kind == "transcript.final":
            await self.tell("partial", text="")
            if text:
                await self.finished_saying(text, e.get("language"), e.get("language_confidence"))
            else:
                await self.tell("status", status="listening")
        elif kind == "session.end" and e.get("audio_duration_s"):
            self.log.add("stt.billed", seconds=e["audio_duration_s"])

    def follow_language(self, lang, sure, text: str) -> None:
        lang = str(lang or "").replace("or-IN", "od-IN")
        if self.fixed or self.pinned or lang not in LANGS or lang == self.lang:
            self.other = None if lang == self.lang else self.other
            return
        if lang == "en-IN":
            # Sarvam calls Hindi written in English letters English ("Aapko Hindi nahi aata kya?"): only real English counts.
            words = re.findall(r"[a-z']+", text.lower())
            if len(words) >= 3 and sum(w in form.ENGLISH for w in words) >= len(words) / 2:
                self.set_language(lang)
            return
        # One short word is often read in the wrong language: not enough to change the call's.
        if len(text.split()) >= 3 or float(sure or 0) >= 0.9 or self.other == lang:
            self.set_language(lang)
        else:
            self.other = lang

    def tongue(self) -> str:
        name = LANGS[self.lang][0]
        return name if self.lang == "en-IN" else f"{name}, written in {name} letters and never in English letters"

    def set_language(self, lang: str) -> None:
        self.log.add("language", was=self.lang, now=lang)
        self.lang, self.other = lang, None
        if lang not in self.languages:
            self.languages.append(lang)

    async def finished_saying(self, text: str, lang=None, sure=None) -> None:
        if self.opening or self.closing:
            self.log.add("said_over_fixed_words", text=text)
            return
        if self.speaking:
            # One word just after she began is not the answer to a question she has yet to ask.
            if FILLER.match(text) or (len(text.split()) == 1 and time.monotonic() - self.spoke_at < 2):
                self.log.add("filler", text=text)
                return
            await self.interrupt()
        elif self.task and not self.task.done():
            if self.holds >= MAX_HOLDS and self.snapshot and not self.audio_started:
                self.log.add("said_while_answering", text=text)
                return
            if self.audio_started:
                await self.stop_reply()
            else:
                await self.take_back()
        self.follow_language(lang, sure, text)
        self.quiet_since, self.silences = time.monotonic(), 0
        self.said = f"{self.said} {text}".strip()
        self.task = asyncio.create_task(self.guarded(self.reply_when_done(self.said)))

    async def reply_when_done(self, said: str) -> None:
        if form.unfinished(said):
            self.log.add("waiting_for_the_rest", said=said)
            await asyncio.sleep(MORE_SECS)
        await self.reply(said)

    async def stop_reply(self) -> None:
        task, self.task = self.task, None
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def take_back(self) -> None:
        """Undo a reply nobody has heard; its words (self.said) are joined to what comes next."""
        said = self.said
        await self.stop_reply()
        if self.snapshot:
            self.holds += 1
            self.state, self.current, self.history = self.snapshot
            self.snapshot = None
        self.said = said
        self.log.add("reply.taken_back", said=said)

    async def interrupt(self) -> None:
        self.log.n["interruptions"] += 1
        self.log.add("interrupted")
        self.state.not_heard(self.current)
        await self.stop_reply()
        self.speaking = False
        self.said = ""
        if self.history and self.history[-1][0] == "Agent":
            self.history[-1] = ("Agent", self.history[-1][1] + " - (the applicant spoke over this)")
        await self.tell("flush")

    # -- thinking ---------------------------------------------------------------------------
    async def model(self, said: str, notes: list[str], speak_only: str, turn: dict):
        """One LLM request; yields the text as it comes."""
        messages = [
            {"role": "system", "content": SPEAK if speak_only else SYSTEM},
            {"role": "user", "content": user_message(self.state, self.current, self.history, said, self.tongue(), notes, speak_only)},
        ]
        self.log.n["llm"] += 1
        began, first, out, usage = time.monotonic(), None, "", None
        try:
            async with self.http.post(
                f"{API}/v2/chat/completions", headers={"api-subscription-key": self.key},
                json={"model": LLM_MODEL, "messages": messages, "stream": True, "temperature": 0.2, "max_tokens": 900},
                timeout=aiohttp.ClientTimeout(total=40, sock_read=12),
            ) as r:
                if r.status != 200:
                    raise RuntimeError(f"LLM answered {r.status}: {(await r.text())[:300]}")
                async for raw in r.content:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:") or line == "data: [DONE]":
                        continue
                    chunk = json.loads(line[5:])
                    usage = chunk.get("usage") or usage
                    delta = ((chunk.get("choices") or [{}])[0].get("delta") or {}).get("content")
                    if delta:
                        if first is None:
                            first = time.monotonic()
                            turn.setdefault("t_token", first)
                        out += delta
                        yield delta
        finally:
            if usage:
                cached = int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
                tokens = (int(usage.get("prompt_tokens") or 0), cached, int(usage.get("completion_tokens") or 0))
            else:  # stopped half way: about four letters a token (fewer in Indian scripts)
                self.log.n["llm_cancelled"] += 1
                self.log.estimated = True
                tokens = (sum(len(m["content"]) for m in messages) // 4, 0, len(out) // 3)
            for k, v in zip(("prompt", "cached", "output"), tokens):
                self.log.use[k] += v
            self.log.add(
                "llm", turn=self.turn_no, messages=messages, output=out, prompt_tokens=tokens[0], cached_tokens=tokens[1], output_tokens=tokens[2],
                estimated=not usage, first_token_ms=round((first - began) * 1000) if first else None, total_ms=round((time.monotonic() - began) * 1000),
            )

    async def guarded(self, job) -> None:
        """A reply that fails is said once more in the plainest way, and the call goes on."""
        try:
            await job
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - any failure: the call must not go dead
            self.log.add("reply.failed", error=repr(exc)[:400])
            text = str(exc)
            if "402" in text or "403" in text:
                await self.fail("Sarvam refused the request (key or credits). Check the .env file and your Sarvam balance.", end=True, detail=text[:300])
                return
            await self.fail("One reply failed. Asking again.", detail=text[:300])
            self.said = ""
            if not self.audio_started:
                nxt = self.state.next_id()
                for words in (self.model("", ["Start with a very short apology for the delay."], nxt, {}), _once("Sorry, could you please say that again?")):
                    try:
                        await self.speak(words, {}, nxt)
                        break
                    except Exception as exc2:  # noqa: BLE001
                        self.log.add("retry.failed", error=repr(exc2)[:300])
                else:
                    self.opening = False
                    await self.fail("The voice service is not answering. Say something to try again, or end the call.")
            await self.tell("status", status="listening")

    async def reply(self, said: str, silent: bool = False) -> None:
        self.turn_no += 1
        now = time.monotonic()
        turn = {"turn": self.turn_no, "said": said, "asked": self.current, "language": self.lang, "t_end": self.speech_end, "t_final": now, "pause": self.pause}
        self.audio_started = False
        self.snapshot = (copy.deepcopy(self.state), self.current, list(self.history))
        await self.tell("status", status="thinking")
        if silent:
            nxt, notes = self.current, ["The applicant has said nothing for a while. Gently check they are there and ask again."]
            stream = self.model("(silence)", notes, nxt, turn)
        else:
            await self.tell("said", text=said, turn=self.turn_no)
            nxt, stream = await self.decide(said, turn)
            if nxt == self.current == "D1" and turn.get("act") in ("question", "repeat"):
                if stream is not None:
                    await stream.aclose()
                stream, silent = self.model(said, [
                    f"They have heard the declaration and want it explained. In two short, simple sentences: they are saying that they understood the questions, and that what they told is complete and true as far as they know. "
                    f"Change nothing in that meaning, then ask whether they agree. Its text: {form.TEXTS['D1']}"], "D1", turn), False
                turn["explained"] = True
        if not silent:
            self.history.append(("Applicant", said))
        await self.show_form()
        turn["t_checked"] = time.monotonic()
        if nxt == "END":
            self.closing = True
            stream = self.fixed_words("STOP" if self.state.ended else "END", said, turn)
        elif nxt == "D1" and not silent and not turn.get("explained"):
            # The declaration is read out word for word, never the model's version of it.
            if stream is not None:
                await stream.aclose()
            stream = self.fixed_words("D1", said, turn)
        await self.speak(stream, turn, nxt, record=not silent)
        if nxt == "END":
            self.reason = self.state.ended or "The examination was completed."
            try:
                await asyncio.wait_for(self.played.wait(), 40)
            except asyncio.TimeoutError:
                pass
            self.over.set()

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
                len(said.split()) >= 3 or LANGS[lang][0].lower() in said.lower()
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
            elif nxt == "R1":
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

    # -- speaking ---------------------------------------------------------------------------
    async def open_voice(self, model: str):
        self.spare_at = time.monotonic()
        return await self.http.ws_connect(
            f"{API.replace('http', 'ws', 1)}/text-to-speech/ws?{urlencode({'model': model, 'send_completion_event': 'true'})}",
            headers={"api-subscription-key": self.key},
        )

    async def keep_spare(self, model: str) -> None:
        """A voice connection opened ahead, so the next reply does not wait for one."""
        try:
            self.spare = (model, await self.open_voice(model))
        except (aiohttp.ClientError, OSError) as exc:
            self.log.add("tts.spare_failed", error=repr(exc)[:200])

    async def speak(self, stream, turn: dict, asks: str, record: bool = True) -> None:
        self.played.clear()
        stream = _no_json(stream)
        voice, reader, spoken, buf = None, None, "", ""
        try:
            async for delta in stream:
                buf += delta
                # Whole phrases: the voice sounds natural, and the first one is out early.
                cut = max((m.end() for m in re.finditer(r"[.?!।,;:](?=\s)|\n", buf)), default=0)
                if cut and (len(buf[:cut].strip()) >= 12):
                    piece, buf = _clean(buf[:cut], not spoken), buf[cut:]
                    if piece:
                        voice, reader = await self.say(piece, voice, reader, turn, asks)
                        spoken += piece + " "
                        await self.tell("agent", text=spoken.strip(), turn=self.turn_no)
            piece = _clean(buf, not spoken)
            if piece:
                voice, reader = await self.say(piece, voice, reader, turn, asks)
                spoken += piece
            if voice is None:
                raise RuntimeError("The model gave no words to say")
            await self.tell("agent", text=spoken.strip(), turn=self.turn_no, done=True)
            await voice.send_json({"type": "flush"})
            await asyncio.wait_for(reader, 30)
            await self.tell("audio_end", turn=self.turn_no)
        finally:
            if hasattr(stream, "aclose"):
                await stream.aclose()
            if reader and not reader.done():
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
            if voice is not None and not voice.closed:
                await voice.close()
            if spoken and self.audio_started:
                self.history.append(("Agent", spoken.strip()))
                self.finish_turn(turn, spoken.strip(), asks, record)

    async def say(self, piece: str, voice, reader, turn: dict, asks: str):
        if voice is None:
            lang = language_of(piece, self.lang)
            model, speaker = LANGS[lang][1]
            if self.spare and self.spare[0] == model and not self.spare[1].closed:
                voice = self.spare[1]
            else:
                voice = await self.open_voice(model)
            self.log.n["tts"] += 1
            self.spare = None
            self.jobs.append(asyncio.create_task(self.keep_spare(model)))
            turn["voice"] = model
            turn["t_text"] = time.monotonic()
            config = {"type": "config", "data": {
                "language_code": lang, "speaker": speaker, "output_audio_codec": "linear16", "speech_sample_rate": 24000,
                "min_buffer_size": 30, "max_chunk_length": 150,
            }}
            try:
                await voice.send_json(config)
            except (ConnectionError, aiohttp.ClientError):  # the spare had died unnoticed
                voice = await self.open_voice(model)
                await voice.send_json(config)
            reader = asyncio.create_task(self.play(voice, turn, asks))
        elif reader.done():
            await reader  # raises what went wrong
        await voice.send_json({"type": "text", "data": {"text": piece}})
        self.log.use[turn.get("voice", V4[0])] += len(piece)
        return voice, reader

    async def play(self, voice, turn: dict, asks: str) -> None:
        async for m in voice:
            if m.type != aiohttp.WSMsgType.TEXT:
                continue
            e = json.loads(m.data)
            if e.get("type") == "audio":
                audio = base64.b64decode(e["data"]["audio"])
                if audio[:4] == b"RIFF":
                    audio = audio[44:]
                if not self.audio_started:
                    self.audio_started = self.speaking = True
                    turn["t_audio"] = self.spoke_at = time.monotonic()
                    self.last = self.current if asks != self.current else self.last
                    self.current, self.said, self.snapshot, self.holds = asks, "", None, 0
                    self.state.asked(asks)
                    await self.set_pause(asks)
                    await self.tell("status", status="speaking")
                await self.browser.send_bytes(audio)
            elif e.get("type") == "event" and (e.get("data") or {}).get("event_type") == "final":
                return
            elif e.get("type") == "error":
                raise RuntimeError(f"Text to speech: {(e.get('data') or {}).get('message')}")
        raise RuntimeError("The voice connection closed early")

    async def set_pause(self, asks: str) -> None:
        item = self.state.item(asks)
        pause = LONG_PAUSE_MS if item and asks[0] != "Q" and asks != "A2" and LONG_ANSWER.search(item.text) else PAUSE_MS
        if self.stt is None or self.stt.closed:
            return
        self.pause = pause
        # "auto" settles on a language; set again each turn so that a caller may change it.
        await self.stt.send_json({"event": "config.update", "silence_duration_ms": pause, **({} if self.fixed else {"language_code": "auto"})})

    def finish_turn(self, turn: dict, spoken: str, asks: str, record: bool) -> None:
        if "t_final" not in turn:
            return
        ms = lambda a, b: round((turn[b] - turn[a]) * 1000) if a in turn and b in turn else None  # noqa: E731
        row = {
            "turn": turn["turn"], "asked": turn["asked"], "said": turn["said"], "next": asks, "spoken": spoken, "language": turn["language"],
            # From the moment they stopped talking: the pause that ends a turn is counted too.
            "reply_delay": ms("t_end", "t_audio") + turn["pause"] if record and turn["said"] and ms("t_end", "t_audio") is not None else None,
            "stt": ms("t_end", "t_final") if record else None, "llm_first_token": ms("t_final", "t_token"),
            "check": ms("t_final", "t_checked"), "tts_first_audio": ms("t_text", "t_audio"), "repeated": turn.get("repeated"),
        }
        self.log.turns.append(row)
        self.log.add("turn", **row, cost=self.log.cost())
        self.jobs.append(asyncio.create_task(self.tell("turn", delay=row["reply_delay"], cost=self.log.cost(), calls=self.log.n, turn=row["turn"])))

    # -- the call ---------------------------------------------------------------------------
    async def from_browser(self) -> None:
        async for m in self.browser:
            if m.type == aiohttp.WSMsgType.BINARY:
                if self.stt is not None and not self.stt.closed:
                    try:
                        await self.stt.send_bytes(m.data)
                        self.log.use["stt_seconds"] += len(m.data) / 32000
                    except (ConnectionError, aiohttp.ClientError):
                        pass
            elif m.type == aiohttp.WSMsgType.TEXT:
                e = json.loads(m.data)
                if e.get("t") == "end":
                    self.reason = "Ended with the End call button."
                    break
                if e.get("t") == "played" and e.get("turn") == self.turn_no:
                    self.speaking, self.quiet_since = False, time.monotonic()
                    self.opening = False
                    self.played.set()
                    await self.tell("status", status="listening")
                if e.get("t") == "typed" and str(e.get("text") or "").strip():
                    self.speech_end = time.monotonic() - self.pause / 1000
                    self.log.add("typed", text=e["text"][:1000])
                    text = " ".join(e["text"].split())[:1000]
                    await self.finished_saying(text, language_of(text, "en-IN"), 1)
        self.over.set()

    async def watch(self) -> None:
        """Every second: a caller gone quiet, and the spare voice connection kept open."""
        while True:
            await asyncio.sleep(1)
            if self.spare and time.monotonic() - self.spare_at > SPARE_SECS:
                # An idle one is closed at Sarvam's end after a while, and nothing tells us: a fresh one instead.
                (model, old), self.spare = self.spare, None
                self.jobs.append(asyncio.create_task(old.close()))
                await self.keep_spare(model)
            if self.speaking or (self.task and not self.task.done()) or time.monotonic() - self.quiet_since < (3 if self.said else SILENT_SECS):
                continue
            self.quiet_since = time.monotonic()
            if self.said:  # taken back, and nothing more came
                self.task = asyncio.create_task(self.guarded(self.reply(self.said)))
                continue
            self.silences += 1
            if self.silences > 2:
                self.reason = "The applicant stopped answering."
                self.over.set()
                return
            self.task = asyncio.create_task(self.guarded(self.reply("", silent=True)))

    async def run(self) -> None:
        self.log.add("call.start", language=self.lang, fixed=self.fixed, model=LLM_MODEL, prices=PRICE)
        await self.show_form()
        self.jobs += [asyncio.create_task(j) for j in (self.listen(), self.from_browser(), self.watch())]
        self.turn_no = 1
        ready = self.words(form.TEXTS["A2"])
        opening = _once(ready) if ready else self.model(
            "", [f"The call begins. Say this in {LANGS[self.lang][0]}, all of it and nothing else: {form.TEXTS['A2']}"], "A2", {})
        self.task = asyncio.create_task(self.guarded(self.speak(opening, {}, "A2")))
        await self.over.wait()
        await self.tell("status", status="ended")
        await self.stop_reply()
        stt = self.stt
        if stt is not None and not stt.closed:
            try:
                await stt.send_json({"event": "end"})
                await asyncio.sleep(0.5)
            except (ConnectionError, aiohttp.ClientError):
                pass
        for j in self.jobs:
            j.cancel()
        await asyncio.gather(*self.jobs, return_exceptions=True)
        if self.spare and not self.spare[1].closed:
            await self.spare[1].close()
        summary, report = self.log.close(self.state, self.reason, self.languages)
        await self.tell("ended", reason=self.reason, summary=summary, report=report, folder=str(self.log.dir))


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


STARTED = time.time()
LIVE: set = set()  # calls going on
RESTART = 3  # the exit code that makes "Start Tele-MER.bat" start it again


async def reload_when_changed() -> None:
    """New code is never left waiting behind an old window: between calls, a changed file restarts the server."""
    def files():  # listed each time: switching a git branch takes files away and brings others
        found = [HERE / f for f in ("server.py", "form.py", "medicines.py", "medicines.json", "prompts.py", "script.txt")] + sorted((HERE / "languages").glob("*.json"))
        return [(f.name, f.stat().st_mtime) for f in found]

    was = files()
    while True:
        await asyncio.sleep(2)
        try:
            changed = files() != was
        except OSError:
            continue  # being replaced at this moment
        if not LIVE and changed:
            print("The code has changed: starting again.")
            await asyncio.sleep(1)
            os._exit(RESTART)


async def page(_request):
    return web.FileResponse(PAGE, headers={"Cache-Control": "no-store"})


async def ready(_request):
    return web.json_response({"version": f"{STARTED}-{PAGE.stat().st_mtime}", "key": bool(api_key()), "env": str(ROOT / ".env"), "languages": {k: v[0] for k, v in LANGS.items()}})


async def call(request):
    # Only this page may start a call: another website open in the browser must not spend the key.
    origin = urlparse(request.headers.get("Origin", ""))
    if origin.netloc != request.host:
        raise web.HTTPForbidden()
    browser = web.WebSocketResponse(heartbeat=20, max_msg_size=1 << 20)
    await browser.prepare(request)
    key = api_key()
    if not key:
        await browser.send_json({"t": "error", "text": f"Add SARVAM_API_KEY to {ROOT / '.env'} first."})
        await browser.close()
        return browser
    LIVE.add(browser)
    try:
        async with aiohttp.ClientSession() as http:
            await Call(browser, http, key, request.query.get("language", "")).run()
    finally:
        LIVE.discard(browser)
    await browser.close()
    return browser


def app():
    a = web.Application()
    a.add_routes([web.get("/", page), web.get("/ready", ready), web.get("/favicon.ico", lambda _r: web.Response(status=204)), web.get("/call", call)])
    return a


if __name__ == "__main__":
    print(f"Open http://localhost:{PORT} in Chrome or Edge.  Press Ctrl+C to stop.")
    if not api_key():
        print(f"No key yet: add SARVAM_API_KEY to {ROOT / '.env'}")
    server = app()

    async def watch_files(_app):
        task = asyncio.create_task(reload_when_changed())
        yield
        task.cancel()

    server.cleanup_ctx.append(watch_files)
    try:
        web.run_app(server, host="127.0.0.1", port=PORT, print=None)
    except OSError:
        print("It is already running in another window. Use that one, or close it first.")
        raise SystemExit(4)
