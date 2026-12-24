"""Tele-MER voice agent in the browser. Run:  python backend/server.py   then open http://localhost:8771

Browser mic -> Sarvam speech-to-text -> Sarvam LLM -> Sarvam text-to-speech -> browser. The model reads a reply and
says what it would ask next; form.py checks that before a word is spoken.
"""
import asyncio
import base64
import copy
import json
import os
import time
from urllib.parse import urlencode, urlparse

import aiohttp
from yarl import URL
from aiohttp import web

import form
from brain import API, FILLER, LANGS, LLM_MODEL, MAX_HOLDS, MORE_SECS, PACE, PAUSE_MS, SILENT_SECS, V4, VOICE_AT, Brain, _once, language_of, phrases
from call_log import PRICE, ROOT, Log, api_key
import prism
from flow_brain import FlowBrain
from flow_checks import gemini_key, gemini_medicine
from reload import LIVE, STARTED, reload_when_changed

PAGE = ROOT / "frontend" / "index.html"
PORT = 8771
SPARE_SECS = 25


#: The model that reads the replies and words the questions. TELEMER_LLM=gemini gives that job to Gemini; hearing and speaking stay with Sarvam.
GEMINI_CHAT = os.getenv("GEMINI_CHAT_URL", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions")  # another address only in tests
GEMINI_LLM = "gemini-3.6-flash"
#: Rupees a token: $0.75, $0.075 (cached) and $3.75 a million tokens (Google's price page, 23 Dec 2026, valid to 31 Dec 2026), at about Rs 90 a dollar.
GEMINI_PRICE = {"llm_in": 67.5 / 1e6, "llm_cached": 6.75 / 1e6, "llm_out": 337.5 / 1e6}


def llm_name() -> str:
    """The model in use. Read at each request, so no restart is needed; without a Gemini key it stays Sarvam."""
    return GEMINI_LLM if os.getenv("TELEMER_LLM", "").lower() == "gemini" and gemini_key() else LLM_MODEL


#: An idle connection to the model is kept this long (seconds). aiohttp drops one after 15, and a turn of a call is longer than that:
#: every reply then began by connecting again (50 to 240 ms, measured 24 Dec 2026). Sarvam and Google both keep one open for 45 s at least.
KEEP_OPEN = 300


async def warm(http: aiohttp.ClientSession, key: str) -> None:
    """Connects to the model while the greeting is spoken, so the first reply does not wait for that either. Nothing is asked of it."""
    try:
        async with http.get(URL(llm_request(key, [], 0, 1)[0]).origin(), timeout=aiohttp.ClientTimeout(total=5)) as r:
            await r.read()
    except (aiohttp.ClientError, asyncio.TimeoutError):
        pass  # the first reply connects, as before


def llm_request(sarvam_key: str, messages: list[dict], temperature: float, max_tokens: int) -> tuple[str, dict, dict]:
    """Where one streaming chat request goes: its address, headers and body. Both services answer in the same form."""
    body = {"model": llm_name(), "messages": messages, "stream": True, "temperature": temperature, "max_tokens": max_tokens}
    if body["model"] == GEMINI_LLM:
        # It cannot be told not to think: "minimal" is the least, and the quickest. The token counts come only when asked for.
        return GEMINI_CHAT, {"Authorization": f"Bearer {gemini_key()}"}, {**body, "reasoning_effort": "minimal", "stream_options": {"include_usage": True}}
    return f"{API}/v2/chat/completions", {"api-subscription-key": sarvam_key}, body


class Call(Brain):
    def __init__(self, browser: web.WebSocketResponse, http: aiohttp.ClientSession, key: str, language: str):
        self.browser, self.http, self.key = browser, http, key
        super().__init__(language, Log())
        self.stt = None
        self.spare: tuple[str, aiohttp.ClientWebSocketResponse] | None = None
        self.task: asyncio.Task | None = None  # the reply being made
        self.jobs: list[asyncio.Task] = []
        self.audio_started = self.speaking = False
        self.opening = True  # the disclaimer is heard to its end: nobody can talk over it
        self.closing = False  # nor over the last words
        self.said = ""  # what the reply being made answers
        self.snapshot = None
        self.hints = True  # the names of medicines, for speech to text
        self.speech_end = self.quiet_since = self.spoke_at = time.monotonic()
        self.speak_from = 0.0  # she says nothing before this: the wait for more words, which runs beside the request (reply_when_done)
        self.silences = self.turn_no = self.holds = 0
        self.played, self.over = asyncio.Event(), asyncio.Event()
        self.uttered: tuple[str, str, bool] | None = None  # what was last spoken: (its words, the question it asks, whether all of them had come)
        self.cut: tuple[str, str, bool] | None = None  # the same, for words that were stopped because somebody seemed to speak
        self.resumes = 0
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
                "mode": "codemix", "encoding": "linear16", "sample_rate": 16000, "threshold": VOICE_AT, "min_speech_duration_ms": 300, "silence_duration_ms": PAUSE_MS,
            }
            if self.hints and self.listen_for():
                q["keyterms"] = json.dumps(self.listen_for())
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
                await self.finished_saying(text, e.get("language"))
            elif self.cut and self.cut[2] and not self.speaking and not self.said and not (self.task and not self.task.done()) and self.resumes < 2:
                await self.resume()  # a sound stopped her, and it held no words: she says it again
            else:
                await self.tell("status", status="listening")
        elif kind == "session.end" and e.get("audio_duration_s"):
            self.log.add("stt.billed", seconds=e["audio_duration_s"])

    async def resume(self) -> None:
        """Says once more what was cut off by a sound without words. Twice at most for one reply: a noisy room must not keep her repeating herself."""
        (text, asks, _), self.cut = self.cut, None
        self.resumes += 1
        self.log.add("resumed", asks=asks, chars=len(text))
        self.task = asyncio.create_task(self.guarded(self.speak(_once(text), {}, asks, record=False)))

    async def finished_saying(self, text: str, lang=None, typed: bool = False) -> None:
        if self.opening or self.closing:
            self.log.add("said_over_fixed_words", text=text)
            return
        if not (self.speaking and (FILLER.match(text) or (len(text.split()) == 1 and time.monotonic() - self.spoke_at < 2))):
            self.cut, self.resumes = None, 0  # they said something: nothing is said again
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
        self.follow_language(lang, text)
        self.quiet_since, self.silences = time.monotonic(), 0
        self.said = f"{self.said} {text}".strip()
        self.task = asyncio.create_task(self.guarded(self.reply(self.said) if typed else self.reply_when_done(self.said)))

    async def reply_when_done(self, said: str) -> None:
        wait = self.wait_after(said)
        if wait >= MORE_SECS:  # they stopped in the middle of a sentence: more is coming, nothing is asked yet
            await asyncio.sleep(wait)
            wait = 0
        # The short wait for more words runs beside the request, not before it: she is silent as long, and answers that much sooner.
        # If they do go on, the reply is taken back as before (heard: take_back), at the price of one request.
        self.speak_from = time.monotonic() + wait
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
            if time.monotonic() < self.speak_from:
                self.turn_no -= 1  # still inside the wait for more words: as if nothing had been asked yet, and no hold is used up
            else:
                self.holds += 1
            self.state, self.current, self.history = self.snapshot
            self.snapshot = None
        self.said = said
        self.log.add("reply.taken_back", said=said)

    async def interrupt(self) -> None:
        self.log.n["interruptions"] += 1
        self.log.add("interrupted")
        await self.stop_reply()
        self.speaking = False
        self.said = ""
        self.cut = self.uttered
        self.spoken_over()
        await self.tell("flush")

    # -- thinking ---------------------------------------------------------------------------
    async def model(self, said: str, notes: list[str], speak_only: str, turn: dict):
        """One LLM request; yields the text as it comes."""
        messages = self.messages(said, notes, speak_only)
        self.log.n["llm"] += 1
        began, first, out, usage = time.monotonic(), None, "", None
        try:
            url, headers, body = llm_request(self.key, messages, 0.2, 900)
            async with self.http.post(url, headers=headers, json=body, timeout=aiohttp.ClientTimeout(total=40, sock_read=12)) as r:
                if r.status != 200:
                    raise RuntimeError(f"LLM answered {r.status}: {(await r.text()).replace(gemini_key() or '(none)', '(key)')[:300]}")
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
            self.log.llm(self.turn_no, messages, out, usage and (int(usage.get("prompt_tokens") or 0), int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0), int(usage.get("completion_tokens") or 0)), began, first)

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
        turn = {"turn": self.turn_no, "said": said, "asked": self.current, "language": self.lang, "t_end": self.speech_end, "t_final": now, "pause": PAUSE_MS}
        self.audio_started = False
        self.snapshot = (copy.deepcopy(self.state), self.current, list(self.history))
        await self.tell("status", status="thinking")
        if not silent:
            await self.tell("said", text=said, turn=self.turn_no)
        nxt, stream = await self.plan(said, turn, silent)
        turn["t_checked"] = time.monotonic()
        if self.speak_from > time.monotonic():
            await asyncio.sleep(self.speak_from - time.monotonic())
        await self.show_form()
        self.closing = nxt == "END"
        await self.speak(stream, turn, nxt, record=not silent)
        if nxt == "END":
            self.reason = self.state.ended or "The examination was completed."
            try:
                await asyncio.wait_for(self.played.wait(), 40)
            except asyncio.TimeoutError:
                pass
            self.over.set()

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
        pieces, voice, reader, spoken, whole = phrases(stream), None, None, "", False
        try:
            async for piece in pieces:
                voice, reader = await self.say(piece, voice, reader, turn, asks)
                spoken += piece + " "
                await self.tell("agent", text=spoken.strip(), turn=self.turn_no)
            whole = True
            if voice is None:
                raise RuntimeError("The model gave no words to say")
            await self.tell("agent", text=spoken.strip(), turn=self.turn_no, done=True)
            await voice.send_json({"type": "flush"})
            await asyncio.wait_for(reader, 30)
            await self.tell("audio_end", turn=self.turn_no)
        finally:
            await pieces.aclose()
            if reader and not reader.done():
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
            if voice is not None and not voice.closed:
                await voice.close()
            if spoken and self.audio_started:
                self.uttered = (spoken.strip(), asks, whole)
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
                "min_buffer_size": 30, "max_chunk_length": 150, "pace": PACE,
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
                    self.said, self.snapshot, self.holds = "", None, 0
                    self.heard_out(asks)
                    await self.set_hearing()
                    await self.tell("status", status="speaking")
                await self.browser.send_bytes(audio)
            elif e.get("type") == "event" and (e.get("data") or {}).get("event_type") == "final":
                return
            elif e.get("type") == "error":
                raise RuntimeError(f"Text to speech: {(e.get('data') or {}).get('message')}")
        raise RuntimeError("The voice connection closed early")

    async def set_hearing(self) -> None:
        if self.stt is None or self.stt.closed:
            return
        # "auto" settles on a language; set again each turn so that a caller may change it.
        await self.stt.send_json({"event": "config.update", **({"keyterms": self.listen_for()} if self.hints else {}), **({} if self.fixed else {"language_code": "auto"})})

    def finish_turn(self, turn: dict, spoken: str, asks: str, record: bool) -> None:
        row = self.log.turn(turn, spoken, asks, record)
        if row:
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
                    if self.speaking:
                        self.heard_whole()  # nobody spoke over it
                    self.speaking, self.quiet_since = False, time.monotonic()
                    self.opening = False
                    self.played.set()
                    await self.tell("status", status="listening")
                if e.get("t") == "typed" and str(e.get("text") or "").strip():
                    self.speech_end = time.monotonic() - PAUSE_MS / 1000
                    self.log.add("typed", text=e["text"][:1000])
                    text = " ".join(e["text"].split())[:1000]
                    await self.finished_saying(text, language_of(text, "en-IN"), True)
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
            if not self.said and time.monotonic() < getattr(self, "patient_until", 0):
                continue  # "let me recall": they are given the time they asked for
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
        if llm_name() != LLM_MODEL:
            self.log.price = {**PRICE, **GEMINI_PRICE}
        self.log.add("call.start", language=self.lang, fixed=self.fixed, model=llm_name(), prices=self.log.price)
        await self.show_form()
        self.jobs += [asyncio.create_task(j) for j in (self.listen(), self.from_browser(), self.watch())]
        self.turn_no = 1
        self.task = asyncio.create_task(self.guarded(self.speak(self.opening_words(), {}, "A2")))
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
        if isinstance(self, FlowBrain):
            await self.finish()  # the records still being written
        summary, report = self.log.close(self.state, self.reason, self.languages)
        write_transcript(self.log.dir, self.history)
        await self.tell("ended", reason=self.reason, summary=summary, report=report, folder=str(self.log.dir))



class FlowCall(Call, FlowBrain):
    """The same call on the JSON script: flow.py and flow_brain.py in place of form.py and brain.py. Chosen with TELEMER_FLOW=json."""

    def can_look_up(self) -> bool:
        return bool(gemini_key())

    async def look_up(self, name: str) -> dict | None:
        """A medicine that is on no list: Gemini is asked. Only the name is sent."""
        return await gemini_medicine(self.http, gemini_key(), name)

    async def decision(self, state, questions: dict, secs: float) -> tuple[dict, int]:
        """A second opinion from Sarvam's decision model (prism.py). Only with TELEMER_PRISM set."""
        return await prism.decide(self.http, self.key, state, questions, secs)

    async def say_now(self, text: str) -> None:
        """"Let me check this medicine.": spoken at once, while Gemini is asked. The question on the table stays the same, and is not counted as asked again."""
        asked, voice, reader = self.state.asks.get(self.current, 0), None, None
        try:
            voice, reader = await self.say(text, None, None, {}, self.current)
            await voice.send_json({"type": "flush"})
            await asyncio.wait_for(reader, 15)
        finally:
            if reader and not reader.done():
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
            if voice is not None and not voice.closed:
                await voice.close()
            self.state.asks[self.current] = asked
            if self.audio_started:
                self.history.append(("Agent", text))
                await self.tell("agent", text=text, turn=self.turn_no)
            self.audio_started = False  # the reply itself is still to come: its first sound settles what was asked

    async def record(self, messages: list[dict]) -> str:
        """One whole answer from the model, for the recorder: beside the call, and counted in its cost."""
        self.log.n["llm"] += 1
        began, first, out, usage = time.monotonic(), None, "", None
        try:
            url, headers, body = llm_request(self.key, messages, 0, 700)
            async with self.http.post(url, headers=headers, json=body, timeout=aiohttp.ClientTimeout(total=20, sock_read=10)) as r:
                if r.status != 200:
                    raise RuntimeError(f"LLM answered {r.status}: {(await r.text()).replace(gemini_key() or '(none)', '(key)')[:300]}")
                async for raw in r.content:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:") or line == "data: [DONE]":
                        continue
                    chunk = json.loads(line[5:])
                    usage = chunk.get("usage") or usage
                    delta = ((chunk.get("choices") or [{}])[0].get("delta") or {}).get("content")
                    if delta:
                        first = first or time.monotonic()
                        out += delta
        finally:
            self.log.llm(self.turn_no, messages, out, usage and (int(usage.get("prompt_tokens") or 0), int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0), int(usage.get("completion_tokens") or 0)), began, first)
        return out


def write_transcript(folder, history: list[tuple[str, str]]) -> None:
    """transcript.txt beside the report: who said what, with the time from the start of the call at which each reply was answered."""
    lines = ["[mm:ss] is the time from the start of the call at which the agent answered.", ""]
    if history and history[0][0] == "Agent":
        lines.append(f"[00:00] Agent: {history[0][1]}")
    try:
        for raw in (folder / "log.jsonl").read_text(encoding="utf-8").splitlines():
            e = json.loads(raw)
            if e.get("event") == "turn":
                at = f"[{int(e['at'] // 60):02}:{int(e['at'] % 60):02}]"
                lines += [f"{at} Applicant: {e['said'] or '(silence)'}", f"{at} Agent: {e['spoken']}"]
        (folder / "transcript.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    except (OSError, ValueError, KeyError):
        pass  # the log itself is still there


def call_kind():
    """Which script a call runs on. Read at each call, so no restart is needed to change it."""
    return FlowCall if os.getenv("TELEMER_FLOW", "").lower() == "json" else Call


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
        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(keepalive_timeout=KEEP_OPEN)) as http:
            warming = asyncio.create_task(warm(http, key))  # noqa: F841  kept, so that it is not dropped half way
            await call_kind()(browser, http, key, request.query.get("language", "")).run()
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
    print("Calls run on " + ("telemer_script.json (TELEMER_FLOW=json)." if call_kind() is FlowCall else "script.txt. For the JSON script, start with TELEMER_FLOW=json."))
    print(f"The model that reads the replies: {llm_name()}." + (" TELEMER_LLM=gemini is set, but GEMINI_API_KEY is missing: staying on Sarvam." if os.getenv("TELEMER_LLM", "").lower() == "gemini" and llm_name() == LLM_MODEL else ""))
    print({"": "The decision model (Sarvam Prism) is off. TELEMER_PRISM=on reads each reply a second time; TELEMER_PRISM=all also checks the words before they are spoken.",
           "on": f"The decision model (Sarvam Prism) reads each reply a second time. At most Rs {prism.CALL_RUPEES:g} and {prism.CALL_REQUESTS} requests a call.",
           "all": f"The decision model (Sarvam Prism) reads each reply a second time and checks the words before they are spoken. At most Rs {prism.CALL_RUPEES:g} and {prism.CALL_REQUESTS} requests a call."}[prism.mode()])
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
