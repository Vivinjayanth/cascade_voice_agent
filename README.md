# Tele-MER voice call (browser)

A voice agent that holds a Tele-Medical Examination in the browser, in English and Indian languages, with Sarvam only.
Open `frontend/architecture.html` for the block diagram.

## Start (Windows, Python 3.12)
1. Copy `.env.example` to `.env` and put your own Sarvam key after `SARVAM_API_KEY=`. Never commit `.env`.
2. Double-click `Start Tele-MER.bat`. The first time it installs what it needs. Chrome or Edge opens http://localhost:8771.
3. Press Start call and allow the microphone.

Mac or Linux: `python3 -m venv .venv && .venv/bin/pip install -r backend/requirements.txt && .venv/bin/python backend/server.py`
Tests: `.venv\Scripts\python backend\test_app.py`

    frontend/   index.html, the page; architecture.html, the block diagram
    backend/    everything else that runs: the call, the rules, the questions, the languages, the medicines, the tests
    calls/      the logs, on this computer only;  .env  your key, on this computer only

In `backend`: `script.txt` the challenge's questions; `form.py` the rules and what is asked next; `medicines.py` what a medicine is for; `prompts.py` what the model is
told; `speech.py` unfinished sentences, spelled words, dates; `brain.py` what to say next; `call_log.py` logs and cost; `reload.py` the restart after a change; `server.py` the call; `test_app.py` tests (no key, no cost).

Logs: `calls/calls.csv` has one line a call. Each call has a folder: `log.jsonl` (every event, prompt, model output and
timing), `summary.json` (cost, API calls, delays), `report.json` (the medical report). They hold health answers: do not share them.

Noisy room: slide "Ignore sounds quieter than the line" until the bar passes the line only when you speak, or choose
Microphone > Hold to talk. After a change to the code the server restarts by itself; reload the page.

## The Pipecat version
The same questions and rules (`form.py`, `brain.py`) on [Pipecat](https://docs.pipecat.ai), the common framework for voice agents: sound goes by WebRTC, and Pipecat
settles who speaks. Double-click `Start Tele-MER Pipecat.bat` (port 8772; it can run beside the other one). Settings follow Sarvam's production guide for Pipecat.

    backend/agent.py                   the call on Pipecat        backend/test_agent.py    whole calls over WebRTC (no key, no cost)
    backend/requirements-pipecat.txt   what it needs, in .venv-pipecat

From another network it needs a TURN server: set `ICE_SERVERS` to a JSON list, such as `[{"urls":"turn:...","username":"...","credential":"..."}]`.

## The call on the JSON script (new, not yet tried on a real call)
`backend/telemer_script.json` holds the whole script: main questions, all 39 conditions with their follow-ups, branches and gender rules.
Start with `TELEMER_FLOW=json` to run calls on it (Windows: `set TELEMER_FLOW=json` first). Without it, nothing changes.

    backend/flow.py         what is known and what is asked next, from the JSON; the recorder       backend/test_flow.py   its tests (no key, no cost)
    backend/flow_brain.py   the turn: one request reads the reply and words the next question

- The model reads each reply and words the next question; `flow.py` decides which question it is. If the model named another one, its words are
  dropped and one more request words the right question. If that gives nothing, the script's own sentence is spoken.
- Each condition whose questions are answered is tidied into fields for the report (dates, medicines with doses, hospital stays) by one more
  request, beside the call. `TELEMER_RECORDER=off` leaves that out.
- A time that cannot be (before they were born, still to come, not in the calendar, longer than their life) is not saved: she says why and asks
  again, three times at the most, then it is kept as said and flagged. A reply that could not be made out does not count as one of the three.
  The same for a height, a weight or a blood pressure reading that no adult can have.
- Medicines are looked up in `medicines.json` first. A name on no list is asked about at Gemini (`GEMINI_API_KEY` in `.env`), which answers from
  what it knows itself: our lists are not shown to it. She says "Let me check this medicine." first. A request that brings no answer in six
  seconds is made once more; ten names a call at the most (`MAX_LOOKUPS` in `flow_checks.py`, to be decided), and only the name is sent. What Gemini says is flagged for a person, never taken as fact; a
  name it does not know either (or that it was not asked about, or did not answer in time) is asked for once more, then kept as heard. A name
  they spell out letter by letter is taken as spelled, and they are not asked to spell it again. Answers are kept in `calls/medicines_looked_up.json`, so no name is asked twice.
- `TELEMER_LLM=gemini` gives the reading of replies and the wording of questions (and the recorder) to Gemini (`gemini-3.6-flash`, least
  thinking, `GEMINI_API_KEY` in `.env`) in place of Sarvam's model. Hearing and speaking stay with Sarvam. The applicant's words then go to
  Google. Without the setting, or without the key, nothing changes.
- `TELEMER_PRISM=on` adds a second opinion from Sarvam's decision model (`sarvam-prism`, `backend/prism.py`), asked beside the language model, so
  it adds no waiting unless it is slow. It only takes things back: a yes or a no the reply did not give, an answer to words that were not
  about the question, an illness the reply does not tell of, a word that is no medicine before it is looked up; and it hears "end the call".
  An answer is taken back once a question; after that the model's reading stands, with a flag. `TELEMER_PRISM=all` also holds the words
  back until they are known to ask the question that is due (one more request, then the script's own sentence). One call uses at most
  Rs 2 and 400 requests (`PRISM_CALL_RUPEES`, `PRISM_CALL_REQUESTS`); three failures in a row and it is left out for the rest of the call.
  `python backend/prism_replay.py` tries it on the calls already in `calls/`, with its own limit in rupees.
- A reply cannot answer a yes-or-no question of the list that was not asked yet: every question of the script is asked in its turn.
- "Just a second, let me recall" is not "I don't know": nothing is noted, she says they may take their time, and nobody asks "are you still
  there?" for 30 seconds (`PATIENCE` in `flow_brain.py`).
- When a sound stops her and speech to text finds no words in it, she says the same words again (twice at most for one reply).
- When they go quiet at the summary or the declaration, the words are fixed ("Are you still there?" and the question): the model is not
  asked, so it cannot sum up again from memory. A "yes" given before the summary was read out to its end is flagged.
- The same illness is put on the form once, whatever the model says of "another" ("COVID" at one question, "COVID-19" at a later one).
- "I don't know" closes an answer only when it is all they said: "Metformin 20 mg, and the dose of the other I don't know" is an answer,
  and what is still missing is asked for once.
- When medicines were told with a condition, "are you taking any medicines?" becomes "Earlier you mentioned ... Were these prescribed by a doctor,
  and are you taking any others?": they are never written down as taking none, and only what is new is asked for.
- Half an answer that is completed later is put together and read back once ("fasting 17; around 90, is that right?").
- Every call also leaves a `transcript.txt` beside its report, in both flows.
- Someone who asks for a person, or does not want to talk to a machine, is asked once whether to stop; a yes ends the call.
- The Pipecat version (`agent.py`) still runs on `script.txt`.

## The questions come from the document
Nothing that is asked or read out is typed into the code. After a change to the challenge document:

    .venv\Scripts\python backend\read_document.py "C:\path\HACKATHON CHALLENGE.docx"     makes script.txt
    .venv\Scripts\python backend\translate.py                                             makes backend\languages\*.json (only what is missing)

The first run of translate.py also turns lines such as "Surgical: Procedure name, date" into spoken questions (backend/languages/en-IN.json).
All these are plain text: read them, and correct them by hand where a native speaker would say it differently.

All 11 languages are prepared. The translations are machine-made: a native speaker should read each file in `backend/languages` before real use.

## Someone who does not want to answer
She says why it is needed and asks whether to note that they prefer not to. The line is then "Declined to answer": never a yes or a no, and flagged. If they answer later, that counts.

## Medicines
`medicines.json` (681 medicines, each once, with its other names) says what each is for. `build_medicines.py` made it from official lists (links at its top).
The app looks medicines up on this computer only and never online.
- A medicine that is never for the illness they named is asked about once, then flagged.
- A medicine for an illness nobody told of ("Glycomet") brings up one question: "Have you ever been diagnosed with diabetes?" A yes opens its follow-ups.
- A name that sounds like a known one ("glyco met") is read back: "I heard Glycomet. Is that right?" One on no list is asked for again, or to be spelled. Spelled letters
  are understood in English, Hindi and Kannada. What is still unknown is kept as they said it and flagged. (Without `brands.json`, a name on no list is not asked about.)
- One they have told already is not asked for again: "You mentioned Metformin 500 mg. Is that for your diabetes, and do you take anything else for it?"

**Brand names are not in this repository**: the official list may be passed on within India only. To have them, download "Common Drug Codes for India
(Flat Files Package)" from https://www.nrces.in/services/national-releases, unpack it, and run `backend/build_medicines.py` as its first lines say. It makes `brands.json`
(68,740 brands and 183 more medicines), which git ignores. Without it everything works, for ingredient names only.

A doctor or pharmacist should check the lists before real use. Brand data: Common Drug Codes for India, C-DAC Pune (NRCeS), CC BY 4.0.

This product uses publicly available data from the U.S. National Library of Medicine (NLM), National Institutes of Health, Department of Health and
Human Services; NLM is not responsible for the product and does not endorse or recommend this or any other product.

Stress-test call: `python backend/stress_test.py pdf sheet.pdf` makes the sheet to read from. `python backend/stress_test.py dry <folder>` runs it as text on the real model: it uses your Sarvam credit (about 3 rupees).
