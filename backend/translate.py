"""Makes what is said aloud from the document's questions, once, with Sarvam: languages/<code>.json, one for each language. Run it after read_document.py.

    .venv\\Scripts\\python backend/translate.py            all languages, only what is missing
    .venv\\Scripts\\python backend/translate.py kn-IN hi-IN

The files are plain text: a native speaker should read them, and can correct them by hand.
"""
import asyncio
import json
import re
import sys

import aiohttp

import form
import brain
import call_log

TASK = """Translate these lines of a medical examination, spoken by a polite woman examiner on a phone call (she says "I" in the feminine form; the person she speaks to may be a man or a woman, so "you" takes the general respectful form, in Hindi आप ... रहे हैं / थे, never रही हैं / थीं), into {name}, in {name} script.
Use simple everyday spoken {name} with the respectful "you", as people really talk. Common English medical words people use may stay, but written in {name} script: no English letters except short forms such as MRI, and no English word again in brackets.
Keep the meaning exactly: every illness, every part of a question, "have you ever", dates and choices. Leave nothing out and add nothing. Keep {{name}} as it is.
Answer only with a JSON array of {n} strings, in the same order.

{lines}"""


SPOKEN = """These lines are instructions to a medical examiner on a phone call. Turn each into the question she asks aloud, in simple polite spoken English.
"If yes: Name and dosage." becomes "What is its name and dosage?"; "Surgical: Procedure name, date and any recurrence." becomes "What was the procedure called, when was it done, and has the problem come back since?"
The condition ("If yes", "Surgical", "For liver disease") is already known to apply: leave it out. Keep every part that is to be asked. Add nothing.
Answer only with a JSON array of {n} strings, in the same order.

{lines}"""


def wanted(code: str) -> list[str]:
    lines = [t for i, t, _ in form.FORM if i != "R1"] + [form.TEXTS["END"], form.TEXTS["STOP"], brain.ABOUT] + [t for _, items in form.CARDS.values() for t, _ in items]
    ready = lambda t: form.is_question(t) or t in form.TEXTS.values() or t == brain.ABOUT
    return list(dict.fromkeys(t for t in lines if code != "en-IN" or not ready(t)))


async def one(http, name: str, lines: list[str]) -> list[str]:
    async with http.post(f"{brain.API}/v2/chat/completions", headers={"api-subscription-key": call_log.api_key()}, json={
        "model": brain.LLM_MODEL, "temperature": 0.1, "max_tokens": 4000,
        "messages": [{"role": "user", "content": (SPOKEN if name == "English" else TASK).format(name=name, n=len(lines), lines=json.dumps(lines, ensure_ascii=False, indent=0))}],
    }) as r:
        text = (await r.json())["choices"][0]["message"]["content"]
    out = json.loads(text[text.index("["): text.rindex("]") + 1])
    script = ("", 32, 126) if name == "English" else next(s for s in brain.SCRIPTS if s[0] == next(k for k, v in brain.LANGS.items() if v[0] == name) or (name == "Marathi" and s[0] == "hi-IN"))
    english = lambda t: name != "English" and re.search(r"(?<![A-Za-z])[a-z]{4,}|\((?=[A-Za-z]*[a-z])[A-Za-z]+\)", t.replace("{name}", ""))  # read aloud twice, or in the wrong accent
    good = lambda src, t: isinstance(t, str) and not english(t) and any(script[1] <= ord(c) <= script[2] for c in t) and ("{name}" in t) == ("{name}" in src) and t.count(",") + 3 >= src.count(",")
    if len(out) != len(lines) or not all(good(a, b) for a, b in zip(lines, out)):
        raise ValueError("not a full translation")
    return [" ".join(t.split()) for t in out]


async def main(codes: list[str]) -> None:
    folder = call_log.HERE / "languages"
    folder.mkdir(exist_ok=True)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=90)) as http:
        for code in codes or list(brain.LANGS):  # English first: the others are made from it
            file, name = folder / f"{code}.json", brain.LANGS[code][0]
            done = json.loads(file.read_text(encoding="utf-8")) if file.exists() else {}
            english = call_log.HERE / "languages" / "en-IN.json"
            say = json.loads(english.read_text(encoding="utf-8")) if code != "en-IN" and english.exists() else {}
            left = [t for t in wanted(code) if t not in done]
            for size in (8, 4, 1, 1):  # what fails in a group is tried in smaller ones
                for k in range(0, len(left), size):
                    try:
                        done.update(zip(left[k: k + size], await one(http, name, [say.get(t, t) for t in left[k: k + size]])))
                    except (ValueError, KeyError, aiohttp.ClientError, asyncio.TimeoutError):
                        await asyncio.sleep(2)
                    await asyncio.sleep(1.1)  # Sarvam allows 60 a minute
                left = [t for t in left if t not in done]
            file.write_text(json.dumps({t: done[t] for t in wanted(code) if t in done}, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
            print(f"{code}: {len(done)} lines, {len(left)} missing", flush=True)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
