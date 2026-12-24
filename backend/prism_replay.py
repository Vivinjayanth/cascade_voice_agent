"""python backend/prism_replay.py - tries Sarvam's decision model (prism.py) on calls that were already made, from their logs in calls/.

Nothing is called but Prism, with the key in .env, and it stops at a number of rupees:

    python backend/prism_replay.py --dry          counts the requests and what they would cost; asks nothing
    python backend/prism_replay.py --probe        one request, to see that the key and the answer are as expected
    python backend/prism_replay.py                all of it, up to --rupees (10 unless said; never more than 20)

What was spent is kept in calls/prism_spend.json and counted against the limit by every later run, so that the limit holds over all runs
together. A request is never made twice: no retries, and three failures in a row end the run.

For every reply of every call it asks what the call would ask with TELEMER_PRISM=all, and sets the answers beside what the language model
read at the time: where the two agree, where Prism would have taken an answer back, how sure it was by language, and how long it took.
"""
import argparse
import asyncio
import json
import re
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

import aiohttp

import call_log
import flow_checks as checks
import prism
import speech

SPEND = call_log.CALLS / "prism_spend.json"
HARD_LIMIT = 20.0  # rupees, over all runs: nothing on the command line raises it
GAP = 0.6  # seconds between requests: under the 120 a minute of the smallest plan


def spent() -> dict:
    try:
        return json.loads(SPEND.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"tokens": 0, "requests": 0}


def turns_of(folder: Path) -> list[dict]:
    """Each reply of a call: what was asked, what they said, how the model read it, what was spoken, and the question that came next."""
    out, readings, asked_text = [], [], {}
    for raw in (folder / "log.jsonl").read_text(encoding="utf-8").splitlines():
        e = json.loads(raw)
        if e["event"] == "llm":
            m = re.search(r"^You had asked (\S+) (.*)$", e["messages"][-1]["content"], re.M)
            if m and m[1] not in asked_text:
                text = re.sub(r" - asked \d+ times$", "", m[2])
                text = re.split(r" \[(?:so far|still missing): ", text)[0]
                asked_text[m[1]] = (re.sub(r" \((?:yes or no|only if [^)]*)\)", "", text).strip(), "(yes or no)" in text)
        elif e["event"] == "reading":
            readings.append(e)
        elif e["event"] == "medicine.lookup":
            out.append({"lookup": e["name"]})
        elif e["event"] == "turn":
            first = next((r["reading"] for r in readings if r.get("attempt") == 0), readings[0]["reading"] if readings else {})
            out.append({"call": folder.name, "turn": e["turn"], "asked": e["asked"], "said": e["said"], "next": e["next"], "spoken": e["spoken"], "language": e["language"],
                        "reading": first, "problems": [x for r in readings for x in r.get("problems") or []]})
            readings = []
    for t in out:
        if "asked" in t:
            t["question"], t["yes_no"] = asked_text.get(t["asked"], ("", False))
            t["next_question"] = asked_text.get(t["next"], ("", False))[0]
    return out


def requests_for(calls: list[Path]) -> list[dict]:
    """Every request of the run: what it is, where it comes from, and its state and questions."""
    out = []
    for folder in calls:
        rows, names, heard = turns_of(folder), [], []
        for t in rows:
            if "lookup" in t:
                names.append(t["lookup"])
                continue
            where = {"call": t["call"], "turn": t["turn"], "language": t["language"]}
            if t["said"] and t["question"]:
                out.append({**where, "what": "reply", "asked": t["asked"], "said": t["said"], "read": t["reading"], "args": prism.about_reply(t["question"], t["said"], t["yes_no"])})
                new = [str(x.get("name") or x.get("condition") or "") for x in t["reading"].get("new") or [] if isinstance(x, dict)]
                if new:
                    out.append({**where, "what": "conditions", "said": t["said"], "names": new, "args": prism.about_conditions(t["question"], t["said"], new)})
                heard.append(t["said"])
                if names:  # the reply that holds the word, as flow_brain.said_with finds it: often an earlier one
                    def holds(name):
                        return next((s for s in reversed(heard) if all(checks.near(w, set(re.findall(r"[a-z]+", speech.roman(s).lower()))) for w in name.split())), t["said"])
                    said = " / ".join(dict.fromkeys(holds(x) for x in names))
                    out.append({**where, "what": "names", "said": said, "names": names, "args": prism.about_names(said, names)})
            names = []
            if t["spoken"] and t["next_question"] and t["next"] not in ("review_correct", "declaration", "END") and not t["problems"]:
                out.append({**where, "what": "words", "next": t["next"], "spoken": t["spoken"], "args": prism.about_words(t["next_question"], t["spoken"])})
    return out


def about(r: dict) -> int:
    """Roughly the tokens of a request: about three letters a token, to be on the safe side with Indian scripts."""
    return len(json.dumps(r["args"], ensure_ascii=False)) // 3


async def run(todo: list[dict], limit: float) -> list[dict]:
    key = call_log.api_key()
    if not key:
        sys.exit("No SARVAM_API_KEY in .env.")
    book, fails, last = spent(), 0, 0.0
    async with aiohttp.ClientSession() as http:
        for n, r in enumerate(todo, 1):
            if (book["tokens"] + max(about(r), book.get("largest", 0))) * prism.PRICE >= limit:  # the largest request so far, in case this one is billed for more than it looks
                print(f"Stopped before request {n}: the limit of Rs {limit:g} over all runs would be passed.")
                break
            await asyncio.sleep(max(0.0, GAP - (time.monotonic() - last)))
            last = began = time.monotonic()
            book["requests"] += 1
            try:
                r["answers"], r["tokens"] = await prism.decide(http, key, *r["args"], secs=20)
                fails = 0
            except Exception as exc:  # noqa: BLE001 - noted, and never tried again
                r["error"], r["tokens"] = repr(exc).replace(key, "(key)")[:300], 0
                fails += 1
            r["ms"], book["largest"] = round((time.monotonic() - began) * 1000), max(book.get("largest", 0), r["tokens"])
            book["tokens"] += r["tokens"] or (about(r) if "error" in r else 0)  # a failed request is counted as if it had been billed
            SPEND.write_text(json.dumps(book), encoding="utf-8")
            if fails >= 3:
                print(f"Stopped after request {n}: three failures in a row. The last: {r['error']}")
                break
            if n % 50 == 0:
                print(f"  {n} of {len(todo)} requests, Rs {book['tokens'] * prism.PRICE:.3f} spent over all runs", flush=True)
    return [r for r in todo if "ms" in r]


def report(done: list[dict]) -> None:
    ok = [r for r in done if "answers" in r]
    if not ok:
        print("No request brought an answer." + (f" The first error: {done[0]['error']}" if done else ""))
        return
    ms = sorted(r["ms"] for r in ok)
    print(f"\n{len(ok)} answers, {len(done) - len(ok)} failures, {sum(r['tokens'] for r in ok)} tokens = Rs {sum(r['tokens'] for r in ok) * prism.PRICE:.3f} in this run.")
    print(f"How long one request took: median {statistics.median(ms):.0f} ms, 9 in 10 under {ms[int(len(ms) * 0.9) - 1]} ms, slowest {ms[-1]} ms.")
    sure = prism.SURE
    replies = [r for r in ok if r["what"] == "reply"]
    print(f"\nTHE REPLIES ({len(replies)}). 'Sure' means its first choice has a probability of {sure} or more.")
    for lang in sorted({r["language"] for r in replies}):
        mine = [r for r in replies if r["language"] == lang]
        doing = sum(prism.top(r["answers"].get("doing"))[1] >= sure for r in mine)
        yn = [r for r in mine if "answer" in r["answers"]]
        print(f"  {lang}: {len(mine)} replies. Sure of what they are doing: {doing} ({100 * doing // len(mine)}%). "
              + (f"Sure of the yes or no: {sum(prism.top(r['answers']['answer'])[1] >= sure for r in yn)} of {len(yn)}." if yn else ""))
    agree = back = 0
    lines = []
    for r in replies:
        asked = r["asked"]
        new, why, _ = prism.weigh(r["read"], asked, "answer" in r["answers"], r["answers"])
        mine = (r["read"].get("answers") or {}).get(asked)
        if why:
            back += 1
            d, pd = prism.top(r["answers"].get("doing"))
            a, pa = prism.top(r["answers"].get("answer"))
            lines.append(f"  {r['call'][11:17]} #{r['turn']} [{asked}] said: {r['said'][:90]!r}\n      model: act={r['read'].get('act')} answer={mine!r} | Prism: doing={d} {pd:.2f}" + (f", answer={a} {pa:.2f}" if a else "") + f" -> {why}")
        elif mine is not None:
            agree += 1
    print(f"  It would have changed the model's reading in {back} replies, and left {agree} answers as they were:")
    print("\n".join(lines) or "  (none)")
    words = [r for r in ok if r["what"] == "words"]
    bad = [(r, *prism.top(r["answers"].get("asks"))) for r in words]
    print(f"\nTHE WORDS ({len(words)} checked against the question that was due). Sure they ask it: {sum(c == 'same' and p >= sure for _, c, p in bad)}. It would have stopped:")
    print("\n".join(f"  {r['call'][11:17]} #{r['turn']} due: {r['next']} ({c} {p:.2f}) spoken: {r['spoken'][:130]!r}" for r, c, p in bad if c != "same" and p >= sure) or "  (none)")
    print(f"  Not sure either way: {sum(p < sure for _, _, p in bad)}.")
    for what, title in (("conditions", "ILLNESSES THE MODEL PUT ON THE FORM: does the reply tell of them?"), ("names", "WORDS THAT WERE LOOKED UP AS MEDICINES: are they names?")):
        print(f"\n{title}")
        for r in [r for r in ok if r["what"] == what]:
            got = ", ".join(f"{name}: {prism.yes(r['answers'].get(('c' if what == 'conditions' else 'm') + str(i)))}" for i, name in enumerate(r["names"]))
            print(f"  {r['call'][11:17]} #{r['turn']} said: {r['said'][:80]!r} -> {got}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("calls", nargs="*", help="folders in calls/ (all of them, if none is named)")
    p.add_argument("--dry", action="store_true")
    p.add_argument("--probe", action="store_true")
    p.add_argument("--rupees", type=float, default=10.0, help="the most to have spent over all runs together (default 10, never more than 20)")
    p.add_argument("--only", default="", help="reply, words, conditions or names: only these requests")
    a = p.parse_args()
    limit = min(a.rupees, HARD_LIMIT)
    folders = [call_log.CALLS / c for c in a.calls] or sorted(f for f in call_log.CALLS.iterdir() if (f / "log.jsonl").exists())
    todo = [r for r in requests_for(folders) if not a.only or r["what"] in a.only.split(",")]
    tokens, book = sum(map(about, todo)), spent()
    print(f"{len(todo)} requests from {len(folders)} calls: about {tokens} tokens = Rs {tokens * prism.PRICE:.3f}, and about {len(todo) * (GAP + 0.3) / 60:.0f} minutes.")
    print(f"Spent so far over all runs: Rs {book['tokens'] * prism.PRICE:.3f} in {book['requests']} requests. Limit: Rs {limit:g}.")
    if a.dry:
        return
    if a.probe:
        done = asyncio.run(run(todo[:1], limit))
        print(json.dumps({k: v for k, v in done[0].items() if k in ("what", "said", "answers", "error", "tokens", "ms")}, ensure_ascii=False, indent=1) if done else "Nothing was asked.")
        return
    done = asyncio.run(run(todo, limit))
    out = call_log.CALLS / f"prism_replay_{datetime.now():%Y-%m-%d_%H%M%S}.json"
    out.write_text(json.dumps(done, ensure_ascii=False, indent=1), encoding="utf-8")
    report(done)
    print(f"\nEvery request and answer: {out}")


if __name__ == "__main__":
    main()
