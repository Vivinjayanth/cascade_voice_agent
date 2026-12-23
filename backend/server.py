"""Tele-MER voice agent in the browser. Run:  python backend/server.py   then open http://localhost:8771

Browser mic -> Sarvam speech-to-text -> Sarvam LLM -> Sarvam text-to-speech -> browser. The model reads a reply and
says what it would ask next; form.py checks that before a word is spoken.
"""
import asyncio
import base64
import copy
import json
import time
from urllib.parse import urlencode, urlparse

import aiohttp
from aiohttp import web

import form
import medicines
from brain import API, FILLER, LANGS, LLM_MODEL, MAX_HOLDS, MORE_SECS, PAUSE_MS, SILENT_SECS, V4, VOICE_AT, Brain, _once, language_of, phrases
from call_log import PRICE, ROOT, Log, api_key
from reload import LIVE, STARTED, reload_when_changed

PAGE = ROOT / "frontend" / "index.html"
PORT = 8771
SPARE_SECS = 25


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
        await self.stop_reply()
        self.speaking = False
        self.said = ""
        self.spoken_over()
        await self.tell("flush")

    # -- thinking ---------------------------------------------------------------------------
    async def model(self, said: str, notes: list[str], speak_only: str, turn: dict):
        """One LLM request; yields the text as it comes."""
        messages = self.messages(said, notes, speak_only)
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
        turn = {"turn": self.turn_no, "said": said, "asked": self.current, "language": self.lang, "t_end": self.speech_end, "t_final": now, "pause": self.pause}
        self.audio_started = False
        self.snapshot = (copy.deepcopy(self.state), self.current, list(self.history))
        await self.tell("status", status="thinking")
        if not silent:
            await self.tell("said", text=said, turn=self.turn_no)
        nxt, stream = await self.plan(said, turn, silent)
        await self.show_form()
        turn["t_checked"] = time.monotonic()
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
        pieces, voice, reader, spoken = phrases(stream), None, None, ""
        try:
            async for piece in pieces:
                voice, reader = await self.say(piece, voice, reader, turn, asks)
                spoken += piece + " "
                await self.tell("agent", text=spoken.strip(), turn=self.turn_no)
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
                    self.said, self.snapshot, self.holds = "", None, 0
                    self.heard_out(asks)
                    await self.set_pause()
                    await self.tell("status", status="speaking")
                await self.browser.send_bytes(audio)
            elif e.get("type") == "event" and (e.get("data") or {}).get("event_type") == "final":
                return
            elif e.get("type") == "error":
                raise RuntimeError(f"Text to speech: {(e.get('data') or {}).get('message')}")
        raise RuntimeError("The voice connection closed early")

    async def set_pause(self) -> None:
        pause = self.pause_after()
        if self.stt is None or self.stt.closed:
            return
        self.pause = pause
        # "auto" settles on a language; set again each turn so that a caller may change it.
        await self.stt.send_json({"event": "config.update", "silence_duration_ms": pause, **({} if self.fixed else {"language_code": "auto"})})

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
        summary, report = self.log.close(self.state, self.reason, self.languages)
        await self.tell("ended", reason=self.reason, summary=summary, report=report, folder=str(self.log.dir))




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
