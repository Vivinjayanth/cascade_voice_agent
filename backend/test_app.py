"""python backend/test_app.py - the form's rules, and whole calls against a pretend Sarvam on this computer (no key, no cost)."""
import asyncio
import base64
import copy
import json
import os
import re
import tempfile
import time
from datetime import date
from pathlib import Path
from types import SimpleNamespace

PAGE = int(os.getenv("TEST_PORT", "8778"))  # and the next one for the pretend Sarvam
os.environ["SARVAM_URL"] = f"http://127.0.0.1:{PAGE + 1}"
import aiohttp
from aiohttp import web

import brain
import call_log
import form
import medicines
import speech
import server

call_log.CALLS = Path(tempfile.mkdtemp())
call_log.api_key = server.api_key = lambda: "test"


# -- the form -------------------------------------------------------------------------------
def at(qid):
    """A form filled up to ``qid``, which has just been asked."""
    s = form.State()
    for i in s.form:
        if i.id == qid:
            break
        i.status, i.value = ("skipped", "") if i.only_if else ("done", "no" if i.id[0] in "QM" else "yes")
    s.asked(qid)
    return s


def test_one_kilogram_is_not_saved_and_the_real_weight_is():
    s = at("A7")
    assert "not possible" in s.apply({"a": {"A7": "1 kg"}}, "A7")[0] and s.next_id() == "A7"
    s.asked("A7")
    assert not s.apply({"a": {"A7": "97 kg"}}, "A7") and s.next_id() == "Q1"


def test_the_same_odd_value_twice_is_kept_and_flagged():
    s = at("A7")
    s.apply({"a": {"A7": "260 kg"}}, "A7"); s.asked("A7"); s.apply({"a": {"A7": "260 kg"}}, "A7")
    assert s.item("A7").value == "260 kg" and "unverified" in s.item("A7").flag


def test_a_complaint_or_a_request_for_a_person_is_no_answer_but_a_correction_in_it_counts():
    for act in ("complaint", "human", "repeat", "unclear", "question"):
        s = at("Q2"); s.item("A7").value = "70 kg"
        s.apply({"act": act, "a": {"Q2": "no", "A7": "97 kg"}}, "Q2")
        assert s.next_id() == "Q2" and s.item("A7").value == "97 kg" and s.item("A7").before == ["70 kg"]


def test_every_condition_question_is_asked_before_the_list_goes_on():
    s = at("Q2")
    s.apply({"a": {"Q2": "yes"}, "new": [{"card": "Diabetes", "name": "diabetes"}, {"card": "Thyroid Disorder", "name": "thyroid"}]}, "Q2")
    seen = []
    while s.next_id()[0] == "C":
        i = s.next_id(); seen.append(i); s.asked(i)
        s.apply({"a": {i: "told 1, last year, for 3 days"}, "skip": ["C1.5", "C1.6"] if i == "C1.3" else []}, i)
    assert seen == [f"C1.{n}" for n in range(1, 12) if n not in (5, 6)] + [f"C2.{n}" for n in range(1, 9)] and s.next_id() == "Q3"


def test_only_the_branch_that_applies_is_asked():
    def left(card, line, answer):
        s = at("Q2"); s.apply({"new": [{"card": card, "name": card}]}, "Q2")
        s.apply({"a": {f"C1.{line}": answer}}, f"C1.{line}")
        return [i.text.split(":")[0] for i in s.conditions[0].items if i.only_if and i.status == "open"]
    assert left("Diabetes", 3, "oral tablets")[0] == "Oral tablets" and "Insulin" not in left("Diabetes", 3, "oral tablets, no insulin")
    assert left("Diabetes", 3, "tablets and insulin")[:2] == ["Oral tablets", "Insulin"]
    assert left("Diabetes", 3, "insulin aur goli dono")[:2] == ["Oral tablets", "Insulin"]
    assert left("Hypertension", 4, "yes")[0] == "If yes" and "If no" not in left("Hypertension", 4, "yes")
    assert left("Hypertension", 4, "no")[0] == "If no"
    assert left("Kidney Stones", 2, "non-surgical") == ["Non-surgical"] and left("Kidney Stones", 2, "surgery") == ["Surgical"]
    assert left("Heart Attack / Coronary Artery Disease", 4, "two stents") == ["Stent/angioplasty"]
    assert len(left("Kidney Stones", 2, "don't know")) == 2  # not told: nothing is thrown away


def test_the_mistakes_of_the_call_of_22_dec():
    s = at("Q2")
    s.apply({"a": {"Q2": "yes"}, "new": [{"card": "Diabetes", "name": "diabetes", "told": {"1": "yes"}}]}, "Q2", "I have diabetes.")
    assert s.next_id() == "C1.1"  # "yes" is no type of diabetes
    s.apply({"a": {"C1.1": "type 2", "C1.2": "2010"}}, "C1.1"); s.asked("C1.3")
    s.apply({"a": {"C1.3": "insulin and oral tablet"}, "more": {"C1.3": "which one"}}, "C1.3", "I take insulin and oral tablet.")
    assert s.next_id() == "C1.4" and s.item("C1.5").status == "open"  # both are asked about
    s.asked("C1.4"); s.apply({"a": {"C1.4": "Metformin"}, "more": {"C1.4": "dose"}}, "C1.4")
    s.asked("C1.4"); s.apply({"a": {"C1.4": "500 mg twice a day"}}, "C1.4")
    assert s.item("C1.4").value == "Metformin; 500 mg twice a day"
    s = at("Q5")
    s.apply({"a": {"Q5": "yes"}}, "Q5")
    for _ in range(3):
        s.asked("Q5"); s.apply({"act": "unclear"}, "Q5")
    assert s.item("Q5").status == "unanswered" and "not which" in s.item("Q5").flag
    s = at("Q6")
    for _ in range(3):
        s.not_heard("Q6"); s.apply({"act": "unclear"}, "Q6"); s.asked("Q6")
    assert s.next_id() == "Q6"  # spoken over is not asked


def test_the_mistakes_of_the_second_call():
    s = at("Q4"); s.apply({"a": {"Q4": "no"}, "lang": "en-IN"}, "Q4", "No, I think you can switch to English.")
    assert s.next_id() == "Q4"
    s = at("A3"); s.apply({"a": {"A3": "Test Person 1 2 2001"}}, "A3", "Test Person 1 2 2001.")
    assert (s.item("A3").value, s.item("A4").value, s.next_id()) == ("Test Person", "2001-02-01", "A5")
    s = at("A3"); s.apply({"a": {"A3": "Test Person121985"}}, "A3", "Test Person121985"); assert s.item("A3").value == "Test Person"
    s = at("Q1"); s.item("A4").value = "2001-02-01"
    s.apply({"a": {"Q1": "yes"}, "new": [{"card": "Hypertension", "name": "BP"}]}, "Q1", "Hypertension.")
    s.asked("C1.1"); s.apply({"a": {"C1.1": "don't know"}}, "C1.1", "No, I was not talking with you. You can ignore that.")
    assert s.next_id() == "C1.1"
    assert s.apply({"a": {"C1.1": "1872"}}, "C1.1", "1872") and s.next_id() == "C1.1"
    s.apply({"a": {"C1.1": "2015"}}, "C1.1", "2015")
    assert s.apply({"a": {"C1.2": "27000"}}, "C1.2", "27000") and not s.apply({"a": {"C1.2": "180 by 90"}}, "C1.2", "180 by 90")
    s.apply({"a": {"C1.3": "140/90", "C1.4": "yes", "C1.5": "Losartan"}}, "C1.3", "140/90 and I take Losartan")
    assert s.next_id() == "C1.5" and "dosage" in s.item("C1.5").more
    s.asked("C1.5"); s.apply({"a": {"C1.5": "one tablet daily"}}, "C1.5", "one tablet daily")
    assert s.item("C1.5").value == "Losartan; one tablet daily" and s.next_id() == "C1.7"


def test_branches_of_the_other_cards():
    def left(card, answers, name=""):
        s = at("Q2"); s.apply({"new": [{"card": card, "name": name or card}]}, "Q2")
        for n, v in answers.items():
            s.apply({"a": {f"C1.{n}": v}}, f"C1.{n}")
        return [i.id[3:] for i in s.conditions[0].items if i.only_if and i.status == "open"]
    assert left("Gallbladder Stones / Liver Disease", {1: "gallstones, May 2018", 2: "surgical"}, "gallbladder stones") == ["3"]
    assert left("Gallbladder Stones / Liver Disease", {1: "fatty liver, 2020"}, "fatty liver") == ["5"]
    assert left("Kidney Disease / Prostate / UTI", {1: "enlarged prostate, 2019"}, "prostate") == ["3"]
    assert left("UNIVERSAL", {2: "outpatient"}, "leprosy") == ["4"] and left("UNIVERSAL", {2: "hospitalized"}, "leprosy") == ["3"]
    assert left("Tobacco / Smoking", {3: "still using"}) == [] and left("Tobacco / Smoking", {3: "stopped"}) == ["4"]
    s = at("A6"); s.apply({"a": {"A6": "5 feet 4 inches"}}, "A6", "5 feet 4 inches"); assert s.item("A6").value == "163 cm"
    s = at("Q2"); s.apply({"new": [{"card": "Diabetes", "name": "diabetes"}]}, "Q2"); s.apply({"a": {"C1.1": "type 2", "C1.2": "2017", "C1.3": "tablets"}}, "C1.1")
    s.apply({"a": {"C1.4": "500 mg twice a day"}}, "C1.4"); assert s.next_id() == "C1.4" and "name" in s.item("C1.4").more
    s.apply({"a": {"C1.4": "Metformin"}}, "C1.4"); assert s.item("C1.4").value == "500 mg twice a day; Metformin"


def test_a_no_to_what_was_not_asked_is_not_kept():
    s = at("Q5"); s.apply({"a": {"Q5": "no", "Q6": "no", "Q7": "yes", "D1": "yes"}}, "Q5", "no")
    assert s.next_id() == "Q6" and s.item("D1").status == "open" and s.item("Q7").value == "yes"


def test_a_yes_to_the_summary_is_not_lost():
    s = at("R1"); s.apply({"a": {"D1": "yes"}, "next": "END"}, "R1", "Yes, that is correct.")
    assert s.item("R1").value == "yes" and s.next_id() == "D1"  # the declaration itself is still asked
    s = at("R1"); s.apply({"act": "correct", "a": {"A7": "80 kg", "D1": "yes"}}, "R1", "My weight is 80.")
    assert s.item("A7").value == "80 kg" and s.next_id() == "R1"
    s = at("M1"); s.apply({"a": {"M1": "ಇಲ್ಲ"}}, "M1", "ಇಲ್ಲ."); assert s.item("M1").value == "no" and s.next_id() == "M2"
    s = at("Q3"); s.apply({"a": {"Q3": "नहीं, कुछ नहीं"}}, "Q3"); assert s.item("Q3").value.startswith("no,")


def test_a_no_to_the_summary_or_the_declaration():
    s = at("R1"); assert s.apply({"a": {"R1": "no"}, "next": "D1"}, "R1", "No, that is not right.") and s.next_id() == "R1"
    s.asked("R1"); s.apply({"a": {"A7": "80 kg"}}, "R1", "My weight is 80."); assert s.next_id() == "R1"
    s = at("R1"); s.apply({"a": {"R1": "no"}}, "R1", "No, nothing to add."); assert s.next_id() == "D1" and not s.flags
    s = at("D1"); s.apply({"a": {"D1": "no"}}, "D1", "No."); assert s.next_id() == "END" and s.flags


def bp(born="1988-03-12"):
    s = at("Q1"); s.item("A4").value = born
    s.apply({"a": {"Q1": "yes"}, "new": [{"card": "Hypertension", "name": "high blood pressure"}]}, "Q1", "Yes, BP.")
    return s


def line(s, text, card=""):
    return next(i for c in s.conditions if card in c.card for i in c.items if i.text.startswith(text))


def say(s, item, value, **k):
    s.asked(item.id)
    return s.apply({"a": {item.id: value}, **k}, item.id)


def test_an_answer_with_a_question_in_it_counts():
    got = {"act": "question", "a": {"Q15": "yes, some chest pain"}, "next": "Q15"}
    s = at("Q15"); assert "asked you something" in s.apply(got, "Q15", "...")[0] and s.unplaced == "some chest pain"
    s.place("Q15")  # the model named it neither the second time
    assert s.conditions[0].name == "some chest pain" and s.next_id() == "C1.1" and any("chest pain" in f for f in s.flags)
    s = at("Q15"); s.apply({**got, "new": [{"card": "UNIVERSAL", "name": "chest pain"}]}, "Q15", "...")
    assert not s.unplaced and s.conditions[0].name == "chest pain" and s.next_id() == "C1.1"
    s = at("Q15"); s.apply({"act": "question", "next": "Q15"}, "Q15", "..."); assert s.next_id() == "Q15"
    s = at("Q15"); s.apply({"a": {"Q15": "no"}}, "Q15", "No."); assert s.next_id() == "Q16" and not s.unplaced


def test_times_that_cannot_be():
    today = date.today()
    s = bp(); when = line(s, "When were you diagnosed")
    for wrong in ("1975", str(today.year + 1)):
        assert say(bp(), when, wrong), wrong
    s = bp(); assert not say(s, line(s, "When were"), "2018")
    last = "When was your last consultation"
    for wrong in (f"15 January {today.year + 1}", "next month", f"{today.year + 1}-01-15"):
        s = bp(); assert say(s, line(s, last), wrong), wrong
    for fine in ("last month", "last month, next visit next month", "2 weeks ago", "yesterday", f"January {today.year}"):
        s = bp(); assert not say(s, line(s, last), fine), fine
    s = at("Q1"); s.item("A4").value = "1988-03-12"
    s.apply({"a": {"Q1": "yes"}, "new": [{"card": "Hypertension", "name": "BP"}]}, "Q1", "BP since 2035"); assert s.next_id() == "C1.1"
    s = smoker(); quit = line(s, "If stopped"); assert say(s, quit, "2035") and quit.status == "open" and not quit.value
    assert not say(s, quit, "2022") and quit.value == "2022"
    much = "What is the quantity"
    for wrong in ("10 a day, 60 years", "ten a day for sixty years"):
        s = smoker(); assert say(s, line(s, much), wrong), wrong
    s = smoker(); assert not say(s, line(s, much), "10 a day for 6 years") and line(s, much).status == "done"
    s = bp(); assert not say(s, line(s, "If yes: Name"), "Amlodipine 2500 mg, once a day")
    s = bp(); pressure = line(s, "What is your most"); assert say(s, pressure, "1400 by 90") and not say(s, pressure, "140 by 90")


def test_a_birth_date_in_words():
    for said, kept in (("12th March 1988", "1988-03-12"), ("March 12, 1988", "1988-03-12"), ("12/3/1988", "1988-03-12"), ("1988-03-12", "1988-03-12")):
        s = at("A4"); assert not s.apply({"a": {"A4": said}}, "A4", "...") and s.item("A4").value == kept
    for said in ("30th February 1988", "1988-02-30"):
        s = at("A4"); assert "no such day" in s.apply({"a": {"A4": said}}, "A4", "...")[0]
    s = at("A4"); assert "was not heard" in s.apply({"a": {"A4": "1988"}}, "A4", "...")[0]


def smoker():
    s = at("Q20"); s.item("A4").value = "1988-03-12"
    s.apply({"a": {"Q20": "smoked cigarettes in the past, quit now"}, "new": [{"card": "Tobacco / Smoking", "name": "smoking", "told": {"1": "cigarettes", "2": "smoked in the past", "3": "quit now"}}]}, "Q20", "...")
    return s


def test_what_is_missing_is_asked_for():
    s = smoker(); much = line(s, "What is the quantity")
    assert s.next_id() == much.id  # words without a number do not answer "how many"
    s.apply({"a": {much.id: "smoked cigarettes in the past"}}, "Q20", "..."); assert not much.value
    say(s, much, "10 a day"); assert s.next_id() == much.id and much.more == "for how many years"
    say(s, much, "six years"); assert much.value == "10 a day; six years" and much.status == "done" and not much.flag
    for first, more, then, kept in (("2021", "for how long", "three days", "2021; three days"), ("three days", "when it was", "2021", "three days; 2021"), ("2021", "for how long", "don't know", "2021; for how long: don't know")):
        s = bp(); say(s, line(s, "Have you ever been hosp"), "yes"); stay = line(s, "If yes: When")
        say(s, stay, first); assert stay.more == more and stay.status == "open", first
        say(s, stay, then); assert stay.value == kept and stay.status == "done", stay.value
    s = bp(); say(s, line(s, "Have you ever been hosp"), "yes"); stay = line(s, "If yes: When")
    say(s, stay, "2021"); say(s, stay, "in 2021"); assert stay.status == "done" and "how long" in stay.flag  # never a third time
    for text, value, want in (
        ("If yes: When and for how many days?", "in 2021, for 3 days", ""), ("If hospitalized, how many days were you hospitalized?", "3", ""),
        ("If hospitalized, how many days were you hospitalized?", "about a week", ""), ("Were you hospitalized? If yes, for how many days?", "no", ""),
        ("Were you hospitalized? If yes, for how many days?", "yes", "for how long"), ("Surgical: Date and hospitalization duration.", "June 2018, three days", ""),
        ("Surgical: Date and hospitalization duration.", "June 2018", "for how long"), ("If yes: When and what were the results?", "2023, all normal", ""),
        ("What symptoms do you experience?", "sneezing", ""), ("If yes: When and for how many days?", "don't remember", ""),
        ("Insulin: Type, units per day and frequency.", "Lantus, 12 units at night", ""), ("If yes: When and for how many days?", "2019 June, day care", "")):
        assert form.lacks(text, value) == want, (text, value, form.lacks(text, value))


def test_a_no_against_what_they_told_is_checked_once():
    s = bp(); say(s, line(s, "Have you ever been hosp"), "yes"); say(s, line(s, "If yes: When"), "2021, three days")
    for again, value in (("no", "no"), ("yes, the hospital stay", "yes, the hospital stay")):
        t = copy.deepcopy(s); q = t.item("Q17")
        for i in t.all_items():
            if i.id != "Q17" and i.status == "open" and i.id[0] in "ACQ" and i.id not in ("Q18", "Q19", "Q20", "Q21"):
                i.status = "skipped"
        t.asked("Q17"); told = t.apply({"a": {"Q17": "no"}}, "Q17", "No.")
        assert "a hospital stay for high blood pressure" in told[0] and t.next_id() == "Q17"
        t.asked("Q17"); assert not t.apply({"a": {"Q17": again}}, "Q17", "...") and q.value == value and q.status == "done"
        assert bool(q.flag) == (again == "no")
    s = at("Q17"); assert not s.apply({"a": {"Q17": "no"}}, "Q17", "No.") and s.item("Q17").status == "done"  # nothing told: nothing to check
    s = bp(); say(s, line(s, "Have you ever been hosp"), "no"); s.asked("Q17"); assert not s.apply({"a": {"Q17": "no"}}, "Q17", "No.")


def test_an_illness_named_with_a_medicine_gets_its_questions():
    said = {"Q16b": "Amlodipine for blood pressure, Metformin for sugar"}
    s = bp(); s.item("Q2").value, s.item("Q2").status = "no", "done"; s.item("Q16").value, s.item("Q16").status = "yes", "done"
    s.asked("Q16b"); s.apply({"a": said}, "Q16b", "..."); assert s.unplaced == "sugar"
    s.apply({"a": said, "new": [{"card": "Diabetes", "name": "diabetes"}]}, "Q16b", "...")
    assert not s.unplaced and s.conditions[1].card == "Diabetes" and s.item("Q2").value.startswith("yes") and s.item("Q2").before == ["no"]
    s = at("M3"); s.apply({"a": {"M3": "yes, sugar since 2020"}}, "M3", "..."); assert s.unplaced
    s.place("M3"); assert any("sugar" in f for f in s.flags) and not s.unplaced
    s = bp(); s.asked("Q16b"); s.apply({"a": {"Q16b": "Amlodipine for blood pressure"}}, "Q16b", "..."); assert not s.unplaced


def test_the_mistakes_of_the_stress_call():
    """22 December, evening: each of these went wrong in a real call."""
    # A sentence that is not finished is waited for; a short full answer is not.
    for t in ("Metformin for my.", "I had diabetes from.", "Same, 140 by.", "My name is", "I was hospitalized for around.", "It was basically paracetamol's and.", "it occurred during the second.",
              "I was in home quarantine for 2 weeks and I didn't.", "Ah, nahi nahi, mujhe.", "ನನಗೆ ಶುಗರ್ ಇದೆ ಮತ್ತು"):
        assert form.unfinished(t), t
    for t in ("Ah yes, it is.", "No.", "No, I didn't.", "Yes, in 2021.", "Nahi, aisa kuch nahi.", "I take it once a day.", "Ravi Kumar.", "ಇಲ್ಲ, ಏನೂ ಆಗಿಲ್ಲ."):
        assert not form.unfinished(t), t
    # "Blood sugar" is not "blood pressure".
    s = bp(); s.item("Q16").value, s.item("Q16").status = "yes", "done"; s.asked("Q16b")
    s.apply({"a": {"Q16b": "Amlodipine for hypertension, Metformin for blood sugar"}}, "Q16b", "..."); assert s.unplaced == "blood sugar"
    # ... and it counts whatever had been asked.
    s = bp(); s.asked("C1.7"); s.apply({"a": {}, "note": "x"}, "C1.7", "Metformin is for my sugar tablet."); assert s.unplaced == "sugar"
    for t in ("I take Amlodipine 5 mg for my blood pressure.", "I take Amlodipine for 5 years.", "The tablets are for my wife."):
        s = bp(); s.asked("C1.7"); s.apply({"a": {}}, "C1.7", t); assert not s.unplaced, t
    # Diabetes gets the questions about diabetes, whatever card the model picks.
    s = at("M3"); s.apply({"a": {"M3": "I had diabetes"}, "new": [{"card": "Hormonal Disorders (PCOS/PCOD, Adrenal or Pituitary)", "name": "diabetes"}]}, "M3", "...")
    assert s.conditions[0].card == "Diabetes"
    s = at("Q15"); s.apply({"a": {"Q15": "yes"}, "new": [{"card": "UNIVERSAL", "name": "chest pain"}]}, "Q15", "..."); assert s.conditions[0].card == "UNIVERSAL"
    # A correction is not a symptom: nothing is made up, and the question is asked again.
    s = at("Q15"); s.apply({"a": {"Q15": "ongoing, not resolved"}}, "Q15", "..."); assert not s.unplaced and s.next_id() == "Q15"
    assert form.CORRECTS.search("ಹೊಟ್ಟೋಗಿದೆ ಅಂದಿದ್ದು ಮುಗಿದೋಗಿದೆ") and form.CORRECTS.search("Hey, I said Metformin.") and not form.CORRECTS.search("No, nothing like that.")
    # "I fell from my bike" is a yes, and its follow-ups are asked.
    s = at("Q10"); s.apply({"a": {"Q10": "bike fall in 2019"}}, "Q10", "..."); assert s.unplaced == "bike fall in 2019" and s.item("Q10").value.startswith("yes")
    s = at("Q10"); s.apply({"a": {"Q10": "bike fall in 2019"}, "new": [{"card": "Fractures / Ligament Tears / Accidents", "name": "bike fall"}]}, "Q10", "..."); assert s.next_id()[:2] == "C1" and not s.unplaced
    s = at("Q10"); s.apply({"a": {"Q10": "I don't think so"}}, "Q10", "..."); assert s.next_id() == "Q11"
    # Asking back does not use up the tries of a question, and never goes on for ever.
    s = bp(); stay = line(s, "Have you ever been hosp")
    for act in ("repeat", "complaint", "repeat"):
        say(s, stay, "", act=act)
    assert stay.status == "open"
    for _ in range(4):
        say(s, stay, "", act="repeat")
    assert stay.status == "unanswered"
    # "In 2021" to "When was that?" says that it did happen.
    say(s, line(s, "If yes: When and"), "in 2021, for 3 days"); assert stay.value == "yes" and stay.status == "done"
    s.item("Q17").status = "open"; assert "hospital stay" in say(s, s.item("Q17"), "no")[0]
    # "Not taking any", with the no at the end.
    s = at("Q15"); s.apply({"a": {"Q15": "yes"}, "new": [{"card": "UNIVERSAL", "name": "stomach pain"}]}, "Q15", "...")
    drugs = line(s, "What medications"); say(s, drugs, "ಯಾವುದೂ ತೆಗೆದುಕೊಳ್ಳುತ್ತಿಲ್ಲ", more={drugs.id: "dosage"}); assert drugs.status == "done" and not drugs.more
    s = at("Q3"); s.apply({"a": {"Q3": "ಗೊತ್ತಿಲ್ಲ"}}, "Q3", "..."); assert s.item("Q3").value == "don't know"


def test_the_mistakes_of_the_five_minute_call():
    """22 December, 23:05. The model turned "1 1 2001" into 1991, and then into November."""
    for said, day in {"1 1 2001.": "2001-01-01", "my date of birth is one one two thousand one": "2001-01-01", "12th March 1988": "1988-03-12", "twenty five twelve nineteen ninety one": "1991-12-25",
                      "3/4/1990": "1990-04-03", "two thousand one": "", "I was born in 2001": "", "one tablet twice a day": ""}.items():
        assert form.said_date(said) == day, (said, form.said_date(said))
    s = at("A4"); s.apply({"a": {"A4": "1991-01-01"}}, "A4", "1 1 2001."); assert s.item("A4").value == "2001-01-01"
    # Put right later: what no longer fits is asked again.
    s = bp("1991-01-01"); s.item("A4").status = "done"; when = line(s, "When were you diagnosed"); assert not say(s, when, "1998")
    readings = line(s, "What were your blood"); s.asked(readings.id)
    p = s.apply({"act": "correct", "a": {"A4": "1991-01-01"}}, readings.id, "Hey, my date of birth is one one two thousand one.")
    assert s.item("A4").value == "2001-01-01" and "not born yet" in p[0] and s.next_id() == when.id and not when.value
    s = bp(); r = line(s, "What is your most recent blood"); assert "cannot be a blood pressure" in say(s, r, "140 by 9")[0]
    assert not say(s, r, "140 by 90") and r.value == "140 by 90"
    s = bp(); last = line(s, "When was your last consultation"); s.asked(last.id)
    assert "not clear" in s.apply({"a": {last.id: "don't know"}, "lang": "en-IN"}, last.id, "Amanthago.")[0] and last.status == "open"
    s.apply({"a": {last.id: "don't know"}, "lang": "en-IN"}, last.id, "I don't know."); assert last.status == "done"
    assert not medicines.doubts("Metformin and Glycomet for glycemic, and more") and not form.unfinished("AT.")
    # Asked about the medicine because of our doubt: the missing dose is still asked for.
    s = bp(); drug = line(s, "If yes: Name"); say(s, drug, "Metformin"); say(s, drug, "Metformin"); assert drug.more and drug.status == "open"


def test_medicines_are_checked_against_the_official_lists():
    names = medicines.common(); assert len(names) == 50 and max(map(len, names)) <= 64 and {"Metformin", "Amlodipine", "Telmisartan", "Cetirizine", "Pantoprazole", "Thyroxine", "Insulin"} <= set(names)
    assert "Diabetes" in medicines.cards("metformin") and "Hypertension" in medicines.cards("amlodipine") and not medicines.telling("paracetamol")
    s = bp(); drug = line(s, "If yes: Name")
    asked = say(s, drug, "Metformin 500 mg twice a day")[0]; assert "Metformin was heard" in asked and "iabetes" not in asked and drug.status == "open"
    assert not say(s, drug, "Metformin 500 mg twice a day") and drug.status == "done" and any("Metformin" in f for f in s.flags)
    assert any("They named Metformin" in r for r in s.report()["needs_review"])
    for told in ("Amlodipine 5 mg once a day", "Telmisartan 40 mg daily", "Metoprolol 50 mg twice a day", "Paracetamol 500 mg once a day", "some green tablet, 1 daily"):
        s = bp(); assert not say(s, line(s, "If yes: Name"), told), told
        assert not any("They named" in r for r in s.report()["needs_review"]), told
    s = bp(); drug = fill(s, "If yes: Name"); assert "I heard Amlodipine. Is that right" in say(s, drug, "Amlo Difeen, 5 mg, once a day")[0] and drug.status == "open"

    assert "acetaminophen" in medicines.TABLE["paracetamol"]["also"] and "acetaminophen" not in medicines.TABLE
    every = [n for n, m in medicines.TABLE.items() for n in [n, *m.get("also", [])]]; assert len(every) == len(set(every))  # one medicine, one entry


def test_a_medicine_brings_up_an_illness_nobody_told_of():
    def takes(what):
        s = at("M1"); s.apply({"a": {"M1": "yes"}}, "M1", "Yes."); s.asked("M1a"); s.apply({"a": {"M1a": what}}, "M1a", "..."); return s
    s = takes("Metformin 500 mg twice a day"); q = s.next_id()
    assert "Metformin. Have you ever been diagnosed with diabetes?" in s.item(q).text and form.is_question(s.item(q).text)
    s.asked(q); s.apply({"a": {q: "yes"}}, q, "Yes."); assert s.conditions[0].card == "Diabetes" and s.next_id() == "C1.1" and s.item("Q2").before == ["no"]
    s = takes("Metformin 500 mg twice a day"); s.asked(q); s.apply({"a": {q: "no"}}, q, "No."); assert s.next_id() == "M2" and not s.conditions
    assert any("They named Metformin" in r for r in s.report()["needs_review"])
    for plain in ("Paracetamol 500 mg once a day", "Pantoprazole 40 mg daily", "a green tablet, 1 daily"):
        assert takes(plain).next_id() == "M2", plain
    s = bp(); s.item("Q2").status = "open"; s.asked("C1.7"); s.apply({"a": {}, "note": "takes Metformin"}, "C1.7", "..."); assert not s.wondered  # Q2 will ask
    if "glycomet" in medicines.NAMES:  # only where the brand list was built
        assert "Glycomet" in takes("Glycomet 500 mg twice a day").item(q).text
        assert medicines.named("Telma H once a day, and Ecosprin 75") == ["telma h", "ecosprin"] and medicines.cards("thyronorm") == medicines.cards("thyroxine")
        talk = " ".join(form.ENGLISH | form.SHORT_NAMES) + " haan nahi subah shaam raat khana goli dawa roz lena mera sugar bp tablet beligge ratri oota maatre once twice daily after food morning night half one two"
        assert not medicines.named(talk), medicines.named(talk)


def answer(s, got, said, **k):
    """The question on the table is asked, and answered with ``said``, which the model reads as ``got``."""
    i = s.next_id(); s.asked(i)
    return s.apply({"act": "answer", "a": {} if got is None else {i: got}, "lang": "en-IN", **k}, i, said)


def fill(s, upto):
    """Everything before the line that begins with ``upto`` is answered."""
    while not (i := s.item(s.next_id())).text.startswith(upto):
        i.asks, i.value, i.status = 1, "yes" if "regular medication" in i.text else "oral tablets" if "managing it" in i.text else "2019", "done"
        s._follow_on(); s._told_medicine()
    return i


def test_they_need_not_answer():
    """A refusal is no yes and no no: asked about once, kind, then noted for a person."""
    for q, card in (("Q1", ""), ("A7", ""), ("C1.1", "bp")):
        for reading in ({"act": "refuse"}, {"a": {q: "does not want to answer"}}, {"a": {q: "yes"}}, {"a": {q: "prefers not to say"}}, {"act": "unclear"}, {}):
            s = bp() if card else at(q); s.asked(q)
            p = s.apply(dict(reading), q, "I don't want to answer that."); assert "insurance application" in p[0] and s.next_id() == q and not s.item(q).value, (q, reading)
            t = copy.deepcopy(s); t.asked(q); assert not t.apply({"a": {q: "yes"}}, q, "Yes, that's fine.") and t.item(q).status == "refused" and not t.item(q).value  # yes, note it
            assert t.next_id() != q and any("declined to answer" in r for r in t.report()["needs_review"]) and not t.item(q).before
            t = copy.deepcopy(s); t.asked(q); t.apply(dict(reading), q, "I said I'd rather not say."); assert t.item(q).status == "refused"
            t = copy.deepcopy(s); t.asked(q); assert "willing" in t.apply({"a": {q: "no"}}, q, "No, I will answer.")[0] and t.next_id() == q and not t.item(q).value
    t.asked(q); t.apply({"a": {q: "2018"}}, q, "In 2018."); assert t.item(q).value == "2018" and t.item(q).status == "done"
    s = at("Q1"); s.apply({"act": "refuse"}, "Q1", "I'd rather not say"); s.asked("Q1")
    s.apply({"a": {"Q1": "yes"}, "new": [{"card": "K1", "name": "high BP"}]}, "Q1", "Yes, I have high BP."); assert s.next_id() == "C1.1" and s.conditions[0].card == "Hypertension"
    s = at("Q3"); s.item("Q2").asks, s.item("Q2").status, s.item("Q2").flag = 2, "refused", form.DECLINED  # said later after all
    s.apply({"act": "correct", "a": {"Q2": "no", "Q3": "no"}}, "Q3", "No, and no to the one before."); assert s.item("Q2").value == "no" and s.item("Q2").before == [form.DECLINED] and not s.item("Q2").flag
    s = at("Q16"); s.apply({"act": "refuse"}, "Q16", "I'd rather not say"); s.asked("Q16"); s.apply({"act": "refuse"}, "Q16", "I'd rather not say"); assert s.next_id() == "Q17"  # nor what comes after a yes
    s = at("A2"); s.apply({"act": "refuse"}, "A2", "I'd rather not say"); s.asked("A2"); s.apply({"act": "refuse"}, "A2", "I'd rather not say"); assert s.ended
    for t in ("मैं नहीं बताना चाहता", "nahi bataunga", "ನಾನು ಹೇಳಲ್ಲ", "I'd rather not say", "skip this question", "I will not tell you"):
        assert form.REFUSES.search(t), t
    for t in ("uh, did you skip the question?", "I don't know what to say", "I don't want to continue this call", "the doctor did not tell me", "I would not say it hurts much, just a little", "I don't take anything"):
        assert not form.REFUSES.search(t), t


def test_a_medicine_that_is_not_recognised_is_asked_about():
    if "glycomet" not in medicines.NAMES:
        return  # without the list of brands nobody can tell
    def start():
        s = at("M1"); s.apply({"a": {"M1": "yes"}}, "M1", "Yes."); return s, s.item("M1a")
    s, d = start(); p = answer(s, "udarapa 5 mg once a day", "udarapa 5 mg once a day"); assert "I heard Udarapa. Could you please say the name again, or spell it" in p[0] and d.status == "open"
    t = copy.deepcopy(s); d = t.item("M1a"); p = answer(t, "Dolo", "D O L O"); assert "I heard Dolo. Is that right" in p[0]; p = answer(t, "yes", "Yes."); assert not p and d.value == "Dolo 5 mg once a day" and d.status == "done" and not d.flag and d.before == ["heard as: udarapa 5 mg once a day"], (p, d)
    t = copy.deepcopy(s); d = t.item("M1a"); assert not answer(t, "udarapa", "I said udarapa.") and d.value == "Udarapa 5 mg once a day" and "on no list" in d.flag and t.next_id() == "M2", d
    t = copy.deepcopy(s); d = t.item("M1a"); answer(t, "Metformin 500 mg twice a day", "Metformin 500 mg twice a day"); assert d.value == "Metformin 500 mg twice a day" and "diabetes" in t.item(t.next_id()).text
    for heard, meant in (("glyco met", "Glycomet"), ("ecospirin", "Ecosprin"), ("telmaa", "Telma"), ("thyro norm", "Thyronorm"), ("lozartan", "Losartan"), ("metaformin", "Metformin"), ("glime pride", "Glimepiride"), ("ग्लाइकोमेट", "Glycomet")):
        s, d = start(); assert f"I heard {meant}. Is that right" in answer(s, heard + " 50 mg daily", heard + " 50 mg daily")[0], heard
        t = copy.deepcopy(s); d = t.item("M1a"); assert not answer(t, None, "Yes.") and meant in d.value and "50 mg" in d.value and d.status == "done" and not d.flag, (heard, d)
        d = s.item("M1a"); assert "spell" in answer(s, "no", "No.")[0] and d.status == "open", heard
    for fine in ("Glycomet 500 mg twice a day", "a green tablet, 1 daily", "sleeping tablet, one at night", "don't know the name", "Paracetamol 500 mg, occasionally"):
        s, d = start(); assert not answer(s, fine, fine), fine
    # Told together with an illness, whose questions come first: flagged, for a "yes" would answer the wrong question.
    s, d = start(); answer(s, "ecospirin 75 mg daily", "ecospirin 75 mg daily for my asthma", new=[{"card": "K8", "name": "asthma"}]); assert s.next_id() == "C1.1" and not d.check and "ecosprin" in d.flag
    # Spelled: read back once, in any of these ways.
    for said in ("It is D O L O 650, once a day", "डी ओ एल ओ 650, once a day", "ಡಿ ಓ ಎಲ್ ಓ 650, once a day"):
        s, d = start(); assert "I heard Dolo. Is that right" in answer(s, "Dolo 650, once a day", said)[0], said
        assert not answer(s, "yes", "Yes, right.") and d.value == "Dolo 650, once a day" and d.status == "done", (said, d)
    assert speech.spelled("मेरा बी पी हाई है") == speech.spelled("5 mg, B P") == [] and speech.roman("डोलो") == speech.roman("ಡೋಲೋ") == "dolo"


def test_a_medicine_told_before_is_not_asked_for_again():
    s = bp(); s.item("Q2").value, s.item("Q2").status = "no", "done"; drug = fill(s, "If yes: Name")
    answer(s, "Metformin 500 mg twice a day", "Metformin 500 mg twice a day"); answer(s, "Metformin 500 mg twice a day", "Metformin 500 mg twice a day"); assert drug.status == "done" and s.flags
    q = fill(s, "You mentioned Metformin"); s.asked(q.id); s.apply({"a": {q.id: "yes"}}, q.id, "Yes."); assert s.conditions[1].card == "Diabetes"
    line2 = fill(s, "Oral tablets"); assert s.script(line2.id) == "You mentioned Metformin 500 mg twice a day. Is that for your diabetes, and do you take anything else for it?" and form.is_question(s.script(line2.id))
    for said, got, kept in (("Yes.", None, "Metformin 500 mg twice a day"), ("Yes, nothing else.", "yes, nothing else", "Metformin 500 mg twice a day"),
                            ("Yes, and Glimepiride 1 mg daily.", "yes, Glimepiride 1 mg daily", "Metformin 500 mg twice a day; Glimepiride 1 mg daily")):
        t = copy.deepcopy(s); assert not answer(t, got, said); d, b = t.item(line2.id), t.item(drug.id)
        assert d.value == kept and d.status == "done" and b.status == "open" and not b.value and b.before == ["Metformin 500 mg twice a day"] and not any("not usually" in f for f in t.flags), (d, b, t.flags)
        assert t.next_id() == b.id and "for your high blood pressure" in t.script(b.id)
        assert not answer(t, "Amlodipine 5 mg once a day", "Amlodipine 5 mg once a day") and b.value.startswith("Amlodipine") and t.next_id()[:2] == "C2"
    t = copy.deepcopy(s); answer(t, "no, I take Glimepiride 1 mg daily", "No, I take Glimepiride 1 mg daily"); assert "Glimepiride" in t.item(line2.id).value and t.item(drug.id).value.startswith("Metformin")
    t = copy.deepcopy(s); answer(t, "no", "No."); assert t.next_id() == line2.id and t.item(line2.id).asks == 1 and not t.item(line2.id).ask_as


def test_more_illnesses_are_asked_about():
    def after(what):
        s = at("M1"); s.apply({"a": {"M1": "yes"}}, "M1", "Yes."); answer(s, what, what); return s
    for drug, illness in {"Levetiracetam 500 mg twice a day": "epilepsy or fits", "Sertraline 50 mg daily": "mental health", "Clopidogrel 75 mg daily": "heart", "Tamoxifen 20 mg daily": "cancer", "Thyroxine 50 mcg daily": "thyroid"}.items():
        s = after(drug); assert illness in s.item(s.next_id()).text and form.is_question(s.item(s.next_id()).text), (drug, s.item(s.next_id()).text)
    s = after("Sertraline 50 mg daily"); answer(s, "yes", "Yes."); assert s.conditions[0].card == "Mental Health Conditions" and s.conditions[0].name == "mental health condition"


def test_cards_by_code():
    for card in ("K5", "k5", "K5 Diabetes", "Diabetes", "diabetes"):
        assert form.card_of(card) == "Diabetes"
    assert form.card_of("K0") == form.card_of("K99") == form.card_of("Leprosy") == form.card_of(None) == "UNIVERSAL" and len(form.CODES) == len(form.CARDS)
    s = at("Q3"); s.apply({"a": {"Q3": "yes"}, "new": [{"card": "K5", "name": "asthma"}]}, "Q3", "Yes, asthma."); assert s.conditions[0].card.startswith("Asthma")  # the name puts a wrong code right
    assert f"{form.CODE_OF['Diabetes']} Diabetes" in brain.SYSTEM


def test_sentences_that_go_on_and_dates_in_every_form():
    for t in ("I take", "I have been taking", "Metformin a n d", "Metformin A.N.D.", "मुझे शुगर है और।", "मला शुगर आहे आणि", "எனக்கு சர்க்கரை ஆனால்", "నాకు షుగర్ ఉంది కానీ", "എനിക്ക് ഷുഗർ ഉണ്ട് പക്ഷേ",
              "আমার সুগার আছে কিন্তু", "મને સુગર છે અને", "ਮੈਨੂੰ ਸ਼ੂਗਰ ਹੈ ਅਤੇ", "ମୋର ସୁଗାର ଅଛି ଏବଂ"):
        assert form.unfinished(t), t
    for t in ("My blood group is A.", "Yes, I take.", "Yes, I have been taking.", "I think so.", "এটা দরকার"):
        assert not form.unfinished(t), t
    assert set(speech.GOES_ON) == set(brain.LANGS) and all(speech.GOES_ON.values())
    for t in ("5 3 2001", "5th March 2001", "fifth March two thousand one", "5 March 01", "05032001", "2001-03-05", "5 मार्च 2001", "५ मार्च २००१", "ಮಾರ್ಚ್ 5 2001", "15 March 2001, sorry, 5 March 2001", "5 March 2001, not 5 March 1991"):
        assert form.said_date(t) == "2001-03-05", (t, form.said_date(t))
    assert form.said_date("25 12 90") == "1990-12-25" and form.said_date("5 March 2001, no, 2002") == form.said_date("120 80 90") == ""


def test_the_blunders_of_the_first_call_on_pipecat():
    # A list always listened for turned a short "male" into a medicine; one word is no change of language, two are.
    b = brain.Brain("", SimpleNamespace(add=lambda *a, **k: None)); b.current = "A5"; assert b.listen_for() is None
    b.current = "M1a"; assert len(b.listen_for()) == 50
    b.current = "Q3"
    for lang, text, now in (("hi-IN", "नहीं", "en-IN"), ("hi-IN", "नहीं", "en-IN"), ("hi-IN", "नहीं है", "hi-IN"), ("en-IN", "No.", "hi-IN"), ("en-IN", "No, nothing.", "hi-IN"), ("en-IN", "Aapko samajh nahi aata", "hi-IN"),
                            ("en-IN", "I don't have it", "en-IN"), ("kn-IN", "ಇಲ್ಲ", "en-IN"), ("kn-IN", "ನನಗೆ ಇಲ್ಲ", "kn-IN")):
        b.follow_language(lang, text); assert b.lang == now, (text, b.lang)
    b.current = "A3"; b.follow_language("hi-IN", "रवि राव"); assert b.lang == "kn-IN"  # a name has no language
    # She waits: longest for a sentence that is not finished, not at all after a plain no.
    b.current = "Q3"; assert b.wait_after("No, nothing.") == 0 < b.wait_after("I had some cough") < b.wait_after("Yes.") < b.wait_after("I take medicine for my")
    b.current = "M1a"; assert b.wait_after("Dolo 650") == brain.LONG_WAIT

    # "Okay" is no yes to a list of illnesses; and a "yes" that was misheard is taken back in one go.
    s = at("Q5"); s.asked("Q5"); s.apply({"a": {"Q5": "yes"}}, "Q5", "Okay."); assert s.item("Q5").status == "open" and not s.item("Q5").value
    for act, said, a in (("unclear", "Nahi nahi bola maine.", {}), ("correct", "No, I said I don't have any of those conditions. I think you misheard it.", {"C1.11": "yes"}), ("answer", "No.", {"Q5": "no"})):
        s = at("Q5"); s.asked("Q5"); s.apply({"a": {"Q5": "yes"}}, "Q5", "Yes."); assert s.item("Q5").more
        s.asked("Q5"); s.apply({"act": act, "a": a}, "Q5", said); assert s.item("Q5").value == "no" and s.item("Q5").status == "done" and s.next_id() == "Q6", (said, s.item("Q5"))
    for said in ("No, why do you ask that?", "No, my weight is wrong", "No, I want to answer my gender first."):
        s = at("Q5"); s.asked("Q5"); s.apply({"act": "unclear"}, "Q5", said); assert not s.item("Q5").value, said
    s = at("Q5"); s.asked("Q5"); assert "want to end the call" in s.apply({"act": "refuse"}, "Q5", "I don't want to talk with you, yaar.")[0] and s.item("Q5").status == "open"
    s = at("Q5"); s.asked("Q5"); s.apply({"act": "refuse"}, "Q5", "Na bolat."); assert not s.item("Q5").declined

    # Questions to her are no failed tries, and a line about themselves can be gone back to.
    s = at("A5"); g = s.item("A5"); tries = g.tries
    for said in ("Why are you saying sorry for this?", "No, why are you sorry for my date of birth?"):
        s.asked("A5"); s.apply({"act": "unclear", "a": {"A5": "why"}}, "A5", said); assert g.status == "open" and g.tries == tries and not g.value
    s.asked("A5"); s.apply({"a": {"A5": "Amlokind"}}, "A5", "Amlokind."); assert not g.value
    g.status = "unanswered"; assert s.next_id() == "A6"; s.asked("A6")
    s.apply({"a": {"A6": "no, answer gender first"}}, "A6", "No, I want to answer my gender first."); assert s.next_id() == "A5" and not s.item("A6").odd
    s.asked("A5"); s.apply({"a": {"A5": "male"}}, "A5", "Male."); assert s.next_id() == "A6"

    # Height told where weight is asked is not the weight; "67 feet" may be 6 feet 7.
    s.asked("A6"); assert "6 feet 7 inches" in s.apply({"act": "unclear"}, "A6", "I am around 67 feet.")[0] and not s.item("A6").value
    s.item("A6").status = "unanswered"; s.asked("A7")
    s.apply({"a": {"A7": "183 cm (5 feet 27 inches)"}}, "A7", "Right, so I am around one eighty three centimeters, five feet and twenty seven inch.")
    assert s.item("A6").value.startswith("183 cm") and not s.item("A7").value and s.next_id() == "A7", (s.item("A6"), s.item("A7"))
    s.asked("A7"); s.apply({"a": {"A7": "72 kg"}}, "A7", "72 kilos"); assert s.item("A7").value == "72 kg"
    s = at("A6"); s.asked("A6"); s.apply({"a": {"A6": "5 feet 7 inches"}}, "A6", "Five feet seven"); assert s.item("A6").value == "170 cm"

    # What the model makes up for lines nobody asked yet, and blood pressure told in words.
    s = at("Q1"); s.asked("Q1"); s.apply({"a": {"Q1": "yes, high blood pressure"}, "new": [{"card": "K1", "name": "hypertension", "told": {"1": "high blood pressure"}}]}, "Q1", "Yes, I have high blood pressure.")
    assert s.next_id() == "C1.1"; s.apply({"a": {"C1.2": "high blood pressure at diagnosis"}}, "Q1", "Yes, I have high blood pressure."); assert not s.item("C1.2").value
    s.asked("C1.1"); s.apply({"a": {"C1.1": "2019", "C1.2": "150 by 95"}}, "C1.1", "In 2019, it was one fifty by ninety five."); assert s.item("C1.2").value == "150 by 95"
    s.asked("C1.3"); assert "not a blood pressure" in s.apply({"a": {"C1.3": "three ninety six by one lakh"}}, "C1.3", "It was three ninety six by one lakh.")[0] and not s.item("C1.3").value
    for t, d in {"one twenty by eighty": "120 by 80", "one twenty eighty": "120 80", "one hundred and thirty over ninety": "130 over 90", "one eighty three": "183", "one oh": "1 oh", "no one": "no 1", "one zero five": "105"}.items():
        assert speech.digits(t) == d, (t, speech.digits(t))

    # COVID told at the question about ear, nose and eyes: its own questions, then that one once more.
    s = at("Q4"); s.asked("Q4"); s.apply({"a": {"Q4": "yes, COVID"}, "new": [{"card": "K35", "name": "COVID-19", "told": {"1": "COVID-19, 3 years ago"}}]}, "Q4", "Je COVID hoto."); assert s.next_id() == "C1.1" and not s.item("C1.1").value
    for i in s.conditions[0].items:
        i.status = "done"
    assert s.next_id() == "Q4" and s.script("Q4"); s.asked("Q4"); s.apply({"a": {"Q4": "no"}}, "Q4", "No."); assert s.item("Q4").value == "no" and s.next_id() == "Q5"

    # Two medicines, one of them spelled: the other one stays.
    if "folitrax" in medicines.NAMES:
        s = at("M1"); s.apply({"a": {"M1": "yes"}}, "M1", "Yes."); d = s.item("M1a")
        assert "I heard Folitrax" in answer(s, "Udapa and FolitrakS", "The second is Folitrax, F O L I T R A C K S. Sorry, O L I T R A K S.")[0]
        p = answer(s, "yes", "Yes."); assert "Udapa" in d.value and "Folitrax" in d.value and "I heard Udapa" in p[0], (p, d)
        answer(s, "Udapa", "Udapa."); assert d.value.startswith("Udapa and Folitrax") and d.more == "dosage and how often" and s.next_id() == "M1a", d


def test_every_line_can_be_said_in_every_language():
    import translate
    for code, lines in brain.TRANSLATED.items():
        assert not [t for t in translate.wanted(code) if not lines.get(t)], code
    assert {"en-IN", "hi-IN", "kn-IN"} <= set(brain.TRANSLATED)


def test_the_language_they_ask_for():
    for said, want in {
        "ಇಲ್ಲ, ನೀನು English-ಅಲ್ಲೇ question ಕೇಳು, ನಾನು ಕನ್ನಡದಲ್ಲಿ answer ಮಾಡ್ತೀನಿ.": "en-IN",
        "ಇಲ್ಲ ಇಲ್ಲ, ನೀನು English-ಗೆ switch ಆಗಲಿಲ್ಲ. English-ಅಲ್ಲಿ ಮಾತಾಡು, ನಾನು ಕನ್ನಡದಲ್ಲಿ answer ಮಾಡ್ತೀನಿ.": "en-IN",
        "Aap English mein pucho, main Hindi mein jawab dunga.": "en-IN", "मुझे English नहीं आती, Hindi में ही बोलो.": "hi-IN",
        "I do not know English well, please speak in Hindi.": "hi-IN", "Aapko Hindi nahi aata kya?": "", "I have diabetes.": "",
    }.items():
        assert form.asked_language(said) == want, said


def test_goodbye_is_checked_before_the_call_ends():
    s = at("Q5")
    assert s.apply({"act": "stop"}, "Q5", "Bye guys.") and s.next_id() == "Q5"
    s.apply({"a": {"Q5": "no"}}, "Q5", "No, go on.")
    assert s.next_id() == "Q5" and not s.ended
    s.apply({"act": "stop"}, "Q5", "Stop the call."); s.apply({"a": {"Q5": "yes"}}, "Q5", "Yes.")
    assert s.next_id() == "END"
    assert brain._clean("No, I understand.", True) == "I understand." and brain._clean("No problem.", True) == "No problem."


def test_words_from_the_room_are_not_an_illness():
    got = {"act": "answer", "a": {"Q5": "yes"}, "new": [{"card": "UNIVERSAL", "name": "peptic ulcer"}], "lang": "en-IN"}
    s = at("Q5")
    assert s.apply(got, "Q5", "Direct-aagi ondu.") and s.next_id() == "Q5" and not s.conditions
    for said in ("Yes, an ulcer.", "Piles.", "Peptic ulcer", "BP", "I have GERD"):
        s = at("Q5"); s.apply(got, "Q5", said)
        assert s.conditions, said
    s = at("Q5"); s.asked("Q5"); s.apply(got, "Q5", "Crohn's.")
    assert s.conditions


def test_a_must_ask_line_cannot_be_skipped():
    s = at("Q2")
    s.apply({"a": {"Q2": "yes"}, "new": [{"card": "Diabetes", "name": "diabetes"}], "skip": ["C1.1", "C1.2"]}, "Q2")
    assert s.next_id() == "C1.1"


def test_yes_without_an_illness_asks_which():
    s = at("Q1")
    s.apply({"a": {"Q1": "yes"}}, "Q1")
    assert s.next_id() == "Q1" and "which" in s.item("Q1").more
    s.asked("Q1"); s.apply({"new": [{"card": "UNIVERSAL", "name": "Raynaud's"}]}, "Q1")
    assert s.next_id() == "C1.1" and s.item("Q1").status == "done"


def test_half_an_answer_is_asked_for_once_more_then_flagged():
    s = at("Q2")
    s.apply({"a": {"Q2": "yes"}, "new": [{"card": "Diabetes", "name": "diabetes"}]}, "Q2")
    for i in ("C1.1", "C1.2", "C1.3"):
        s.apply({"a": {i: "x"}}, i)
    for _ in range(2):
        s.asked("C1.4"); s.apply({"a": {"C1.4": "Metformin"}, "more": {"C1.4": "the dose"}}, "C1.4")
        first = s.next_id() if _ == 0 else first
    assert first == "C1.4" and s.next_id() == "C1.5" and "dose" in s.item("C1.4").flag


def test_never_asked_for_ever():
    s = at("Q5")
    for _ in range(3):
        s.apply({"act": "unclear"}, "Q5"); s.asked("Q5")
    s.apply({"act": "unclear"}, "Q5")
    assert s.next_id() == "Q6" and any("Q5" not in x and "asked and not answered" in x for x in s.report()["needs_review"])


def test_men_are_not_asked_about_pregnancy_and_noconsent_ends_it():
    s = at("A5"); s.apply({"a": {"A5": "male"}}, "A5"); assert s.item("Q18").status == "skipped"
    s = at("A5"); s.apply({"a": {"A5": "female"}}, "A5"); assert s.item("Q18").status == "open"
    s = at("A2"); s.apply({"a": {"A2": "no"}}, "A2"); assert s.next_id() == "END" and s.ended


def test_a_value_called_wrong_without_a_new_one_is_asked_again_never_made_up():
    for made_up in ("72 kg", "70 kg"):
        s = at("Q3"); s.item("A7").value = "70 kg"
        s.apply({"act": "correct", "a": {"A7": made_up}}, "Q3", "No, that's not my correct weight.")
        assert s.next_id() == "A7" and s.item("A7").value == "" and s.item("Q3").status == "open"
    s = at("Q3"); s.apply({"act": "correct", "a": {"A7": "97 kg"}}, "Q3", "it is 97 kilos"); assert s.item("A7").value == "97 kg"


def test_what_is_told_with_a_new_illness_is_not_asked_again():
    s = at("Q1")
    s.apply({"a": {"Q1": "yes"}, "new": [{"card": "Hypertension", "name": "BP", "told": {"1": "2015"}}], "note": "takes Thyronorm"}, "Q1")
    s2 = at("Q1"); s2.apply({"a": {"Q1": "yes"}, "new": [{"card": "Hypertension", "name": "BP", "told": {"1": "2019"}}]}, "Q1", "yes, BP")
    assert s2.next_id() == "C1.1"  # a year nobody said
    s3 = at("Q2"); s3.apply({"a": {"Q2": "yes"}, "new": [{"card": "Diabetes", "name": "type 2", "told": {"1": "type 2"}}]}, "Q2", "Yes, type 2 diabetes since 2016.")
    assert s3.item("C1.2").value == "2016" and s3.next_id() == "C1.3"
    assert s.next_id() == "C1.2" and s.report()["also_told"] == ["takes Thyronorm"]


# -- whole calls ----------------------------------------------------------------------------
class Fake:
    """Sarvam, pretended. ``brain`` answers an LLM request: (current question, reply, whole message) -> text."""

    def __init__(self):
        self.brain, self.requests, self.spoken, self.stt, self.slow, self.long, self.voices, self.told_stt = None, [], [], None, 0, False, [], []

    async def llm(self, request):
        body = await request.json()
        msg = body["messages"][1]["content"]
        self.requests.append(msg)
        cur = re.search(r"You had asked (\S+)", msg); said = re.search(r"The applicant now says: (.*)", msg)
        # As the real one: this model thinks first unless told not to, and nothing it thinks is an answer.
        assert body["model"] == "sarvam-105b-conversations" or body.get("reasoning_effort") == "none"
        out = self.brain(cur and cur[1], said[1] if said else "", msg)
        r = web.StreamResponse(); await r.prepare(request)
        try:
            await self.stream(r, out)
        except ConnectionError:
            pass  # she stopped listening
        return r

    async def stream(self, r, out):
        for n in range(0, len(out), 7):
            await r.write(f'data: {json.dumps({"choices": [{"delta": {"content": out[n:n+7]}}]})}\n\n'.encode())
            await asyncio.sleep(self.slow)
        await r.write(b'data: {"choices":[],"usage":{"prompt_tokens":1000,"completion_tokens":50}}\n\ndata: [DONE]\n\n')

    async def tts(self, request):
        ws = web.WebSocketResponse(); await ws.prepare(request); text = ""
        async for m in ws:
            e = json.loads(m.data)
            if e["type"] == "config":
                self.voices.append(e["data"].get("language_code") or e["data"].get("target_language_code"))
            if e["type"] == "text":
                text += e["data"]["text"] + " "
                await ws.send_json({"type": "audio", "data": {"audio": base64.b64encode(b"\0" * (int(120000 * self.long) * 2 or 480)).decode()}})
            if e["type"] == "flush":
                self.spoken.append(text.strip()); text = ""; await ws.send_json({"type": "event", "data": {"event_type": "final"}})
        return ws

    async def hear(self, request):
        ws = web.WebSocketResponse(); await ws.prepare(request); self.stt = ws; self.asked_of_stt = dict(request.query)
        await ws.send_json({"event": "session.begin", "request_id": "test"})
        async for m in ws:
            if m.type == aiohttp.WSMsgType.TEXT and "config.update" in m.data:
                self.told_stt.append(json.loads(m.data))
        return ws


def obedient(answers, wrong=()):
    """A model that fills the form from ``answers`` and picks the next line by the form's own order."""
    left = list(wrong)

    def brain(cur, said, msg):
        if "Write only the words" in msg:
            return '{"act":"answer","next":""}\n' * (cur == "Q4") + "Asking no" + (re.findall(r"Ask exactly this now: (\S+)", msg) or ["closing"])[0] + " now, all right?"
        got = answers.get(cur, {"a": {cur: "no"}})
        opened = re.findall(r"^([ACDMQR]\w*(?:\.\d+)?) ", msg.split("Still open, in order:\n")[1].split("\n\n")[0], re.M)
        gone = set(got.get("a", {})) | set(got.get("skip", []))
        if cur in ("Q16", "Q21", "M1"):
            gone |= {x for x in opened if x.startswith(cur)}
        nxt = "C1.1" if got.get("new") else next((x for x in opened if x not in gone), "END")
        if cur in left:
            left.remove(cur); nxt = "Q9"
        return json.dumps({"act": "answer", **got, "next": nxt}) + f"\nAsking no{nxt} now, all right?"
    return brain


async def ring(fake, talk, language=""):
    """One call from the page's side. ``talk(ws, seen)`` speaks; returns every message seen."""
    seen = []
    async with aiohttp.ClientSession() as http, http.ws_connect(
        f"http://127.0.0.1:{PAGE}/call?language={language}", headers={"Origin": f"http://127.0.0.1:{PAGE}"}) as ws:
        async def read():
            async for m in ws:
                if m.type == aiohttp.WSMsgType.TEXT:
                    e = json.loads(m.data); seen.append(e)
                    if e["t"] == "audio_end" and not getattr(fake, "hold", False):
                        await ws.send_json({"t": "played", "turn": e["turn"]})
        reading = asyncio.create_task(read())
        await asyncio.wait_for(talk(ws, seen), 25)
        await asyncio.wait_for(reading, 10)
    return seen


async def until(ok, secs=8):
    end = time.monotonic() + secs
    while not ok():
        assert time.monotonic() < end, "timed out"
        await asyncio.sleep(0.005)


def count(seen, t, **k):
    return sum(e["t"] == t and all(e.get(a) == b for a, b in k.items()) for e in seen)


ANSWERS = {
    "A2": {"a": {"A2": "yes"}}, "A3": {"a": {"A3": "Test Person"}}, "A4": {"a": {"A4": "1990-01-02"}}, "A5": {"a": {"A5": "male"}},
    "A6": {"a": {"A6": "175 cm"}}, "A7": {"a": {"A7": "72 kg"}}, "R1": {"a": {"R1": "yes"}}, "D1": {"a": {"D1": "yes"}},
    "Q2": {"a": {"Q2": "yes"}, "new": [{"card": "Diabetes", "name": "diabetes"}]},
    **{f"C1.{n}": {"a": {f"C1.{n}": "told 1, last year, for 3 days"}, "skip": ["C1.5", "C1.6"] if n == 3 else []} for n in range(1, 12)},
    "Q16": {"a": {"Q16": "yes"}}, "Q16a": {"a": {"Q16a": "Metformin 500 mg twice a day"}}, "Q16b": {"a": {"Q16b": "Metformin for diabetes"}},
}


async def answer_all(ws, seen):
    n = 1
    while not count(seen, "ended"):
        await until(lambda: count(seen, "status", status="listening") >= n or count(seen, "ended"))
        n += 1
        if not count(seen, "ended") and not ws.closed:
            await ws.send_json({"t": "typed", "text": "my reply"})


async def call_whole(fake):
    fake.brain = obedient(ANSWERS, wrong=["Q4", "C1.7"])
    seen = await ring(fake, answer_all)
    assert sum(t.startswith("Thank you for taking the time") for t in fake.spoken) == 1  # said once, though they spoke over it
    end = seen[-1]; assert end["t"] == "ended", seen[-6:]
    r, s = end["report"], end["summary"]
    assert r["complete"] and r["applicant"]["weight"] == "72 kg" and not r["needs_review"], r["needs_review"]
    assert [a["status"] for a in r["conditions"][0]["answers"]].count("done") == 9
    assert not any("{" in t for t in fake.spoken)  # JSON the model wrote among the words is not read aloud
    ids = {t: i for i, t, _ in form.FORM} | {t: f"C1.{n}" for n, (t, _) in enumerate(form.CARDS["Diabetes"][1], 1)}
    ids |= {brain.TRANSLATED["en-IN"][t]: i for t, i in ids.items() if t in brain.TRANSLATED["en-IN"]}
    asked = [i for t in fake.spoken for i in [next((v for k, v in ids.items() if t.endswith(k)), None) or (re.findall(r"Asking no(\S+)", t) or [""])[0]] if i and i != "A2" and i != "closing"]
    want = ["A3", "A4", "A5", "A6", "A7", "Q1", "Q2"] + [f"C1.{n}" for n in (1, 2, 3, 4, 7, 8, 9, 10, 11)]
    want += [q for n in range(3, 22) if n != 18 for q in ([f"Q{n}"] + ["Q16a", "Q16b"] * (n == 16))] + ["M1", "M2", "M3", "R1", "D1"]
    assert asked == want, asked  # each once, in order: the wrong turns the model took were never spoken
    assert fake.spoken[0].startswith("Hello! I am calling") and fake.spoken[-1].startswith("Thank you for taking the time")
    assert s["api_calls"]["llm_repeats"] <= 4 and s["cost_rupees"]["total"] > 0 and s["latency_ms"]["reply_delay"]["median"] > 0
    folder = Path(end["folder"])
    assert {p.name for p in folder.iterdir()} == {"log.jsonl", "summary.json", "report.json", "transcript.txt"}
    log = [json.loads(x) for x in (folder / "log.jsonl").read_text(encoding="utf-8").splitlines()]
    assert sum(x["event"] == "llm" for x in log) == s["api_calls"]["llm"] and all("messages" in x for x in log if x["event"] == "llm")
    assert (call_log.CALLS / "calls.csv").exists()


async def call_checks(fake):
    """A symptom told with a question in it, and a "no" that goes against the form, in a whole call."""
    usual, tries = obedient({**ANSWERS, "C1.8": {"a": {"C1.8": "yes"}}, "C1.9": {"a": {"C1.9": "2021, three days"}}}), []

    def brain(cur, said, msg):
        if cur == "Q15" and "Write only the words" not in msg:
            tries.append("They named" in msg)
            new = {"new": [{"card": "UNIVERSAL", "name": "chest pain"}]} if tries[-1] else {}
            return json.dumps({"act": "question", "a": {"Q15": "yes, some chest pain"}, **new, "next": "Q15"}) + "\nAsking noQ15 now, all right?"
        return usual(cur, said, msg)

    fake.brain = brain
    end = (await ring(fake, answer_all))[-1]["report"]
    assert tries == [False, True] and [c["name"] for c in end["conditions"]] == ["diabetes", "chest pain"]
    assert all(a["status"] != "open" for a in end["conditions"][1]["answers"]) and end["complete"]
    review = " | ".join(end["needs_review"])
    assert "without a diagnosis: chest pain" in review and "against what they told earlier" in review, review
    assert sum("They also asked you something" in str(m) for m in fake.requests) == 1  # their question is answered, once


async def hear(fake, text, partial=False, lang="en-IN", sure=0.99):
    if partial:
        return await fake.stt.send_json({"event": "transcript.partial", "text": text, "language": lang})
    await fake.stt.send_json({"event": "vad.speech_end"})
    await fake.stt.send_json({"event": "transcript.final", "text": text, "language": lang, "language_confidence": sure})


async def call_spoken(fake):
    """By voice: words added before she answers are joined; talking over her stops her; the language is followed."""
    fake.brain = obedient(ANSWERS)

    async def talk(ws, seen):
        await until(lambda: count(seen, "status", status="listening") and fake.stt)
        await ws.send_bytes(b"\0" * 3200)
        fake.slow = 0.05
        await hear(fake, "yes"); await asyncio.sleep(0.1)
        await hear(fake, "I agree", partial=True); await hear(fake, "I agree")
        await until(lambda: count(seen, "said", text="yes I agree"))
        fake.slow = 0; fake.hold = True
        await until(lambda: count(seen, "audio_end", turn=2))
        assert seen[-1]["t"] and count(seen, "form", current="A2")
        await hear(fake, "America"); await hear(fake, "hmm"); await asyncio.sleep(0.1); assert not count(seen, "flush")
        await hear(fake, "wait my name", partial=True)
        await until(lambda: count(seen, "flush"))
        fake.hold = False
        await hear(fake, "ನನ್ನ ಹೆಸರು ಪರೀಕ್ಷೆ", lang="kn-IN")
        await until(lambda: any("Speak Kannada" in r for r in fake.requests))
        await until(lambda: count(seen, "audio_end", turn=3))
        await ws.send_json({"t": "end"})
    seen = await ring(fake, talk)
    end = seen[-1]
    assert end["report"]["applicant"]["name"] == "Test Person" and end["summary"]["languages"] == ["en-IN", "kn-IN"]
    assert end["summary"]["api_calls"]["interruptions"] == 1 and end["summary"]["usage"]["stt_seconds"] == 0.1


async def call_corrected(fake):
    """An unfinished sentence is waited for; a correction goes to its own line; the declaration is explained when asked about."""
    usual, notes = obedient(ANSWERS), []

    def brain(cur, said, msg):
        if cur == "Q3" and "I said" in said:
            notes.append(msg)
            return json.dumps({"act": "correct", "a": {"Q2": "no"}, "next": "Q3"}) + "\nSorry about that."
        if cur == "D1" and said == "what does this mean":
            return "It means all you told is true. Do you agree?" if "want it explained" in msg else json.dumps({"act": "question", "next": "D1"}) + "\nThe same again."
        return usual(cur, said, msg)

    fake.brain = brain

    async def talk(ws, seen):
        async def answer(text, turn):
            await hear(fake, text); await until(lambda: count(seen, "audio_end", turn=turn))
        await until(lambda: count(seen, "status", status="listening") and fake.stt)
        began = time.monotonic(); await hear(fake, "yes and"); await asyncio.sleep(0.3)
        assert not count(seen, "said"); await hear(fake, "I agree", partial=True); await answer("I agree", 2)
        assert count(seen, "said", text="yes and I agree") == 1 and time.monotonic() - began < 4
        await ws.send_json({"t": "end"})
    seen = await ring(fake, talk); assert "keyterms" not in fake.asked_of_stt and fake.told_stt[-1]["keyterms"] is None

    said = {"breathing or respiratory": "I said no sugar", "You declare": "what does this mean"}
    fake.spoken.clear()

    async def by_text(ws, seen):
        n = 1
        while not count(seen, "ended"):
            await until(lambda: count(seen, "status", status="listening") >= n or count(seen, "ended"))
            n += 1
            if not count(seen, "ended") and not ws.closed:
                text = next((said.pop(k) for k in list(said) if k in fake.spoken[-1]), "my reply")
                await ws.send_json({"t": "typed", "text": text})
    end = (await ring(fake, by_text))[-1]["report"]
    assert "written down wrong" in notes[0] and end["screening"][1]["corrected_from"] and any("want it explained" in m for m in fake.requests) and end["complete"]
    assert any("It means all you told is true" in t for t in fake.spoken) and sum(t.count("You declare") for t in fake.spoken) == 1, fake.spoken[-4:]


async def call_noisy(fake):
    """People talking nearby all the time: she still answers."""
    fake.brain = obedient(ANSWERS); fake.slow = 0.03

    async def talk(ws, seen):
        await until(lambda: count(seen, "status", status="listening") and fake.stt)
        for n in range(8):
            await hear(fake, "yes" if n == 0 else "you have to go there", partial=True); await hear(fake, "yes" if n == 0 else "you have to go there")
            await asyncio.sleep(0.1)
        await until(lambda: count(seen, "audio_end") >= 2); await ws.send_json({"t": "end"})
    seen = await ring(fake, talk)
    assert seen[-1]["report"]["consent"] == "yes"


async def call_languages(fake):
    """Hindi in English letters is Hindi; back to English when they speak English."""
    fake.brain = lambda cur, said, msg: "ठीक है, बताइए?" if "Write only the words" in msg else json.dumps(
        {"act": "unclear", "next": cur, "lang": "hi-IN" if "Hindi" in said else "en-IN"}) + "\nPlease tell me again?"

    async def talk(ws, seen):
        await until(lambda: count(seen, "status", status="listening") and fake.stt)
        await hear(fake, "Aapko Hindi nahi aata kya?"); await until(lambda: count(seen, "audio_end", turn=2))
        assert "ठीक" in fake.spoken[-1] and "in Hindi, written in Hindi letters" in fake.requests[-1]
        await until(lambda: seen[-1].get("status") == "listening")
        await hear(fake, "I don't have it."); await until(lambda: count(seen, "audio_end", turn=3))
        assert "Speak English." in fake.requests[-1]; await ws.send_json({"t": "end"})
    seen = await ring(fake, talk)
    assert seen[-1]["summary"]["languages"] == ["en-IN", "hi-IN"]


async def call_broken(fake):
    """A model that writes nonsense: the question is asked all the same, and the call can go on."""
    fake.brain = lambda cur, said, msg: "Asking again, all right?" if "Write only the words" in msg else "I think the answer is fine"

    async def talk(ws, seen):
        await until(lambda: count(seen, "status", status="listening"))
        await ws.send_json({"t": "typed", "text": "yes"})
        await until(lambda: count(seen, "audio_end", turn=2)); await ws.send_json({"t": "end"})
    seen = await ring(fake, talk)
    assert "Asking again, all right?" in fake.spoken and seen[-1]["report"]["consent"] == ""


async def other_site(_):
    async with aiohttp.ClientSession() as http:
        try:
            await http.ws_connect(f"http://127.0.0.1:{PAGE}/call", headers={"Origin": "http://evil.example"})
            raise AssertionError("another website could start a call")
        except aiohttp.WSServerHandshakeError as e:
            assert e.status == 403


async def calls():
    for test in (call_whole, call_checks, call_spoken, call_corrected, call_noisy, call_languages, call_broken, other_site):
        fake = Fake()
        a = web.Application()
        a.add_routes([web.post("/v2/chat/completions", fake.llm), web.get("/text-to-speech/ws", fake.tts), web.get("/speech-to-text-realtime/ws", fake.hear)])
        runners = [web.AppRunner(a, shutdown_timeout=0.1), web.AppRunner(server.app(), shutdown_timeout=0.1)]
        for r, port in zip(runners, (PAGE + 1, PAGE)):
            await r.setup(); await web.TCPSite(r, "127.0.0.1", port).start()
        try:
            await test(fake); print("ok  ", test.__name__)
        finally:
            for r in reversed(runners):
                await r.cleanup()


if __name__ == "__main__":
    for name, f in list(globals().items()):
        if name.startswith("test_"):
            f(); print("ok  ", name)
    asyncio.run(calls())
