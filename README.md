# Tele-MER voice call (browser)

A voice agent that holds a Tele-Medical Examination in the browser, in English and Indian languages, with Sarvam only.
Open `architecture.html` for the block diagram.

## Start (Windows, Python 3.12)
1. Copy `.env.example` to `.env` and put your own Sarvam key after `SARVAM_API_KEY=`. Never commit `.env`.
2. Double-click `Start Tele-MER.bat`. The first time it installs what it needs. Chrome or Edge opens http://localhost:8771.
3. Press Start call and allow the microphone.

Mac or Linux: `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/python server.py`
Tests: `.venv\Scripts\python test_app.py`

Files: `script.txt` the challenge's questions; `form.py` the rules and what is asked next; `medicines.py` what a medicine is for; `prompts.py` what the model is
told; `server.py` the call; `index.html` the page; `test_app.py` tests (no key, no cost).

Logs: `calls/calls.csv` has one line a call. Each call has a folder: `log.jsonl` (every event, prompt, model output and
timing), `summary.json` (cost, API calls, delays), `report.json` (the medical report). They hold health answers: do not share them.

Noisy room: slide "Ignore sounds quieter than the line" until the bar passes the line only when you speak, or choose
Microphone > Hold to talk. After a change to the code the server restarts by itself; reload the page.

## The questions come from the document
Nothing that is asked or read out is typed into the code. After a change to the challenge document:

    .venv\Scripts\python read_document.py "C:\path\HACKATHON CHALLENGE.docx"     makes script.txt
    .venv\Scripts\python translate.py                                             makes languages\*.json (only what is missing)

The first run of translate.py also turns lines such as "Surgical: Procedure name, date" into spoken questions (languages/en-IN.json).
All these are plain text: read them, and correct them by hand where a native speaker would say it differently.

All 11 languages are prepared. The translations are machine-made: a native speaker should read each file in `languages` before real use.

## Medicines
`medicines.json` holds the medicines sold in India and what each treats. `build_medicines.py` made it, once, from official lists (links at its top);
the app looks medicines up in this file only and never online. A medicine that is never for the illness they named is asked about once, then flagged.
A name that is close to a known one ("Amlo Difeen") is flagged with the likely name, never changed. It has ingredient names only, no brands yet, and
a doctor or pharmacist should read it before real use.

This product uses publicly available data from the U.S. National Library of Medicine (NLM), National Institutes of Health, Department of Health and
Human Services; NLM is not responsible for the product and does not endorse or recommend this or any other product.

Stress-test call: `python stress_test.py pdf sheet.pdf` makes the sheet to read from. `python stress_test.py dry <folder>` runs it as text on the real model: it uses your Sarvam credit (about 3 rupees).
