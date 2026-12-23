"""python backend/test_agent.py - whole calls on the Pipecat version, over real WebRTC, against the pretend Sarvam of test_app.py (no key, no cost)."""
import asyncio
import json
import sys
import time

import aiohttp
import uvicorn
from aiohttp import web
from aiortc import RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import AudioStreamTrack
from loguru import logger

import test_app as T  # points everything at the pretend Sarvam, so it comes first
import agent
import call_log
import form
from test_app import ANSWERS, Fake, answer_all, count, hear, obedient, until

agent.api_key = lambda: "test"


class Line:
    """The page's side of a call: the same ``send_json`` and ``closed`` that a WebSocket has, so test_app's callers work here too."""

    def __init__(self, channel):
        self.channel, self.closed = channel, False

    async def send_json(self, m):
        self.rtvi("client-message", {"t": m.pop("t"), "d": m})

    def rtvi(self, kind, data):
        if self.channel.readyState == "open":
            self.channel.send(json.dumps({"label": "rtvi-ai", "id": "1", "type": kind, "data": data}))


async def ring(talk, language=""):
    seen, pc, opened = [], RTCPeerConnection(), asyncio.Event()
    line = Line(pc.createDataChannel("rtvi"))
    pc.addTrack(AudioStreamTrack())
    line.channel.on("open", opened.set)

    @line.channel.on("message")
    def got(raw):
        m = json.loads(raw)
        if m.get("type") == "server-message":
            seen.append(m["data"])
        elif m.get("type") == "bot-stopped-speaking":
            seen.append({"t": "status", "status": "listening"})
        elif m.get("type") == "error":
            seen.append({"t": "rtvi-error", "data": m["data"]})

    await pc.setLocalDescription(await pc.createOffer())
    async with aiohttp.ClientSession() as http, http.post(
        f"http://127.0.0.1:{T.PAGE}/api/offer", headers={"Origin": f"http://127.0.0.1:{T.PAGE}"},
        json={"sdp": pc.localDescription.sdp, "type": "offer", "request_data": {"language": language}}) as r:
        assert r.status == 200, await r.text()
        a = await r.json()
    await pc.setRemoteDescription(RTCSessionDescription(a["sdp"], a["type"]))
    await asyncio.wait_for(opened.wait(), 10)

    async def alive():
        while True:
            line.channel.send("ping"); await asyncio.sleep(1)
    beat = asyncio.create_task(alive())
    line.rtvi("client-ready", {"version": "2.0.0", "about": {"library": "test"}})
    try:
        await asyncio.wait_for(talk(line, seen), 80)
        await until(lambda: count(seen, "ended"), 10)
    except BaseException:
        print("    last seen:", [str(e)[:160] for e in seen if e["t"] != "form"][-8:]); raise
    finally:
        beat.cancel(); await pc.close()
    return seen[:next(n for n, e in enumerate(seen) if e["t"] == "ended") + 1]  # her last sound may be reported after the end


async def call_whole(fake):
    fake.brain = obedient(ANSWERS, wrong=["Q4", "C1.7"])
    seen = await ring(answer_all)
    end = seen[-1]; r, s = end["report"], end["summary"]
    assert r["complete"] and r["applicant"]["weight"] == "72 kg" and not r["needs_review"], (end["reason"], r["needs_review"])
    assert not any("{" in t for t in fake.spoken) and fake.spoken[0].startswith("Hello! I am calling") and fake.spoken[-1].startswith("Thank you for taking the time")
    asked = [m["next"] for m in log_of(end) if m["event"] == "turn"]
    want = ["A3", "A4", "A5", "A6", "A7", "Q1", "Q2"] + [f"C1.{n}" for n in (1, 2, 3, 4, 7, 8, 9, 10, 11)]
    want += [q for n in range(3, 22) if n != 18 for q in ([f"Q{n}"] + ["Q16a", "Q16b"] * (n == 16))] + ["M1", "M2", "M3", "R1", "D1", "END"]
    assert asked == want, asked
    assert s["cost_rupees"]["llm"] > 0 and s["cost_rupees"]["text_to_speech"] > 0 and s["latency_ms"]["reply_delay"]["median"] > 0 and s["api_calls"]["errors"] == 0, s


def log_of(end):
    from pathlib import Path
    return [json.loads(x) for x in (Path(end["folder"]) / "log.jsonl").read_text(encoding="utf-8").splitlines()]


async def say(fake, text, **k):
    await fake.stt.send_json({"event": "vad.speech_start"})
    await hear(fake, text, partial=True); await hear(fake, text, **k)


async def quiet(seen, n):
    await until(lambda: count(seen, "status", status="listening") >= n)
    await asyncio.sleep(0.1)  # as nobody answers within a tenth of a second


async def call_spoken(fake):
    """By voice: nobody talks over the disclaimer; two halves are joined; "hmm" is let pass; two words stop her; the language is followed."""
    fake.brain = obedient(ANSWERS); fake.long = 0.4

    async def talk(line, seen):
        await until(lambda: fake.stt and count(seen, "agent")); await asyncio.sleep(1)
        await say(fake, "is this an advertisement"); assert not count(seen, "status", status="listening")  # she is still speaking
        fake.long = 0
        await quiet(seen, 1); assert not count(seen, "said")
        await say(fake, "yes and"); await asyncio.sleep(0.3); assert not count(seen, "said")  # not finished: waited for
        await say(fake, "I agree"); await until(lambda: count(seen, "said", text="yes and I agree")); await quiet(seen, 2)
        fake.slow = 0.05
        await say(fake, "My name is"); await asyncio.sleep(0.2); await say(fake, "Test Person")
        await until(lambda: count(seen, "agent", turn=max(e["turn"] for e in seen if e["t"] == "said")))
        fake.slow = 0; fake.long = True; await quiet(seen, 3)
        await say(fake, "2 January 1990"); await until(lambda: any("gender" in e.get("text", "") for e in seen)); await asyncio.sleep(0.4)
        await say(fake, "hmm"); await asyncio.sleep(0.3); assert not count(seen, "flush")
        await say(fake, "ನಾನು ಗಂಡಸು ಕಣ್ರೀ", lang="kn-IN"); await until(lambda: count(seen, "flush"))
        fake.long = False
        await until(lambda: any("Speak Kannada" in r for r in fake.requests)); await until(lambda: any(e["t"] == "agent" and "ಎತ್ತರ" in e["text"] for e in seen))
        await line.send_json({"t": "end"})
    seen = await ring(talk); end = seen[-1]
    assert end["report"]["applicant"]["name"] == "Test Person" and end["report"]["applicant"]["gender"] == "male", end["report"]["applicant"]
    assert end["summary"]["languages"] == ["en-IN", "kn-IN"] and end["summary"]["api_calls"]["interruptions"] == 1, end["summary"]["api_calls"]
    assert "keyterms" not in fake.asked_of_stt and all(u["keyterms"] is None for u in fake.told_stt) and fake.told_stt and fake.asked_of_stt["language_code"] == "auto" and fake.asked_of_stt["silence_duration_ms"] == "600"
    assert end["summary"]["usage"]["stt_seconds"] > 0
    assert fake.voices[-1] == "kn-IN"


async def call_patient(fake):
    """She waits: what they add before she begins is one answer, also when it starts just as she would; and speech without words is asked for again."""
    fake.brain = obedient(ANSWERS)

    async def talk(line, seen):
        await until(lambda: fake.stt); await quiet(seen, 1)
        await say(fake, "yes"); await asyncio.sleep(0.5)
        await fake.stt.send_json({"event": "vad.speech_start"}); await asyncio.sleep(1)  # goes on, no words yet: she must not begin
        assert not count(seen, "agent", turn=2)
        await hear(fake, "I agree"); await until(lambda: count(seen, "said", text="yes I agree")); await quiet(seen, 2)
        await fake.stt.send_json({"event": "vad.speech_start"}); await asyncio.sleep(1.1); await fake.stt.send_json({"event": "vad.speech_end"})
        await until(lambda: any("no words came through" in r for r in fake.requests)); await quiet(seen, 3)
        await line.send_json({"t": "end"})
    end = (await ring(talk))[-1]
    assert end["report"]["consent"] == "yes" and end["summary"]["api_calls"]["interruptions"] == 0
    assert any(t["event"] == "speech_without_words" for t in log_of(end))


async def call_noisy(fake):
    """People talking nearby all the time: she still answers."""
    fake.brain = obedient(ANSWERS); fake.slow = 0.04

    async def talk(line, seen):
        await until(lambda: fake.stt); await quiet(seen, 1)
        for n in range(8):
            await say(fake, "you have to go there" if n else "yes"); await asyncio.sleep(0.15)
        await quiet(seen, 2); await line.send_json({"t": "end"})
    assert (await ring(talk))[-1]["report"]["consent"] == "yes"


async def call_silent(fake):
    """Nobody answers: asked twice more, then the call ends by itself."""
    fake.brain = lambda cur, said, msg: "Are you there? Do you agree?"
    seen = await ring(lambda line, seen: until(lambda: count(seen, "ended"), 30))
    assert seen[-1]["reason"] == "The applicant stopped answering." and sum("Are you there" in t for t in fake.spoken) == 2, fake.spoken


async def call_broken(fake):
    """A model that writes nonsense, then one that fails: the question is asked all the same."""
    fake.brain = lambda cur, said, msg: 1 / 0 if "now says: crash" in msg else "Asking again, all right?" if "Write only the words" in msg else "I think the answer is fine"

    async def talk(line, seen):
        for n, text in enumerate(("yes", "crash")):
            await quiet(seen, n + 1); await line.send_json({"t": "typed", "text": text})
        await quiet(seen, 3); await line.send_json({"t": "end"})
    seen = await ring(talk)
    assert sum(" ".join(t.split()) == "Asking again, all right?" for t in fake.spoken) == 2 and seen[-1]["report"]["consent"] == "" and count(seen, "error") == 1, fake.spoken


async def call_refused(fake):
    """They would rather not give their name: asked about once, noted, and the call goes on."""
    good = obedient(ANSWERS)
    fake.brain = lambda cur, said, msg: json.dumps({"act": "refuse", "next": cur}) + "\nAll right." if "rather not" in said and "JSON line first" in msg else good(cur, said, msg)

    async def talk(line, seen):
        for n, text in enumerate(("yes", "I'd rather not say", "yes, that is fine")):
            await quiet(seen, n + 1); await line.send_json({"t": "typed", "text": text})
        await quiet(seen, 4); await line.send_json({"t": "end"})
    end = (await ring(talk))[-1]
    assert [t["next"] for t in log_of(end) if t["event"] == "turn"] == ["A3", "A3", "A4"] and any("Is it all right if I note" in r for r in fake.requests)
    assert end["report"]["applicant"]["name"] == "" and any("declined to answer" in r for r in end["report"]["needs_review"]), end["report"]["needs_review"][:3]


async def call_dropped(fake):
    """The page goes away in the middle: what was told is still written down."""
    fake.brain = obedient(ANSWERS); before = set(call_log.CALLS.glob("2*"))

    async def talk(line, seen):
        await quiet(seen, 1); await line.send_json({"t": "typed", "text": "yes"}); await quiet(seen, 2)
        raise EOFError
    try:
        await ring(talk)
    except EOFError:
        pass
    new = lambda: [f for f in set(call_log.CALLS.glob("2*")) - before if (f / "report.json").exists()]  # noqa: E731
    await until(new, 20)
    assert json.loads((new()[0] / "report.json").read_text(encoding="utf-8"))["consent"] == "yes"


async def other_site(_):
    async with aiohttp.ClientSession() as http, http.post(
        f"http://127.0.0.1:{T.PAGE}/api/offer", headers={"Origin": "http://evil.example"}, json={"sdp": "", "type": "offer"}) as r:
        assert r.status == 403


TESTS = (call_whole, call_spoken, call_patient, call_noisy, call_silent, call_broken, call_refused, call_dropped, other_site)


async def main(names):
    agent.SILENT_SECS = 2 if "call_silent" in names else 60
    for test in [t for t in TESTS if not names or t.__name__ in names]:
        fake = Fake(); a = web.Application()
        a.add_routes([web.post("/v2/chat/completions", fake.llm), web.get("/text-to-speech/ws", fake.tts), web.get("/speech-to-text-realtime/ws", fake.hear)])
        sarvam = web.AppRunner(a, shutdown_timeout=0.1); await sarvam.setup(); await web.TCPSite(sarvam, "127.0.0.1", T.PAGE + 1).start()
        page = uvicorn.Server(uvicorn.Config(agent.app, host="127.0.0.1", port=T.PAGE, log_level="warning", lifespan="off")); serving = asyncio.create_task(page.serve())
        await until(lambda: page.started)
        began = time.monotonic()
        try:
            await test(fake); print("ok  ", test.__name__, f"{time.monotonic() - began:.1f}s", flush=True)
        finally:
            page.should_exit = True; await serving; await sarvam.cleanup()


if __name__ == "__main__":
    logger.remove(); logger.add(sys.stderr, level="WARNING")
    asyncio.run(main(sys.argv[1:]))
