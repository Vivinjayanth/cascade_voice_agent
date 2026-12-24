"""Tele-MER voice agent on Pipecat, the common framework for voice agents. Run:  python backend/agent.py   then open http://localhost:8772

  microphone -WebRTC-> Sarvam speech to text -> turns -> Examiner (Sarvam LLM + form.py) -> Sarvam text to speech -WebRTC-> speaker

Pipecat carries the sound and settles who speaks. brain.py and form.py decide what is asked: the same ones server.py uses.
Settings follow Sarvam's production guide for Pipecat (docs.sarvam.ai/api/integration/pipecat-production-guide).
"""
import asyncio
import copy
import json
import os
import sys
import time
from contextlib import asynccontextmanager
from urllib.parse import urlparse

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from loguru import logger
from pipecat.frames.frames import (
    BotStartedSpeakingFrame, BotStoppedSpeakingFrame, EndFrame, ErrorFrame, InterruptionFrame, LLMMessagesAppendFrame, LLMRunFrame, LLMTextFrame,
    MetricsFrame, ProposedUserStartedSpeakingFrame, ProposedUserStoppedSpeakingFrame, TranscriptionFrame, TTSUpdateSettingsFrame,
)
from pipecat.metrics.metrics import STTUsageMetricsData, TTSUsageMetricsData
from pipecat.observers.base_observer import BaseObserver
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker, ProcessorUnusablePolicy
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair, LLMUserAggregatorParams
from pipecat.processors.frame_processor import FrameDirection
from pipecat.processors.frameworks.rtvi import RTVIObserverParams, RTVIServerMessageFrame
from pipecat.services.sarvam.llm import SarvamLLMService
from pipecat.services.sarvam.stt import SarvamRealtimeSTTService
from pipecat.services.sarvam.tts import SarvamTTSService
from pipecat.services.tts_service import TextAggregationMode
from pipecat.transports.base_transport import TransportParams
from pipecat.transports.smallwebrtc.connection import IceServer
from pipecat.transports.smallwebrtc.request_handler import SmallWebRTCPatchRequest, SmallWebRTCRequest, SmallWebRTCRequestHandler
from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport
from pipecat.turns.user_mute import BaseUserMuteStrategy
from pipecat.turns.user_start import MinWordsUserTurnStartStrategy
from pipecat.turns.user_stop import ExternalUserTurnStopStrategy
from pipecat.turns.user_turn_strategies import UserTurnStrategies
from pipecat.workers.runner import WorkerRunner

from brain import API, FILLER, LANGS, LLM_MODEL, MAX_HOLDS, PACE, PAUSE_MS, SILENT_SECS, VOICE_AT, Brain, _once, language_of, phrases
from call_log import PRICE, ROOT, Log, api_key
from reload import LIVE, STARTED, reload_when_changed

PAGE = ROOT / "frontend" / "index.html"
PORT = 8772
WS = API.replace("http", "ws", 1)
#: STUN/TURN servers, needed once the page is opened from another network: [{"urls": "turn:...", "username": "...", "credential": "..."}]
ICE = json.loads(os.getenv("ICE_SERVERS", "[]"))


class Examiner(SarvamLLMService):
    """Stands where the language model stands in a Pipecat pipeline. The model's reading of a reply goes through form.py before a word is spoken."""

    def __init__(self, brain: Brain, key: str):
        super().__init__(
            api_key=key, base_url=f"{API}/v2", retry_on_timeout=True, retry_timeout_secs=6,
            settings=self.Settings(model=LLM_MODEL, temperature=0.2, max_tokens=900),
        )
        self.brain, self.log = brain, brain.log
        brain.model = self.model
        self.tts = self.stt = self.worker = None  # set in run()
        self.opening, self.closing = True, False  # the disclaimer and the last words: nobody can talk over them
        self.speaking = self.over = self.done = False
        self.read = self.turn_no = self.holds = self.silences = 0
        self.saved = None  # the form as it was before a reply that nobody has heard yet
        self.said = self.asks = self.spoken = ""
        self.turn: dict = {}
        self.heard = None  # the language they spoke, the words
        self.talking = False  # a voice is heard now, or was and its words are still to come
        self.unheard = False  # just now: she says so
        self.lost = 0  # times in a row that they spoke and no words came
        self.speech_end = self.spoke_at = time.monotonic()

    @property
    def muted(self) -> bool:
        # People talking nearby must not keep her silent: after two starts she is allowed to finish thinking.
        return self.opening or self.closing or (self.saved is not None and self.holds >= MAX_HOLDS)

    async def tell(self, t: str, **data) -> None:
        await self.push_frame(RTVIServerMessageFrame(data={"t": t, **data}))

    # -- who is speaking --------------------------------------------------------------------
    async def process_frame(self, frame, direction):
        if isinstance(frame, BotStartedSpeakingFrame):
            self.speaking = True
            if self.saved is not None:
                await self.out_loud()
        elif isinstance(frame, BotStoppedSpeakingFrame):
            self.speaking = False
            if self.done:
                self.opening = False
                await self.end_turn()
                if self.closing:
                    await self.finish(self.brain.state.ended or "The examination was completed.")
        elif isinstance(frame, InterruptionFrame) and self.speaking:
            self.speaking = False
            self.log.n["interruptions"] += 1
            self.log.add("interrupted")
            self.brain.spoken_over()
            await self.end_turn()
            await self.tell("flush")
        await super().process_frame(frame, direction)

    async def out_loud(self) -> None:
        """The first sound of a reply: only now does it count, and what they say next answers it."""
        self.turn["t_audio"] = self.spoke_at = time.monotonic()
        self.saved, self.said, self.holds = None, "", 0
        self.brain.heard_out(self.asks)
        self.brain.history.append(("Agent", self.spoken.strip()))
        # Sarvam settles on a language; asked again each turn so that a caller may change it.
        await self.stt.update_config(keyterms=self.brain.listen_for(), **({} if self.brain.fixed else {"language_code": "auto"}))

    async def end_turn(self) -> None:
        if self.over:
            return
        turn, self.turn = self.turn, {}
        row = self.log.turn(turn, self.spoken.strip(), self.asks, not turn.get("silent")) if "t_audio" in turn else None
        if row:
            await self.tell("turn", delay=row["reply_delay"], cost=self.log.cost(), calls=self.log.n, turn=row["turn"])

    # -- the reply --------------------------------------------------------------------------
    async def model(self, said: str, notes: list[str], speak_only: str, turn: dict):
        """One request to the language model; yields the text as it comes."""
        messages = self.brain.messages(said, notes, speak_only)
        self.log.n["llm"] += 1
        began, first, out, usage, chunks = time.monotonic(), None, "", None, None
        await self.start_ttfb_metrics()
        try:
            self._settings.system_instruction = messages[0]["content"]
            chunks = await self.get_chat_completions(LLMContext(messages[1:]))
            async for chunk in chunks:
                usage = chunk.usage or usage
                delta = chunk.choices[0].delta.content if chunk.choices and chunk.choices[0].delta else None
                if delta:
                    if first is None:
                        first = time.monotonic()
                        turn.setdefault("t_token", first)
                        await self.stop_ttfb_metrics()
                    out += delta
                    yield delta
        finally:
            if chunks is not None:
                await chunks.close()
            u = None
            if usage:
                usage.total_tokens = usage.total_tokens or usage.prompt_tokens + usage.completion_tokens
                u = self._token_usage(usage)
                await self.start_llm_usage_metrics(u)
            self.log.llm(self.turn_no, messages, out, u and (u.prompt_tokens, u.cache_read_input_tokens or 0, u.completion_tokens), began, first)

    async def _process_context(self, context: LLMContext):
        """Pipecat calls this when it is her turn. An interruption cancels it."""
        if self.over:
            return
        texts = [str(m.get("content") or "") for m in context.get_messages() if m.get("role") == "user"]
        new, self.read = " ".join(texts[self.read:]).strip(), len(texts)
        brain = self.brain
        if self.saved is not None:  # nobody heard the last reply: undone, and its words are answered together with these
            brain.state, brain.current, brain.history = self.saved
            self.holds += 1
            new = f"{self.said} {new}".strip()
            self.log.add("reply.taken_back", said=new)
        first, silent = not self.turn_no, bool(self.turn_no) and not new
        lost = silent and self.lost > 0 and self.unheard
        self.unheard = False
        if new:
            self.silences = self.lost = 0
            if self.heard:
                brain.follow_language(*self.heard)
                self.heard = None
        elif silent and not lost:
            self.silences += 1
            if self.silences > 2:
                await self.finish("The applicant stopped answering.")
                return
        self.turn_no += 1
        self.said, self.done, self.spoken = new, False, ""
        self.saved = (copy.deepcopy(brain.state), brain.current, list(brain.history))
        self.turn = {"turn": self.turn_no, "said": new, "asked": brain.current, "language": brain.lang, "t_end": self.speech_end, "t_final": time.monotonic(), "pause": PAUSE_MS, "silent": silent}
        try:
            async with asyncio.timeout(40):
                if first:
                    self.turn = {}
                    await self.show_form()
                    await self.say(brain.opening_words(), "A2")
                    return
                await self.tell("status", status="thinking")
                if new:
                    await self.tell("said", text=new, turn=self.turn_no)
                asks, words = await brain.plan(new, self.turn, silent, lost)
                self.closing = asks == "END"
                await self.show_form()
                self.turn["t_checked"] = time.monotonic()
                await self.say(words, asks)
        except Exception as exc:  # noqa: BLE001 - any failure: the call must not go dead
            await self.failed(exc)

    async def say(self, words, asks: str) -> None:
        self.asks = asks
        pieces = phrases(words)
        try:
            async for piece in pieces:
                await self.use_voice(language_of(piece, self.brain.lang))
                if not self.spoken:
                    # They went on before she began: what they say belongs to the same answer. Words cancel this reply; a cough does not.
                    until = time.monotonic() + 5
                    while self.talking and not self.muted and time.monotonic() < until:
                        await asyncio.sleep(0.05)
                    self.log.n["tts"] += 1
                    self.turn["t_text"] = time.monotonic()
                self.spoken += piece + " "
                await self.push_frame(LLMTextFrame(piece + " "))
                if self.saved is None:
                    self.brain.history[-1] = ("Agent", self.spoken.strip())
                await self.tell("agent", text=self.spoken.strip(), turn=self.turn_no)
        finally:
            await pieces.aclose()
        if not self.spoken:
            raise RuntimeError("The model gave no words to say")
        self.done = True

    async def use_voice(self, lang: str) -> None:
        model, voice = LANGS[lang][1]
        now = self.tts._settings
        if (now.model, now.voice, now.language) != (model, voice, lang):
            await self.push_frame(TTSUpdateSettingsFrame(delta=SarvamTTSService.Settings(model=model, voice=voice, language=lang)))

    async def failed(self, exc: Exception) -> None:
        self.log.n["errors"] += 1
        self.log.add("reply.failed", error=repr(exc)[:400])
        if getattr(exc, "status_code", 0) in (401, 402, 403):
            await self.finish("Sarvam refused the request (key or credits). Check the .env file and your Sarvam balance.")
            return
        await self.tell("error", text="One reply failed. Asking again.")
        self.said = ""
        if self.spoken:
            self.done = True
            return
        asks = self.brain.state.next_id()
        for words in (self.brain.model("", ["Start with a very short apology for the delay."], asks, {}), _once("Sorry, could you please say that again?")):
            try:
                async with asyncio.timeout(15):
                    await self.say(words, asks)
                return
            except Exception as exc2:  # noqa: BLE001
                self.log.add("retry.failed", error=repr(exc2)[:300])

    # -- the page, and the end --------------------------------------------------------------
    async def show_form(self) -> None:
        state = self.brain.state
        items = state.all_items()
        await self.tell("form", report=state.report(), done=sum(i.status != "open" for i in items), total=len(items), cost=self.log.cost(), calls=self.log.n)

    async def finish(self, reason: str) -> None:
        """The report and the log are written once, whatever ended the call."""
        if self.over:
            return
        self.over = True
        summary, report = self.log.close(self.brain.state, reason, self.brain.languages)
        await self.tell("ended", reason=reason, summary=summary, report=report, folder=str(self.log.dir))
        await self.worker.queue_frame(EndFrame())


class Hearing(SarvamRealtimeSTTService):
    """An interruption empties Pipecat's queues. When the first and the last version of a short answer arrive together, the answer itself was lost."""

    examiner = None  # set in run()
    began = 0.0
    waiting = None

    async def push_frame(self, frame, direction=FrameDirection.DOWNSTREAM):
        if direction == FrameDirection.DOWNSTREAM and isinstance(frame, (ProposedUserStartedSpeakingFrame, ProposedUserStoppedSpeakingFrame, TranscriptionFrame)):
            if self.waiting:
                self.waiting.cancel()
                self.waiting = None
            self.examiner.talking = not isinstance(frame, TranscriptionFrame)
            if isinstance(frame, ProposedUserStartedSpeakingFrame):
                self.began = time.monotonic()
            elif isinstance(frame, ProposedUserStoppedSpeakingFrame):
                self.waiting = asyncio.create_task(self.no_words(time.monotonic() - self.began))
        if isinstance(frame, (TranscriptionFrame, ProposedUserStoppedSpeakingFrame)):
            frame.interruptible = False
        await super().push_frame(frame, direction)


    async def no_words(self, secs: float) -> None:
        """They spoke and no text came: she says so, not after a long silence. Three times in a row at most: it may be the room."""
        await asyncio.sleep(0.6)
        her = self.examiner
        her.talking = False
        await asyncio.sleep(1.2)
        if her.speaking or her.muted or her.over or her.saved is not None or secs < 1:
            return
        self.waiting = None
        her.log.add("speech_without_words", seconds=round(secs, 1))
        her.lost += 1
        if her.lost <= 3:
            her.unheard = True
            await her.worker.queue_frame(LLMRunFrame())


class Muted(BaseUserMuteStrategy):
    def __init__(self, examiner: Examiner):
        super().__init__()
        self.examiner = examiner

    async def process_frame(self, frame) -> bool:
        return self.examiner.muted


class SpokenOver(MinWordsUserTurnStartStrategy):
    """Two words stop her; "hmm" does not. One word does when it comes well into her question: people answer early."""

    def __init__(self, examiner: Examiner):
        super().__init__(min_words=2)
        self.examiner = examiner

    async def process_frame(self, frame):
        if isinstance(frame, TranscriptionFrame) and self._bot_speaking and not FILLER.match(frame.text) and time.monotonic() - self.examiner.spoke_at > 2:
            return await self.report_user_turn_started()
        return await super().process_frame(frame)


class WholeSentence(ExternalUserTurnStopStrategy):
    """Sarvam says when they pause. A sentence that is not finished ("Metformin for my"), or an answer people stop to think over, gets longer."""

    def __init__(self, examiner: Examiner):
        super().__init__(timeout=0.2)
        self.examiner, self.waiting = examiner, None

    @property
    def decision_scheduled(self) -> bool:
        return self.waiting is not None

    async def process_frame(self, frame):
        if isinstance(frame, ProposedUserStartedSpeakingFrame):
            await self.stop_waiting()
        elif isinstance(frame, ProposedUserStoppedSpeakingFrame):
            self.examiner.speech_end = time.monotonic()
        elif isinstance(frame, TranscriptionFrame):
            r = frame.result or {}
            self.examiner.heard = (r.get("language") or frame.language, frame.text)
        return await super().process_frame(frame)

    async def report_user_turn_stopped(self, **kwargs):
        await self.stop_waiting()
        secs = self.examiner.brain.wait_after(self._text)
        if secs <= 0:
            return await super().report_user_turn_stopped(**kwargs)
        self.waiting = self.create_task(self.wait(secs, kwargs), "waiting for the rest")

    async def wait(self, secs: float, kwargs: dict):
        await asyncio.sleep(secs)
        self.waiting = None
        await super().report_user_turn_stopped(**kwargs)

    async def stop_waiting(self):
        if self.waiting:
            task, self.waiting = self.waiting, None
            await self.cancel_task(task)

    async def _reset(self):
        await self.stop_waiting()
        await super()._reset()

    async def cleanup(self):
        await self.stop_waiting()
        await super().cleanup()


class Meter(BaseObserver):
    """Reads Pipecat's own measurements and errors into the log of the call."""

    def __init__(self, examiner: Examiner):
        super().__init__(observe_every_push=False)
        self.examiner, self.log = examiner, examiner.log

    async def on_push_frame(self, data):
        frame = data.frame
        if isinstance(frame, MetricsFrame):
            for m in frame.data:
                if isinstance(m, STTUsageMetricsData):
                    self.log.use["stt_seconds"] += m.value.audio_seconds or 0
                elif isinstance(m, TTSUsageMetricsData) and m.model in self.log.use:
                    self.log.use[m.model] += m.value
                self.log.add("metric", kind=type(m).__name__, by=m.processor, model=m.model, value=m.model_dump(mode="json").get("value"))
        elif isinstance(frame, TranscriptionFrame):
            self.log.add("stt.final", text=frame.text, **{k: v for k, v in (frame.result or {}).items() if k.startswith("language") or k == "request_id"})
        elif isinstance(frame, (ProposedUserStartedSpeakingFrame, ProposedUserStoppedSpeakingFrame)) and data.direction == FrameDirection.DOWNSTREAM:
            self.log.add("speech_start" if isinstance(frame, ProposedUserStartedSpeakingFrame) else "speech_end")
        elif isinstance(frame, ErrorFrame) and not self.examiner.over:
            self.log.n["errors"] += 1
            self.log.add("error", text=str(frame.error)[:400], by=str(frame.processor))
            self.examiner.opening = False  # she may never be heard: they must be able to speak
            await self.examiner.tell("error", text="A voice service had a problem. Say something to go on, or end the call.")


async def run(connection, language: str) -> None:
    """One call, from the first word to the report."""
    key, log = api_key(), Log()
    brain = Brain(language, log)
    transport = SmallWebRTCTransport(connection, TransportParams(audio_in_enabled=True, audio_out_enabled=True))
    stt = Hearing(
        api_key=key, base_url=f"{WS}/speech-to-text-realtime/ws", sample_rate=16000,
        settings=SarvamRealtimeSTTService.Settings(
            model="saaras:v4", language=brain.lang.replace("od-", "or-") if brain.fixed else None, mode="codemix", stream_type="fast",
            threshold=VOICE_AT, min_speech_duration_ms=300, silence_duration_ms=PAUSE_MS,
        ),
    )
    model, voice = LANGS[brain.lang][1]
    tts = SarvamTTSService(
        api_key=key, url=f"{WS}/text-to-speech/ws", sample_rate=24000, text_aggregation_mode=TextAggregationMode.TOKEN,  # brain.py sends whole phrases
        settings=SarvamTTSService.Settings(model=model, voice=voice, language=brain.lang, min_buffer_size=30, pace=PACE),
    )
    examiner = Examiner(brain, key)
    users, assistant = LLMContextAggregatorPair(LLMContext(), user_params=LLMUserAggregatorParams(
        user_turn_strategies=UserTurnStrategies(start=[SpokenOver(examiner)], stop=[WholeSentence(examiner)]),
        user_mute_strategies=[Muted(examiner)], user_idle_timeout=SILENT_SECS, user_turn_stop_timeout=3.0, empty_user_turn=None,
    ))
    worker = PipelineWorker(
        Pipeline([transport.input(), stt, users, examiner, tts, transport.output(), assistant]),
        params=PipelineParams(audio_in_sample_rate=16000, audio_out_sample_rate=24000, enable_metrics=True, enable_usage_metrics=True),
        observers=[Meter(examiner)], processor_unusable_policy=ProcessorUnusablePolicy.END, idle_timeout_secs=120,
        # The page gets the finished words from the Examiner; what the model wrote to itself is nobody's business.
        rtvi_observer_params=RTVIObserverParams(bot_llm_enabled=False, bot_tts_enabled=False, bot_output_enabled=False, user_llm_enabled=False, metrics_enabled=False),
    )
    examiner.tts, examiner.stt, examiner.worker, stt.examiner = tts, stt, worker, examiner
    log.n["stt_connections"] = 1
    log.add("call.start", language=brain.lang, fixed=brain.fixed, model=LLM_MODEL, prices=PRICE, pipeline="pipecat")

    @worker.rtvi.event_handler("on_client_ready")
    async def ready(rtvi):
        await rtvi.set_bot_ready()
        await worker.queue_frame(LLMRunFrame())

    @worker.rtvi.event_handler("on_client_message")
    async def from_page(rtvi, message):
        if message.type == "end":
            await examiner.finish("Ended with the End call button.")
        elif message.type == "typed" and not examiner.muted:
            text = " ".join(str((message.data or {}).get("text") or "").split())[:1000]
            if text:
                log.add("typed", text=text)
                examiner.heard, examiner.speech_end = (language_of(text, "en-IN"), text), time.monotonic() - PAUSE_MS / 1000
                await rtvi.interrupt_bot()
                await worker.flush_pipeline()
                await worker.queue_frame(LLMMessagesAppendFrame(messages=[{"role": "user", "content": text}], run_llm=True))

    @users.event_handler("on_user_turn_idle")
    async def quiet(_users):
        await worker.queue_frame(LLMRunFrame())

    @users.event_handler("on_user_turn_stopped")
    async def turn_over(_users, _strategy, message):
        if not message.content and examiner.saved is not None:  # they made a sound and said no more: the held reply is given
            await worker.queue_frame(LLMRunFrame())

    for service, what in ((stt, "Speech to text"), (tts, "The voice service")):
        async def usable(_service, ok, what=what):
            if not ok:
                await examiner.finish(f"{what} keeps failing. Check the key in the .env file, your Sarvam balance and the internet connection.")
        service.add_event_handler("on_usable_changed", usable)

    @transport.event_handler("on_client_disconnected")
    async def gone(_transport, _client):
        await examiner.finish("The page was closed or the connection was lost.")
        await worker.cancel()

    try:
        runner = WorkerRunner(handle_sigint=False)
        await runner.add_workers(worker)
        await runner.run()
    finally:
        if stt.waiting:
            stt.waiting.cancel()
        await examiner.finish("The call was closed.")  # nothing told so far is ever lost


# -- the web side -----------------------------------------------------------------------------
webrtc = SmallWebRTCRequestHandler(ice_servers=[IceServer(**s) for s in ICE] or None)


@asynccontextmanager
async def lifespan(_app):
    watch = asyncio.create_task(reload_when_changed())
    yield
    watch.cancel()
    await webrtc.close()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


def same_site(request: Request) -> None:
    """Only this page may start a call: another website open in the browser must not spend the key."""
    if urlparse(request.headers.get("origin", "")).netloc != request.headers.get("host"):
        raise HTTPException(403)


@app.get("/")
async def page():
    return FileResponse(PAGE, headers={"Cache-Control": "no-store"})


@app.get("/favicon.ico")
async def favicon():
    return Response(status_code=204)


@app.get("/ready")
async def ready():
    return {"version": f"{STARTED}-{PAGE.stat().st_mtime}", "key": bool(api_key()), "env": str(ROOT / ".env"), "languages": {k: v[0] for k, v in LANGS.items()}, "webrtc": True, "ice": ICE}


@app.post("/api/offer")
async def offer(body: SmallWebRTCRequest, request: Request):
    same_site(request)
    if not api_key():
        raise HTTPException(400, f"Add SARVAM_API_KEY to {ROOT / '.env'} first.")

    async def begin(connection):
        call = asyncio.create_task(run(connection, str((body.request_data or {}).get("language") or "")))
        LIVE.add(call)
        call.add_done_callback(LIVE.discard)

    return await webrtc.handle_web_request(body, begin)


@app.patch("/api/offer")
async def candidates(body: SmallWebRTCPatchRequest, request: Request):
    same_site(request)
    await webrtc.handle_patch_request(body)
    return {"status": "success"}


if __name__ == "__main__":
    logger.remove()
    logger.add(sys.stderr, level="WARNING")  # what is said in a call belongs in its own log, not in this window
    print(f"Open http://localhost:{PORT} in Chrome or Edge.  Press Ctrl+C to stop.")
    if not api_key():
        print(f"No key yet: add SARVAM_API_KEY to {ROOT / '.env'}")
    try:
        uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
    except SystemExit:  # uvicorn could not open the port
        print("It is already running in another window. Use that one, or close it first.")
        raise SystemExit(4) from None
