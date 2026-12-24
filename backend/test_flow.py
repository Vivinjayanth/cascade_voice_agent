"""python backend/test_flow.py - the call on the JSON script: its rules, the recorder, and whole calls against a pretend Sarvam (no key, no cost)."""
import asyncio
import copy
import json
import os
import re
from pathlib import Path

import test_app as t  # the pretend Sarvam, and a fake key and an empty folder for logs
from aiohttp import web

import flow
import flow_brain
import server


# -- the rules ------------------------------------------------------------------------------
WHO = {"consent": "Yes", "full_name": "Asha Rao", "date_of_birth": "1990-04-12", "gender": "Male", "height": "165 cm", "weight": "68"}


def say(s, reading, said=None, act="answer"):
    """The next question is heard, and this is how its reply was read. Returns (the question, what must be put right).
    ``said``: their words; left out, they said just what was read, so that a medicine written down is one they named."""
    if said is None:
        said = "I told you: " + "; ".join(", ".join(v) if isinstance(v, list) else str(v) for v in (reading.get("answers") or {}).values()) + "."
    cur = s.next_id(getattr(s, "now", ""))
    s.asked(cur)
    s.now = cur
    problems, _ = s.apply({"act": act, **reading}, cur, said, len(s.transcript) + 1)
    return cur, problems


def usual(s, cur):
    q, _, _ = s.question(cur)
    return "No" if q["type"] == "yes_no" else (s.options(q) or ["told in 2019"])[0]


def walk(s, answers=None, upto=""):
    """Answers every question as ``answers`` says (a value, or a whole reading), the rest with a plain no. Returns the ids asked."""
    asked = []
    for _ in range(300):
        cur = s.next_id(getattr(s, "now", ""))
        if cur in (flow.END, upto):
            return asked
        got = {**WHO, "review_correct": "Yes", "declaration": "Yes", **(answers or {})}.get(cur, usual(s, cur))
        say(s, got if isinstance(got, dict) else {"answers": {cur: got}})
        asked.append(cur)
    raise AssertionError("the call never ended")


DIABETES = {"answers": {"Q2": "Yes"}, "new": [{"condition": "diabetes", "name": "diabetes"}]}
BP = {"answers": {"Q1": "Yes"}, "new": [{"condition": "hypertension", "name": "BP"}]}


def test_someone_with_nothing_is_asked_the_whole_list_once_in_order():
    s = flow.State()
    asked = walk(s)
    want = list(WHO) + [f"Q{n}" for n in range(1, 22) if n != 18] + ["other_medicines", "pending_treatment", "other_information", "review_correct", "declaration"]
    assert asked == want, asked
    r = s.report()
    assert r["complete"] and not r["needs_review"] and r["applicant"]["name"] == "Asha Rao" and r["consent"] == "Yes" and len(r["screening"]) == 20


def test_every_branch_that_matches_is_asked():
    s = flow.State()
    asked = walk(s, {"Q2": DIABETES, "C1.management": ["Oral Tablets", "Insulin"]})
    mine = [a for a in asked if a.startswith("C1.")]
    assert mine == [f"C1.{x}" for x in "type_and_diagnosed management tablets insulin low_sugar_episode sugar_readings hospitalized complications last_consultation".split()], mine
    assert asked.index("C1.last_consultation") < asked.index("Q3")  # the condition is finished before the list goes on
    s = flow.State()  # a question behind two others: the implants are asked about only after surgery, and where they are now only if there were any
    asked = walk(s, {"Q10": {"answers": {"Q10": "Yes"}, "new": [{"condition": "fracture_accident", "name": "leg fracture"}]}, "C1.treatment": "Surgical", "C1.implants": "Yes"})
    assert "C1.implants_now" in asked and "C1.cast_details" not in asked and asked.index("C1.implants_now") == asked.index("C1.implants") + 1


def test_a_condition_told_out_of_turn_waits_and_nothing_told_is_asked_again():
    s = flow.State()
    walk(s, {"Q1": BP}, upto="C1.hospitalized")
    cur, _ = say(s, {"answers": {"C1.hospitalized": "No"}, "new": [{"condition": "diabetes", "name": "sugar", "told": {"management": ["Oral Tablets"], "tablets": "Glycomet"}}]})
    assert s.queue == ["C1", "C2"] and s.next_id(s.now) == "C1.complications"  # the one being talked about first
    asked = walk(s, {"Q2": "Yes"})
    mine = [a for a in asked if a.startswith("C2.")]
    assert "C2.management" not in mine and "C2.tablets" not in mine and mine[0] == "C2.type_and_diagnosed"
    assert asked.index("C2.last_consultation") < asked.index("Q2") and len(s.conditions) == 2  # Q2 is still asked, and makes no second diabetes
    assert s.report()["complete"] and s.transcript[len(asked) - len(asked)]["who"] == "applicant"


def test_a_later_answer_changes_a_finished_condition():
    s = flow.State()
    walk(s, {"Q2": DIABETES, "C1.management": ["Diet & Exercise only"]}, upto="Q16")
    assert "monitoring" in s.conditions["C1"]["answers"] and s.next_id(s.now) == "Q16"
    say(s, {"act": "correct", "answers": {"Q16": "Yes", "C1.management": ["Oral Tablets"]}}, act="correct")
    assert s.next_id(s.now) == "C1.tablets"  # its new question comes before the list goes on
    rows = {r["id"]: r for r in s.report()["conditions"][0]["answers"]}
    assert "C1.monitoring" not in rows and rows["C1.management"]["corrected_from"] == ["Diet & Exercise only"] and rows["C1.tablets"]["status"] == "open"
    walk(s)
    assert s.report()["complete"]


def test_a_condition_taken_back():
    s = flow.State()
    walk(s, {"Q8": {"answers": {"Q8": "Yes"}, "new": [{"condition": "mental_health", "name": "depression"}]}}, upto="C1.seeing_specialist")
    say(s, {"drop": ["C1"], "new": [{"condition": "heart", "name": "heart condition"}]})
    assert s.next_id(s.now).startswith("C2.") and s.main["Q8"]["value"] == "No" and s.main["Q8"]["before"] == ["Yes"]
    asked = walk(s, {"Q17": "Yes"})
    r = s.report()
    assert not any(a.startswith("C1.") for a in asked) and r["conditions"][0]["withdrawn"] and not r["conditions"][1]["withdrawn"] and r["complete"]
    assert any("Took back: depression" in x for x in r["needs_review"])


def test_yes_without_a_condition_asks_which():
    s = flow.State()
    walk(s, upto="Q1")
    cur, _ = say(s, {"answers": {"Q1": "Yes"}})
    assert s.next_id(s.now) == "Q1" and s.main["Q1"]["status"] == "partial"
    say(s, {"new": [{"condition": "universal", "name": "swollen feet"}]})
    assert s.main["Q1"]["status"] == "answered" and s.next_id(s.now) == "C1.diagnosed" and s.conditions["C1"]["told_at"] == "Q1"


def test_a_reply_nobody_can_make_out_is_asked_again_and_then_left_for_a_person():
    s = flow.State()
    walk(s, upto="height")
    for n in range(2):
        cur, _ = say(s, {}, act="unclear")
        assert cur == "height" and s.next_id(s.now) == "height"
    say(s, {}, act="repeat")  # asking back is not a failed try
    assert s.next_id(s.now) == "height"
    say(s, {}, act="unclear")
    assert s.next_id(s.now) == "weight" and s.main["height"]["status"] == "unclear"
    for n in range(flow.MAX_HEARD):  # and nobody is asked the same thing for ever, whatever they say
        say(s, {}, act="question")
    assert s.next_id(s.now) == "Q1"
    walk(s)
    review = " | ".join(s.report()["needs_review"])
    assert "height" in review and "weight" in review and "not answered" in review


def test_they_need_not_answer_and_not_knowing_is_an_answer():
    s = flow.State()
    walk(s, upto="weight")
    _, problems = say(s, {}, act="refuse")
    assert s.next_id(s.now) == "weight" and "prefer not to say" in problems[0]
    say(s, {}, act="refuse")
    assert s.main["weight"]["status"] == "refused" and s.next_id(s.now) == "Q1"
    walk(s, {"Q1": BP, "C1.diagnosed": "don't remember"}, upto="C1.bp_latest")
    assert s.conditions["C1"]["answers"]["diagnosed"]["status"] == "does_not_know"
    walk(s)
    r = s.report()
    assert r["complete"] and any("declined to answer" in x for x in r["needs_review"]) and any("does not know" in x for x in r["needs_review"])


def test_an_answer_that_is_none_of_the_options_is_not_kept():
    s = flow.State()
    walk(s, {"Q2": DIABETES}, upto="C1.management")
    _, problems = say(s, {"answers": {"C1.management": "ayurveda"}})
    assert "must be one of" in problems[0] and s.next_id(s.now) == "C1.management"
    say(s, {"answers": {"C1.management": "insulin, oral tablets"}})
    assert s.conditions["C1"]["answers"]["management"]["value"] == ["Oral Tablets", "Insulin"]
    _, problems = say(s, {"answers": {"C1.hospitalized": "maybe"}})  # asked C1.tablets: an answer to another line that is no yes or no
    assert "yes or a no" in problems[0] and "hospitalized" not in s.conditions["C1"]["answers"]
    s.write("C1.hospitalized", "yes, twice last year", 9, [])
    a = s.conditions["C1"]["answers"]["hospitalized"]
    assert (a["value"], a["detail"]) == ("Yes", "twice last year") and s.applies("C1.hospital_details")


def test_two_of_a_kind_and_one_told_twice():
    s = flow.State()
    walk(s, upto="Q10")
    say(s, {"answers": {"Q10": "Yes"}, "new": [{"condition": "fracture_accident", "name": "wrist fracture"}, {"condition": "fracture_accident", "name": "knee ligament tear", "another": True}]})
    assert [c["name"] for c in s.conditions.values()] == ["wrist fracture", "knee ligament tear"]
    say(s, {"new": [{"condition": "fracture_accident", "name": "broken wrist"}, {"condition": "universal", "name": "chest pain"}, {"condition": "universal", "name": "pain in the chest"}, {"condition": "universal", "name": "dizziness"}]})
    assert [c["name"] for c in s.conditions.values()] == ["wrist fracture", "knee ligament tear", "chest pain", "dizziness"]


def test_women_only_questions():
    s = flow.State()
    asked = walk(s, {"gender": "Female", "Q18_pregnant": "Yes", "C1.previous_deliveries": "Yes"})
    assert "Q18" in asked and "C1.delivery_type" in asked and s.conditions["C1"]["condition"] == "pregnancy"
    s = flow.State()
    walk(s, upto="Q1")
    assert not s.open({"condition": "pregnancy", "name": "pregnancy"}, "Q1", [])[0]  # not for a man, whatever was read
    walk(s, {"Q2": DIABETES}, upto="C1.management")
    assert "gestational" not in s.text("C1.type_and_diagnosed")


def test_no_consent_ends_it_and_a_no_given_earlier_is_put_right():
    s = flow.State()
    say(s, {"answers": {"consent": "No"}})
    assert s.next_id() == flow.END and not s.report()["complete"] and "did not agree" in s.report()["needs_review"][0]
    s = flow.State()
    walk(s, upto="Q16")
    say(s, {"answers": {"Q16": "Yes"}, "new": [{"condition": "hypertension", "name": "high blood pressure"}]})
    assert s.main["Q1"]["value"] == "Yes" and s.main["Q1"]["before"] == ["No"] and any("said no when asked" in f for f in s.flags)
    assert s.next_id(s.now) == "C1.diagnosed"


def test_a_no_against_what_they_told_is_checked_once():
    s = flow.State()
    walk(s, {"Q1": BP}, upto="C1.hospitalized")
    say(s, {"answers": {"C1.hospitalized": "No"}, "new": [{"condition": "diabetes", "name": "sugar"}]})
    walk(s, upto="Q2")
    cur, problems = say(s, {"answers": {"Q2": "No"}})
    assert cur == "Q2" and "told of sugar earlier" in problems[0] and s.next_id(s.now) == "Q2"
    say(s, {"answers": {"Q2": "No"}})
    assert s.main["Q2"]["value"] == "No" and s.next_id(s.now) == "Q3" and any("against what they told" in f for f in s.flags)


def test_the_summary_is_asked_again_after_a_change_and_the_state_can_be_copied():
    s = flow.State()
    walk(s, upto="review_correct")
    say(s, {"answers": {"review_correct": "No", "weight": "72"}})
    assert s.next_id(s.now) == "review_correct" and s.main["weight"]["before"] == ["68"]
    before = copy.deepcopy(s)
    say(s, {"answers": {"review_correct": "Yes"}})
    assert s.next_id(s.now) == "declaration" and before.next_id(before.now) == "review_correct"
    assert json.dumps(s.report())  # plain data all the way down


def test_what_the_recorder_is_given():
    s = flow.State()
    walk(s, {"Q2": DIABETES, "C1.management": ["Oral Tablets"]}, upto="C1.last_consultation")
    assert s.finished() == []  # not before its last question is answered
    say(s, {"answers": {"C1.last_consultation": "last month"}}, said="I saw the doctor last month")
    (cid, mark, what), = s.finished()
    assert cid == "C1" and what["condition"] == "Diabetes Mellitus" and what["lines"][-1]["said"] == ["I saw the doctor last month"]
    assert [x["id"] for x in what["lines"]] == "type_and_diagnosed management tablets sugar_readings hospitalized complications last_consultation".split()
    assert s.finished() == []  # once
    s.records = {"C1": {"based_on": mark, "status": "current"}}
    assert s.report()["conditions"][0]["record"]["status"] == "current"
    s.write("C1.management", ["Oral Tablets", "Insulin"], 99, [])
    assert s.finished() == [] and s.report()["conditions"][0]["record"] is None  # changed: open again, and the old record no longer counts
    walk(s, upto="Q3")
    (cid, again, what), = s.finished()
    assert again != mark and "insulin" in [x["id"] for x in what["lines"]]


def test_the_recorder():
    async def go():
        calls = []

        async def ask(messages):
            calls.append(json.loads(messages[1]["content"]))
            if calls[-1]["name"] == "broken":
                raise RuntimeError("no answer")
            await asyncio.sleep(0.01)
            return 'Here it is: {"status": "current", "medicines": [{"name": "Glycomet"}]} done'

        r = flow.Recorder(ask)
        r.put("C1", "a", {"name": "diabetes"}); r.put("C1", "a", {"name": "diabetes"}); r.put("C2", "b", {"name": "broken"}); r.put("C1", "c", {"name": "diabetes"})
        records = await r.finish()
        assert len(calls) == 3 and records["C1"] == {"based_on": "c", "status": "current", "medicines": [{"name": "Glycomet"}]} and "failed" in records["C2"]

        async def never(_):
            await asyncio.sleep(30)

        r = flow.Recorder(never)
        r.put("C1", "a", {})
        assert await r.finish(0.05) == {} and r.worker.done()  # the report does not wait for ever
        assert await flow.Recorder(ask).finish() == {}
    asyncio.run(go())


def test_a_time_that_cannot_be_is_asked_about_three_times_and_no_more():
    s = flow.State()
    walk(s, {"Q1": BP}, upto="C1.diagnosed")  # born 1990-04-12
    cur, problems = say(s, {"answers": {"C1.diagnosed": "1985"}})
    assert cur == "C1.diagnosed" and "not born yet" in problems[0] and "NOT saved" in problems[0] and s.next_id(s.now) == "C1.diagnosed"
    say(s, {}, act="unclear")  # not made out: that is no impossible date, and is not counted as one
    assert s.odd["C1.diagnosed"] == 1 and s.next_id(s.now) == "C1.diagnosed"
    _, problems = say(s, {"answers": {"C1.diagnosed": "in 2090"}})
    assert "still to come" in problems[0] and "diagnosed" not in s.conditions["C1"]["answers"]
    s.apply({"act": "answer", "answers": {"C1.diagnosed": "in 2090"}}, "C1.diagnosed", "words", len(s.transcript))  # the same reply, read once more
    assert s.odd["C1.diagnosed"] == 2
    _, problems = say(s, {"answers": {"C1.diagnosed": "60 years ago"}})  # the third time: kept as they said it, for a person to look at
    a = s.conditions["C1"]["answers"]["diagnosed"]
    assert not problems and a["value"] == "60 years ago" and a["flag"].startswith("unverified: 60 years is longer") and s.next_id(s.now) == "C1.bp_at_diagnosis"
    walk(s)
    assert s.report()["complete"] and any("unverified" in x for x in s.report()["needs_review"])


def test_which_times_cannot_be():
    born, today = flow.date(1990, 4, 12), flow.date(2026, 12, 23)
    odd = lambda value, text="When were you diagnosed?", kind="month": flow.checks.odd_time(text, kind, value, born, today)  # noqa: E731
    for fine in ("2019", "March 2020", "5 years ago", "since childhood", "when I was 30", "12 March 2015", "last month", "2026-11-30", "I don't remember", "about 36 years"):
        assert not odd(fine), (fine, odd(fine))
    for value, why in (("1985", "not born yet"), ("2031", "still to come"), ("31 February 2020", "not a day in the calendar"), ("2020-13-05", "not a day"), ("40 years ago", "longer than they have lived"),
                       ("when I was 50", "not 50 years old yet"), ("tomorrow", "still to come"), ("since 19850", "cannot be the year")):
        assert why in odd(value), (value, odd(value))
    assert not odd("Telma 40, 1000 mg twice a day", "What are the names, dosages, and frequency of your medicines?", "text")  # a dose is not a year
    assert "still to come" in odd("Metformin since 2090", "What are the names, dosages, and frequency of your medicines?", "text")
    assert not flow.checks.odd_time("When?", "month", "1950", None, today) and "still to come" in flow.checks.odd_time("When?", "month", "2090", None, today)  # birth not known yet: only what nobody alive could say
    s = flow.State()
    walk(s, upto="date_of_birth")
    _, problems = say(s, {"answers": {"date_of_birth": "1990"}})
    assert "was not heard" in problems[0] and "date_of_birth" not in s.odd  # half a date is not an impossible one
    _, problems = say(s, {"answers": {"date_of_birth": "2090-01-01"}})
    assert "still to come" in problems[0] and s.odd["date_of_birth"] == 1 and s.next_id(s.now) == "date_of_birth"
    _, problems = say(s, {"answers": {"date_of_birth": "1990-02-30"}})
    assert "no such day" in problems[0]
    say(s, {"answers": {"date_of_birth": "12 March 1988"}})
    assert s.main["date_of_birth"]["value"] == "1988-03-12" and s.born() == flow.date(1988, 3, 12)
    walk(s, {"Q1": {"answers": {"Q1": "Yes"}, "new": [{"condition": "hypertension", "name": "BP", "told": {"diagnosed": "1800"}}]}, "C1.diagnosed": "1995"}, upto="Q2")
    assert s.conditions["C1"]["answers"]["diagnosed"]["value"] == "1995" and "C1.diagnosed" not in s.odd  # told in passing: asked in its turn, not counted
    s.said = ""
    s.write("date_of_birth", "2000-01-01", 99, [])  # put right later: what no longer fits it is asked again
    assert s.next_id() == "C1.diagnosed" and "new date of birth" in s.conditions["C1"]["answers"]["diagnosed"]["more"]


def test_a_medicine_brings_up_an_illness_nobody_told_of():
    s = flow.State()
    walk(s, {"Q16": "Yes", "Q16_details": "Metformin 500 mg twice a day", "Q16_reason": "the doctor gave it"}, upto="med_1")
    assert s.next_id(s.now) == "med_1" and s.text("med_1") == "You mentioned Metformin. Have you ever been diagnosed with diabetes?" and not s.unknown
    assert any("They named Metformin, a medicine for" in x for x in s.report()["needs_review"])
    before = copy.deepcopy(s)
    say(s, {"answers": {"med_1": "Yes"}})
    assert s.conditions["C1"]["condition"] == "diabetes" and s.main["Q2"]["value"] == "Yes" and s.main["Q2"]["before"] == ["No"] and s.next_id(s.now) == "C1.type_and_diagnosed"
    walk(s)
    r = s.report()
    assert r["complete"] and not any("They named Metformin" in x for x in r["needs_review"]) and any(x["id"] == "med_1" for x in r["screening"])
    say(before, {"answers": {"med_1": "No"}})  # a no: asked once, and left for a person
    assert before.next_id(before.now) == "Q17" and len(before.asks_about) == 1 and any("They named Metformin" in x for x in before.report()["needs_review"])


def test_a_medicine_that_is_never_for_that_illness_and_a_name_that_is_not_certain():
    s = flow.State()
    walk(s, {"Q2": DIABETES, "C1.management": ["Oral Tablets"]}, upto="C1.tablets")
    cur, problems = say(s, {"answers": {"C1.tablets": "Telmisartan 40 mg"}})
    assert "as a medicine for diabetes" in problems[0] and "Never say what" in problems[0] and s.next_id(s.now) == "C1.tablets"
    say(s, {"answers": {"C1.tablets": "Telmisartan 40 mg"}})  # said again: kept, and flagged
    assert s.conditions["C1"]["answers"]["tablets"]["value"] == "Telmisartan 40 mg" and any("not usually given for this. The applicant was asked" in f for f in s.flags)
    walk(s, upto="med_1")  # and the illness that medicine is for is asked about
    assert s.text("med_1") == "You mentioned Telmisartan. Have you ever been diagnosed with high blood pressure?"
    s = flow.State()
    walk(s, {"Q1": BP, "C1.on_medication": "Yes"}, upto="C1.medicines")
    _, problems = say(s, {"answers": {"C1.medicines": "amlo difeen 5 mg"}})
    assert '"I heard Amlodipine. Is that right?"' in problems[0] and s.next_id(s.now) == "C1.medicines"
    say(s, {"answers": {"C1.medicines": "Amlodipine 5 mg"}})
    a = s.conditions["C1"]["answers"]["medicines"]
    assert a["value"] == "Amlodipine 5 mg" and "flag" not in a and s.next_id(s.now) == "C1.hospitalized" and not s.unknown


def test_a_name_on_no_list_goes_to_gemini_before_the_caller_is_asked():
    def told(name):
        s = flow.State()
        walk(s, {"Q1": BP, "C1.on_medication": "Yes"}, upto="C1.medicines")
        _, problems = say(s, {"answers": {"C1.medicines": f"{name} 10 mg daily"}}, said=f"I take {name}, 10 mg daily")
        return s, problems

    s, problems = told("Zorvanex")
    assert s.unknown == [("C1.medicines", "zorvanex")] and not problems  # nothing is asked before the look-up
    s.looked_up["zorvanex"] = {"known": True, "name": "Zorvanex", "generic": "telmisartan", "uses": ["high blood pressure"]}
    s.after_lookup("C1.medicines", problems)
    assert not problems and not s.unknown and s.next_id(s.now) == "C1.hospitalized" and "From Gemini, not from the medicine lists" in s.flags[-1]
    s, problems = told("Zorvanex")
    s.looked_up["zorvanex"] = {"known": False}
    s.after_lookup("C1.medicines", problems)  # Gemini does not know it either: they are asked once, then it is kept as heard
    assert "say the name again, or spell it" in problems[0] and s.next_id(s.now) == "C1.medicines"
    _, problems = say(s, {"answers": {"C1.medicines": "Zorvanex 10 mg daily"}}, said="Zorvanex")
    assert not problems and s.next_id(s.now) == "C1.hospitalized" and 'Medicine not recognised: "zorvanex"' in s.flags[-1] and not s.unknown


def test_a_height_a_weight_and_a_reading_that_cannot_be():
    s = flow.State()
    walk(s, upto="height")
    for value, why in (("650 cm", "not possible as an adult's height"), ("5 feet 14 inches", "only 12 inches")):
        _, problems = say(s, {"answers": {"height": value}})
        assert why in problems[0] and "NOT saved" in problems[0] and s.next_id(s.now) == "height", problems
    _, problems = say(s, {"answers": {"height": "tall"}})
    assert "no number was heard" in problems[0] and s.odd["height"] == 2  # no number: not an impossible one
    for fine in ("5 feet 6 inches", "165 cm", "1.7 m", "5.6", "six feet... 6 feet"):
        assert not flow.checks.odd_measure("height", fine)[0], fine
    say(s, {"answers": {"height": "5 feet 6 inches"}})
    _, problems = say(s, {"answers": {"weight": "1 kg"}})
    assert "not possible as an adult's weight" in problems[0] and not flow.checks.odd_measure("weight", "150 pounds")[0] and flow.checks.odd_measure("weight", "900 pounds")[0]
    for n in range(2):
        say(s, {"answers": {"weight": "1 kg"}})  # the third time it is kept, for a person to look at
    assert s.main["weight"]["value"] == "1 kg" and s.main["weight"]["flag"].startswith("unverified") and s.next_id(s.now) == "Q1"
    walk(s, {"Q1": BP}, upto="C1.bp_at_diagnosis")
    for value, why in (("80 over 120", "cannot be a blood pressure"), ("1400 over 90", "is not a blood pressure")):
        _, problems = say(s, {"answers": {"C1.bp_at_diagnosis": value}})
        assert why in problems[0], problems
    say(s, {"answers": {"C1.bp_at_diagnosis": "160 over 100, in 2019"}})
    assert s.conditions["C1"]["answers"]["bp_at_diagnosis"]["value"] == "160 over 100, in 2019" and s.next_id(s.now) == "C1.bp_latest"


def test_a_name_they_spell():
    def spelt(letters, heard):
        s = flow.State()
        walk(s, {"Q1": BP, "C1.on_medication": "Yes"}, upto="C1.medicines")
        _, problems = say(s, {"answers": {"C1.medicines": heard}}, said=letters)
        return s, problems

    s, problems = spelt("T E L M I S A R T A N", "Tell me sartan 40")  # on the lists: taken as spelled, nothing asked
    assert not problems and s.conditions["C1"]["answers"]["medicines"]["detail"] == "spelled: telmisartan" and not s.unknown and s.next_id(s.now) == "C1.hospitalized"
    s, problems = spelt("it is a m l o d i p i n", "amlo dipin 5")  # sounds like one on the lists: read back once
    assert '"I heard Amlodipine. Is that right?"' in problems[0] and s.next_id(s.now) == "C1.medicines"
    s, problems = spelt("Z O R V A N E X", "Zorvanecks 10 mg")  # on no list: Gemini is asked about the letters, and they are never asked to spell it again
    assert s.unknown == [("C1.medicines", "zorvanex")] and not problems
    s.looked_up["zorvanex"] = {"known": False, "failed": True}
    s.after_lookup("C1.medicines", problems)
    assert not problems and s.next_id(s.now) == "C1.hospitalized" and s.flags[-1] == 'Medicine not recognised: "zorvanex", kept as it was heard. Gemini did not answer in time.'
    assert "spelled: zorvanex" in s.report()["conditions"][0]["answers"][4]["answer"]


def test_a_medicine_only_gemini_knows_is_checked_like_one_on_the_lists():
    s = flow.State()
    walk(s, {"Q2": DIABETES, "C1.management": ["Oral Tablets"]}, upto="C1.tablets")
    say(s, {"answers": {"C1.tablets": "Zorvanex 10 mg"}})
    s.looked_up["zorvanex"] = {"known": True, "name": "Zorvanex", "generic": "telmisartan", "uses": ["high blood pressure"], "conditions": ["hypertension"]}
    problems = []
    s.after_lookup("C1.tablets", problems)  # for blood pressure, told as a tablet for diabetes: asked about once
    assert "Zorvanex was heard, as a medicine for diabetes" in problems[0] and "Never say what Zorvanex is for" in problems[0] and s.next_id(s.now) == "C1.tablets"
    _, problems = say(s, {"answers": {"C1.tablets": "Zorvanex 10 mg"}})
    assert not problems and any("not usually given for this, by Gemini. The applicant was asked" in f for f in s.flags)
    walk(s, upto="med_1")  # and the illness it is for is asked about, once the list has passed it
    assert s.text("med_1") == "You mentioned Zorvanex. Have you ever been diagnosed with high blood pressure?"


def test_what_went_wrong_on_the_first_real_call():
    """23 Dec 2026, 17:06. Each of these was heard on that call."""
    s = flow.State()
    walk(s, upto="Q2")  # no to Q1
    cur, _ = say(s, {"answers": {"Q2": "Yes"}, "new": [{"condition": "hypertension", "name": "hypertension"}]}, said="I have hypertension.")
    assert "Q2" not in s.main and s.conditions["C1"]["told_at"] is None  # told at the question about glands: that one is still to be asked
    assert s.main["Q1"]["value"] == "Yes" and any("said no when asked" in f for f in s.flags) and s.next_id(s.now) == "C1.diagnosed"
    _, problems = say(s, {"answers": {"C1.diagnosed": "told later: hypertension"}})  # the model's own note, put where a date belongs
    assert "no date or time was heard" in problems[0] and s.next_id(s.now) == "C1.diagnosed"
    asked = walk(s, {"C1.diagnosed": "about 5 years ago", "C1.on_medication": "Yes", "C1.medicines": "Glycomet 500 mg once a day, Paracetamol", "med_1": "No"}, upto="Q10")
    assert asked.index("Q2") > asked.index("C1.controlled") and s.main["Q9"]["value"] == "No"
    say(s, {"answers": {"Q10": "Yes"}, "new": [{"condition": "fracture_accident", "name": "small accident"}]})
    assert s.main["Q9"] == {"value": "No", "status": "answered", "turns": s.main["Q9"]["turns"]} and not any("small accident" in f for f in s.flags)  # told at its own question
    walk(s, upto="Q13")
    cur, _ = say(s, {"answers": {"Q13": "No"}}, said="Ah, sorry, tell me.")  # asked to hear it again: never a no
    assert "Q13" not in s.main and s.next_id(s.now) == "Q13"
    say(s, {"answers": {"Q13": "No"}}, said="Sorry, no.")
    assert s.main["Q13"]["value"] == "No"
    walk(s, upto="Q16")
    assert s.text("Q16") == "Earlier you mentioned Glycomet, Paracetamol. Were these prescribed by a doctor, and are you taking any other medicines besides these?"
    before, also = copy.deepcopy(s), copy.deepcopy(s)
    say(s, {"answers": {"Q16": "No"}}, said="Whatever I said above, that's all, nothing else.")  # medicines were told: never "takes none"
    assert s.main["Q16"]["value"] == "Yes" and s.main["Q16_details"]["value"] == "Told earlier: Glycomet, Paracetamol; no others"
    assert s.main["Q16_reason"]["value"] == "Told earlier, under: hypertension" and s.next_id(s.now) == "Q17"
    say(before, {"answers": {"Q16": "Yes, the doctor prescribed them"}})  # whether there are others was not said: asked, and only that
    assert before.next_id(before.now) == "Q16_details" and before.text("Q16_details").startswith("Besides Glycomet, Paracetamol, are you taking any other medicines?")
    say(before, {"answers": {"Q16_details": "no others"}})
    assert before.main["Q16_details"]["value"].endswith("; no others") and before.next_id(before.now) == "Q17"
    say(also, {"answers": {"Q16": "Yes, by my doctor", "Q16_details": "Crocin 500 mg when needed"}})  # one more: taken down, and asked what it is for
    assert also.main["Q16_details"]["value"] == "Told earlier: Glycomet, Paracetamol. Also: Crocin 500 mg when needed" and also.next_id(also.now) == "Q16_reason"
    assert also.text("Q16_reason") == "What condition is each of the other medicines for?"


def test_half_an_answer_is_put_together_and_read_back():
    s = flow.State()
    walk(s, {"Q2": DIABETES, "C1.management": ["Insulin"]}, upto="C1.insulin")
    _, problems = say(s, {"answers": {"C1.insulin": "L units"}})  # a dose is a number
    assert "no number is in it" in problems[0] and s.next_id(s.now) == "C1.insulin"
    say(s, {"answers": {"C1.insulin": "L units"}})
    assert s.conditions["C1"]["answers"]["insulin"]["flag"] == "the dose was not told as a number"
    walk(s, upto="C1.sugar_readings")
    say(s, {"answers": {"C1.sugar_readings": "Fasting was 17"}, "more": {"C1.sugar_readings": "HbA1c and post-meal"}})
    cur, problems = say(s, {"answers": {"C1.sugar_readings": "Around 90"}})
    a = s.conditions["C1"]["answers"]["sugar_readings"]
    assert cur == "C1.sugar_readings" and a["value"] == "Fasting was 17; Around 90" and "Say exactly that back" in problems[0] and s.next_id(s.now) == "C1.sugar_readings"
    wrong = copy.deepcopy(s)
    say(s, {"answers": {"C1.sugar_readings": "Yes"}}, said="Yes, that's right")
    a = s.conditions["C1"]["answers"]["sugar_readings"]
    assert a["value"] == "Fasting was 17; Around 90" and a["status"] == "answered" and "before" not in a and s.next_id(s.now) == "C1.hospitalized"
    say(wrong, {"answers": {"C1.sugar_readings": "fasting 117, post-meal 190"}}, said="No, fasting was 117 and after food 190")
    a = wrong.conditions["C1"]["answers"]["sugar_readings"]
    assert a["value"] == "fasting 117, post-meal 190" and a["status"] == "answered" and wrong.next_id(wrong.now) == "C1.hospitalized"
    s = flow.State()
    say(s, {"answers": {"consent": "Yes"}})
    say(s, {"answers": {"full_name": "Sumedha and"}})
    assert s.main["full_name"]["value"] == "Sumedha"


def test_the_model_says_itself_that_something_cannot_be():
    s = flow.State()
    walk(s, upto="height")
    for n in range(2):
        cur, problems = say(s, {"heard": "67 feet"}, act="impossible", said="I am around 67 feet")
        assert cur == "height" and not problems and s.next_id(s.now) == "height"  # it has said so already: nothing for the code to add
    say(s, {}, act="unclear")  # not made out: not counted with them
    assert s.odd["height"] == 2 and s.next_id(s.now) == "height"
    say(s, {"heard": "68 feet"}, act="impossible", said="68 feet")
    assert s.main["height"]["value"] == "68 feet" and s.main["height"]["flag"].startswith("unverified") and s.next_id(s.now) == "weight"
    _, problems = say(s, {"answers": {"weight": "900 kg"}})  # and where the model lets one through, the code says so
    assert "not possible as an adult's weight" in problems[0]
    for fine in ("1 quintal", "12 stone", "87 kgs", "190 pounds"):
        assert not flow.checks.odd_measure("weight", fine)[0], fine
    assert flow._tidy({"medicines": [{"name": "", "dose": ""}, {"name": "Telma", "dose": " 40 "}], "tests": [{"name": "", "result": ""}], "unclear": [], "status": "current"}) == {"medicines": [{"name": "Telma", "dose": "40"}], "status": "current"}


def test_what_the_model_is_shown():
    s = flow.State()
    walk(s, {"Q1": BP}, upto="C1.hospitalized")
    s.asked("C1.hospitalized")
    reading = flow_brain.user_message(s, "C1.hospitalized", [], "No.", "English", [], "")
    still = reading.split("Still open, in order:\n")[1].split("\n\n")[0]
    opens = reading.split("Opens only after your answer to C1.hospitalized:\n")[1].split("\n\n")[0]
    assert "C1.hospital_details" not in still and still.startswith("C1.hospitalized") and opens.startswith("C1.hospital_details") and "(only if hospitalized is Yes)" in opens
    assert "Answered:" in reading and "C1.medicines" not in opens  # only what this answer may open: the list does not grow
    words = flow_brain.user_message(s, "C1.hospitalized", [], "No.", "English", [], "C1.complications")
    assert "Answered:" not in words and "never read the form back" in words and "Opens only after" not in words and len(words) < len(reading)
    review = flow_brain.user_message(s, "other_information", [], "No.", "English", ["REVIEW. Say: ... The form holds:\nBP: ..."], "review_correct")
    assert "never read the form back" not in review and "The form holds" in review  # the summary before the declaration is said in full


def test_they_ask_for_a_person():
    s = flow.State()
    walk(s, upto="Q3")
    cur, problems = say(s, {}, act="human", said="Can I talk to a real person?")
    assert cur == "Q3" and s.stopping and "stop the examination here" in problems[0] and "nothing else" in problems[0] and not s.ended
    _, problems = say(s, {"answers": {"Q3": "No"}}, said="No.")  # "Shall I stop?" - "No.": not an answer to Q3
    assert "Q3" not in s.main and "want to go on" in problems[0] and not s.stopping and s.next_id(s.now) == "Q3"
    say(s, {"answers": {"Q3": "No"}}, said="No, no breathing problems")
    assert s.main["Q3"]["value"] == "No"
    say(s, {"answers": {"Q4": "No"}}, said="I don't want to talk to a machine")  # whatever the model made of it
    assert s.stopping and "Q4" not in s.main
    say(s, {}, said="Yes please")
    r = s.report()
    assert s.next_id() == flow.END and not r["complete"] and "asked to stop" in r["needs_review"][0]


# -- the words: the model's, one more request, or the script's sentence ------------------------
class Mind(flow_brain.FlowBrain):
    """The turn logic with a model that says what the test gives it, one answer a request."""

    def __init__(self, outputs):
        os.environ["TELEMER_RECORDER"] = "off"
        super().__init__("en-IN", t.call_log.Log())
        self.outputs, self.asked_for = list(outputs), []

    async def model(self, said, notes, speak_only, turn):
        self.asked_for.append((speak_only, list(notes)))
        out = self.outputs.pop(0)
        if isinstance(out, Exception):
            raise out
        for n in range(0, len(out), 9):
            yield out[n:n + 9]


async def heard(mind, said="words"):
    nxt, stream = await mind.plan(said, {"turn": mind.replies + 1})
    words = "".join([x async for x in stream])
    mind.heard_out(nxt)
    return nxt, words.strip()


def test_the_three_ways_to_the_words():
    async def go():
        m = Mind([
            '{"act":"answer","answers":{"consent":"Yes"},"next":"full_name"}\nThank you. May I have your full name?',
            '{"act":"answer","answers":{"full_name":"Asha Rao"},"next":"gender"}\nAnd your gender?', "And your date of birth, please?",
            '{"act":"answer","answers":{"date_of_birth":"1990-04-12"},"next":"Q1"}\nAny circulation problems?', RuntimeError("LLM answered 500"),
            "not json at all", "still no json", "Sorry, I missed that. Are you male or female?",
        ])
        m.heard_out("A2")
        assert await heard(m) == ("full_name", "Thank you. May I have your full name?") and len(m.asked_for) == 1  # 1. its own words
        assert await heard(m) == ("date_of_birth", "And your date of birth, please?")  # 2. it skipped a question: one request for the right one
        assert m.asked_for[-1][0] == "date_of_birth" and m.state.main["full_name"]["value"] == "Asha Rao"
        assert await heard(m) == ("gender", "What is your gender?")  # 3. that request failed: the script's own sentence
        assert await heard(m) == ("gender", "Sorry, I missed that. Are you male or female?")  # could not be read: nothing kept, asked again
        assert "gender" not in m.state.main and not m.outputs and len(m.asked_for) == 8  # never more than three requests a reply
        assert m.plain("gender") == "Sorry, could you please say that again? What is your gender?"
    asyncio.run(go())


def test_replies_about_the_call_itself_write_nothing():
    s = flow.State()
    walk(s, upto="Q3")
    _, problems = say(s, {}, said="What is the weather like today?", act="offtopic")
    assert "Q3" not in s.main and not problems and s.free["Q3"] == 1  # no failed try: the model says it only helps with this, and asks again

    cur, problems = say(s, {}, said="I don't have much time.", act="hurry")
    assert s.say == flow.HURRY and s.aside == "hurry" and not problems
    _, problems = say(s, {}, said="Let us finish it now.", act="repeat")
    assert "chose to go on now" in problems[0] and not s.aside and "Q3" not in s.main
    s.say = ""
    _, problems = say(s, {}, said="Please be quick.", act="hurry")  # asked once in a call: after that she only goes on, and skips nothing
    assert not s.say and "never skip or shorten" in problems[0]


def test_a_call_back_needs_their_words_a_day_and_a_time_and_their_yes():
    s = flow.State()
    walk(s, upto="Q3")
    say(s, {"why": "call me later", "when": {"day": "tomorrow"}}, said="No, nothing like that.", act="later")  # the label alone is not believed
    assert not s.callback and not s.flags and s.transcript[-1]["act"] == "unclear"
    _, problems = say(s, {"why": "I am driving", "when": {"day": "tomorrow"}}, said="I am driving now, call tomorrow.", act="later")
    assert "Ask which time suits them" in problems[0] and s.aside == "later" and "Q3" not in s.main
    _, problems = say(s, {"when": {"time": "5 in the evening"}}, said="Evening five.", act="later")
    assert "Say back: tomorrow, 5 in the evening" in problems[0] and s.aside == "later?"
    _, problems = say(s, {"when": {"time": "6 in the evening"}}, said="No, make it six.", act="later")  # changed: read back once more
    assert "Say back: tomorrow, 6 in the evening" in problems[0] and not s.ended
    say(s, {}, said="Yes, fine.")
    assert s.ended == "The applicant asked to be called back: tomorrow, 6 in the evening." and s.say.startswith("Thank you. We will call you back tomorrow, 6 in the evening")
    r = s.report()
    assert s.next_id(s.now) == flow.END and not r["complete"] and s.ended in r["needs_review"] and "Q3" not in s.main

    s = flow.State()
    walk(s, upto="Q3")
    say(s, {"why": "busy", "when": {"day": "today", "time": "in 10 minutes"}}, said="Busy, call in 10 minutes.", act="later")
    say(s, {}, said="No, let us do it now.", act="repeat")  # they go on after all: nothing is kept of it
    assert not s.callback and not s.ended and s.next_id(s.now) == "Q3"


def test_someone_else_answering_is_asked_about_and_flagged():
    s = flow.State()
    walk(s, upto="Q3")
    say(s, {"why": "she takes"}, said="No, nothing.", act="other_person")  # their words do not show it
    assert not s.flags and not s.say
    say(s, {"why": "He takes"}, said="He takes tablets for that.", act="other_person")
    assert s.say == "Just to check, am I still speaking with Asha Rao?" and s.aside == "person" and "someone else may be answering" in s.flags[0] and "Q3" not in s.main
    s.say = ""
    _, problems = say(s, {}, said="No, I am her husband.", act="other_person")
    assert "Ask politely for the applicant to answer in their own words" in problems[0] and s.aside == "applicant" and not s.say
    _, problems = say(s, {}, said="She cannot come now.", act="stop")  # ends the way any wish to stop does: asked once, then the team calls
    assert s.stopping and "someone from the team calls them back" in problems[0]

    s = flow.State()
    walk(s, upto="Q3")
    say(s, {"why": "let me ask him"}, said="Wait, let me ask him.", act="other_person")
    _, problems = say(s, {}, said="Yes, it is me.", act="repeat")
    assert not problems and not s.aside and s.next_id(s.now) == "Q3"


def test_a_test_or_an_operation_that_points_to_an_illness_is_asked_about_once():
    s = flow.State()
    walk(s, upto="Q13")  # no to Q11, the kidney question
    say(s, {"answers": {"Q13": "No"}, "points_to": "kidney_stones", "why": "a stone from my liver"}, said="No. They removed a stone from my kidney once.")
    assert not s.asks_about  # words they did not say: nothing is asked
    s.main.pop("Q13")
    say(s, {"answers": {"Q13": "No"}, "points_to": "kidney_stones", "why": "removed a stone from my kidney"}, said="No. They removed a stone from my kidney once.")
    q = s.asks_about["med_1"]
    assert s.main["Q13"]["value"] == "No" and q["question"].startswith("You mentioned removed a stone from my kidney. Earlier you said no when asked about this. Have you ever been diagnosed with or treated for")
    assert not s.conditions and s.next_id(s.now) == "med_1"  # only a question: the condition opens on their own yes
    say(s, {"answers": {"med_1": "Yes"}, "points_to": "kidney_stones", "why": "yes"}, said="Yes, two years ago.")
    assert [c["condition"] for c in s.conditions.values()] == ["kidney_stones"] and len(s.asks_about) == 1 and s.next_id(s.now).startswith("C1.")

    s = flow.State()
    walk(s, upto="Q13")
    say(s, {"answers": {"Q13": "No"}, "points_to": "kidney_stones", "why": "stone"}, said="No. I had a stone removed.")
    say(s, {"answers": {"med_1": "No"}})
    assert s.main["med_1"]["value"] == "No" and not s.conditions and s.next_id(s.now) == "Q14"  # a no is taken as it stands
    walk(s, upto="declaration")
    say(s, {"answers": {"declaration": "No"}})
    assert s.next_id(s.now) == flow.END and s.ended == "The applicant did not agree with the final declaration."  # not argued with: the team calls them


def test_her_own_sentences_are_spoken_as_they_stand():
    async def go():
        m = Mind(['{"act":"hurry","next":"Q3","why":"no time"}\nOkay, quickly then.'])
        walk(m.state, upto="Q3")
        m.current = "Q3"; m.heard_out("Q3")
        assert await heard(m, "I have no time") == ("Q3", flow.HURRY) and len(m.asked_for) == 1  # no words of the model's, and no second request
        m.state.hurried, m.state.aside = False, ""
        m.set_language("hi-IN")
        m.outputs = ['{"act":"hurry","next":"Q3","why":"time nahi hai"}\nx', "अभी जल्दी पूरा करें, या बाद में फ़ोन करूँ?"]
        assert (await heard(m, "mere paas time nahi hai"))[1] == "अभी जल्दी पूरा करें, या बाद में फ़ोन करूँ?" and "all of it and nothing else: Would you like to finish quickly" in m.asked_for[-1][1][0]  # another language: one request for that sentence
        shown = lambda: flow_brain.user_message(m.state, "Q3", [], "ok", "English", [], "")  # noqa: E731
        assert "- hurry, other_person: write no words" in flow_brain.SYSTEM and "You are arranging a call back" not in shown()
        m.state.aside = "later"
        assert "NOTE: You are arranging a call back" in shown()  # while she waits for a day and a time, the model is told how to read the reply
    asyncio.run(go())


def test_the_call_behaviours_hold_in_any_language_and_a_question_explained_is_still_open():
    s = flow.State()
    walk(s, upto="Q3")
    say(s, {"why": "वो रोज़ गोली लेते हैं"}, said="जी, वो रोज़ गोली लेते हैं।", act="other_person")  # Hindi letters: their words are found all the same
    assert s.say.startswith("Just to check, am I still speaking with") and "वो रोज़ गोली लेते हैं" in s.flags[0]
    s = flow.State()
    walk(s, upto="Q3")
    say(s, {"why": "ನಾಳೆ ಕರೆ ಮಾಡಿ", "when": {"day": "tomorrow", "time": "10 in the morning"}}, said="ಈಗ ಬೇಡ, ನಾಳೆ ಕರೆ ಮಾಡಿ, ಬೆಳಿಗ್ಗೆ ಹತ್ತು ಗಂಟೆಗೆ.", act="later")  # Kannada
    assert s.aside == "later?" and s.callback == {"day": "tomorrow", "time": "10 in the morning"}
    _, problems = say(s, {}, said="Seri, pannunga.")  # a yes our own lists do not know (Tamil in English letters), and the model did not say "later": asked once more, never dropped
    assert s.aside == "later?" and "Ask that again" in problems[0] and s.callback and not s.ended
    say(s, {}, said="Seri, pannunga.", act="later")  # the model reads it as agreeing: no word list of ours is needed
    assert s.ended == "The applicant asked to be called back: tomorrow, 10 in the morning."
    s = flow.State()
    walk(s, upto="Q3")
    say(s, {"why": "busy", "when": {"day": "today", "time": "at 6"}}, said="I am busy, call today at 6.", act="later")
    say(s, {}, said="ஆமாம், சரி.")  # and a yes in Tamil letters is known as it stands
    assert s.ended == "The applicant asked to be called back: today, at 6."
    s = flow.State()
    walk(s, upto="Q3")
    cur, problems = say(s, {"answers": {"Q3": "No"}}, said="अस्थमा क्या होता है?", act="question")  # they ask what a word means: explained, and not an answer
    assert cur == "Q3" and "Q3" not in s.main and not problems and s.next_id(s.now) == "Q3" and s.free["Q3"] == 1
    assert "what an illness or a word in it means" in flow_brain.SYSTEM and "it is not answered yet" in flow_brain.SYSTEM and "These five hold in every language" in flow_brain.SYSTEM


def test_a_new_condition_is_read_once_more_and_the_closing_words_are_the_scripts():
    async def go():
        m = Mind([])
        walk(m.state, upto="Q2")
        m.heard_out("Q2")
        m.outputs = ['{"act":"answer","answers":{"Q2":"Yes"},"new":[{"condition":"diabetes","name":"sugar"}],"next":"Q3"}\nAny breathing trouble?',
                     '{"act":"answer","new":[{"condition":"diabetes","name":"sugar","told":{"management":["Insulin"]}}],"next":"C1.type_and_diagnosed"}\nWhich type of diabetes, and since when?']
        assert await heard(m, "Yes, sugar, I take insulin") == ("C1.type_and_diagnosed", "Which type of diabetes, and since when?")
        assert "C1.<line>" in m.asked_for[-1][1][0] and m.state.conditions["C1"]["answers"]["management"]["value"] == ["Insulin"] and len(m.state.conditions) == 1
        walk(m.state, upto="review_correct")
        m.current = m.state.now
        m.outputs = ['{"act":"answer","answers":{"other_information":"No"},"next":"review_correct"}\nIs that all correct?', "Thank you. You told me of sugar, on insulin. Is all of that correct?"]
        m.state.main.pop("other_information"); m.current = "other_information"
        nxt, words = await heard(m)
        assert nxt == "review_correct" and words.startswith("Thank you. You told me") and "sugar:" in m.asked_for[-1][1][0]  # the summary is asked for on its own, with what the form holds
        m.outputs = ['{"act":"answer","answers":{"review_correct":"Yes"},"next":"declaration"}\nDo you agree?']
        assert await heard(m) == ("declaration", flow.MAIN_BY["declaration"]["question"])  # word for word
        m.outputs = ['{"act":"answer","answers":{"declaration":"Yes"},"next":"END"}\nBye!']
        assert await heard(m) == ("END", flow.MAIN_BY["goodbye"]["say"])
    asyncio.run(go())


def test_gemini_is_asked_with_a_word_to_the_caller_once_more_if_it_is_silent_and_only_so_often():
    async def go():
        m = Mind([])
        asked, said = [], []

        async def look_up(name):
            asked.append(name)
            if name == "slowex":
                await asyncio.sleep(30)
            if name == "kreptol" and asked.count(name) == 1:
                raise RuntimeError("Gemini answered 503")
            return {"known": name in ("zorvanex", "kreptol"), "name": name.title(), "generic": "", "uses": []}

        async def say_now(text):
            said.append((text, list(asked)))

        m.look_up, m.say_now, m.can_look_up = look_up, say_now, lambda: True
        was = flow_brain.checks.LOOKUP_SECS, flow_brain.checks.MAX_LOOKUPS
        flow_brain.checks.LOOKUP_SECS, flow_brain.checks.MAX_LOOKUPS = 0.05, 5
        walk(m.state, {"Q16": "Yes"}, upto="Q16_details")
        m.heard_out("Q16_details")
        m.outputs = ['{"act":"answer","answers":{"Q16_details":"Zorvanex 10 mg, Slowex, Kreptol, Mivaxin, Dulqor, Brantiz and Yelvorn"},"next":"Q16_reason"}\nAnd what is each one for?',
                     "I heard Slowex. Could you say that again, or spell it?"]
        nxt, words = await heard(m, "Zorvanex 10 mg, Slowex, Kreptol, Mivaxin, Dulqor, Brantiz and Yelvorn")
        assert said == [("Let me check these medicines.", [])]  # said before Gemini is asked, and once
        assert sorted(set(asked)) == sorted(["zorvanex", "slowex", "kreptol", "mivaxin", "dulqor"]) and len(m.looked) == 5  # so many in one call, and no more
        assert asked.count("slowex") == 2 and asked.count("kreptol") == 2 and asked.count("zorvanex") == 1  # no answer: once more, and that is all
        found = m.state.looked_up
        assert found["zorvanex"]["known"] and found["kreptol"]["known"] and found["slowex"] == {"known": False, "failed": True} and "skipped" in found["yelvorn"]
        assert nxt == "Q16_details" and "spell" in words and any("From Gemini" in f for f in m.state.flags)
        m.outputs = ['{"act":"answer","answers":{"Q16_details":"Zorvanex 10 mg and Slowex"},"next":"Q16_reason"}\nAnd what is each one for?']
        assert (await heard(m, "Zorvanex 10 mg and Slowex"))[0] == "Q16_reason" and len(asked) == 7 and len(said) == 1  # nothing is looked up twice
        m = Mind(['{"act":"answer","answers":{"Q16_details":"Zorvanex 10 mg"},"next":"Q16_reason"}\nAnd what is it for?', "Could you spell that for me?"])
        m.look_up, m.say_now = look_up, say_now  # nobody to ask (no key): no word to the caller, and no request
        walk(m.state, {"Q16": "Yes"}, upto="Q16_details")
        m.heard_out("Q16_details")
        assert (await heard(m, "Zorvanex 10 mg"))[0] == "Q16_details" and len(asked) == 7 and len(said) == 1 and m.state.looked_up["zorvanex"]["known"] is False
        flow_brain.checks.LOOKUP_SECS, flow_brain.checks.MAX_LOOKUPS = was
        assert flow_brain.checks.MAX_LOOKUPS == 10 and flow_brain.checks.LOOKUP_TRIES == 2
    asyncio.run(go())


# -- what the real calls of 23 Dec got wrong -------------------------------------------------------
def test_an_answer_to_a_question_not_asked_yet_is_not_kept():
    s = flow.State()
    walk(s, upto="Q1")
    _, problems = say(s, {"answers": {"Q1": "No", "Q7": "No", "Q10": "No", "Q11": "No"}}, said="No. Take a no for all the further questions.")
    assert s.main["Q1"]["value"] == "No" and not {"Q7", "Q10", "Q11"} & set(s.main) and "have not been asked yet" in problems[0] and "Q7, Q10, Q11" in problems[0]
    asked = walk(s)
    assert {"Q7", "Q10", "Q11"} <= set(asked) and s.report()["complete"]  # each is asked in its turn
    s = flow.State()  # "No scans", heard as "No skins" and filed under the skin question, while a condition is being asked about
    walk(s, {"Q6": {"answers": {"Q6": "Yes"}, "new": [{"condition": "cancer", "name": "cancer"}]}}, upto="C1.last_scan")
    say(s, {"answers": {"Q7": "No"}}, said="No skins.")
    assert "Q7" not in s.main and s.next_id(s.now) == "C1.last_scan"
    s = flow.State()  # an answer that comes one question late is for a question they did hear: kept
    walk(s, {"weight": {"act": "unclear"}}, upto="weight")
    say(s, {}, act="unclear")
    say(s, {}, act="unclear")
    say(s, {}, act="unclear")
    assert s.next_id(s.now) == "Q1"
    say(s, {"answers": {"weight": "65 kilograms"}}, said="65 kilograms")
    assert s.main["weight"]["value"] == "65 kilograms" and s.next_id(s.now) == "Q1"


def test_the_date_of_birth_with_a_row_of_numbers_after_it():
    s = flow.State()
    walk(s, upto="date_of_birth")
    say(s, {"answers": {"date_of_birth": "2009-01-01"}}, said="ಒಂದು date of birth 1-1-2009, 1-2-3-4-5-6-7-8-9-10.")
    assert s.main["date_of_birth"]["value"] == "2009-01-01"
    assert flow.speech.said_date("15 March 2001, sorry, 5 March 2001", "2001-03-15") == "2001-03-05" and flow.speech.said_date("1 1 2001", "2001-01-11") == "2001-01-01"


def test_a_medicine_is_not_an_illness_and_one_taken_back_leaves_the_no_they_gave():
    s = flow.State()
    walk(s, upto="Q3")
    say(s, {"answers": {"Q3": "No"}, "new": [{"condition": "diabetes", "name": "Metformin"}]}, said="No. I take Metformin.")
    assert not s.conditions and s.main["Q2"]["value"] == "No" and "takes Metformin" in s.notes
    assert s.text("med_1") == "You mentioned Metformin. Have you ever been diagnosed with diabetes?"  # asked about, never assumed
    s = flow.State()
    walk(s, upto="Q3")
    say(s, {"answers": {"Q3": "No"}, "new": [{"condition": "diabetes", "name": "sugar"}]}, said="No. But I have sugar.")
    assert s.shown(s.main["Q2"]) == "Yes, told later: sugar" and any("told later" in f for f in s.flags)
    say(s, {"drop": ["C1"]}, said="Who said I have sugar? I do not.")
    assert s.shown(s.main["Q2"]) == "No" and not any("told later" in f for f in s.flags) and "Took back: sugar." in s.flags


def test_a_clear_no_stays_when_they_go_on_to_tell_of_something_else():
    s = flow.State()
    walk(s, upto="Q4")
    say(s, {"answers": {"Q4": "No"}, "new": [{"condition": "hypertension", "name": "hypertension"}]}, said="No, but I had hypertension.")
    assert s.main["Q4"]["value"] == "No" and s.next_id(s.now) == "C1.diagnosed"
    asked = walk(s)
    assert "Q4" not in asked and "Q5" in asked
    s = flow.State()  # no "no" in their words: what they told answers another question, and this one is still to be asked
    walk(s, upto="Q4")
    say(s, {"answers": {"Q4": "No"}, "new": [{"condition": "hypertension", "name": "hypertension"}]}, said="I have hypertension.")
    assert "Q4" not in s.main


def test_nothing_else_keeps_what_was_told_and_an_old_note_goes():
    s = flow.State()
    walk(s, {"Q1": BP, "C1.on_medication": {"answers": {"C1.on_medication": "Yes"}, "note": "takes Telma, Foritragx and Losar"}}, upto="C1.medicines")
    assert s.notes == ["takes Telma, Foritragx and Losar"]
    say(s, {"answers": {"C1.medicines": "Telma 40 mg, once daily"}}, said="Telma 40 mg, once daily")
    assert not s.notes  # the names as first heard: out of date once the medicines are on the form
    walk(s, {"Q7": {"answers": {"Q7": "No"}, "note": "takes Ecosprin daily"}}, upto="Q16")
    assert s.notes == ["takes Ecosprin daily"]  # told elsewhere: it stays
    say(s, {"answers": {"Q16": "Yes", "Q16_details": "Glycomet, same as the earlier ones"}, "more": {"Q16_details": "dosage"}}, said="Yes, I also take Glycomet, same as the earlier ones")
    assert not s.unknown and s.next_id(s.now) == "Q16_details"  # "earlier" and "also" are no medicines
    say(s, {"answers": {"Q16_details": "no others"}}, said="Yes, that's it.")
    assert "Glycomet" in s.main["Q16_details"]["value"] and s.main["Q16_details"]["status"] == "answered" and s.next_id(s.now) == "Q16_reason"
    assert not flow.checks.doubts("Told earlier: Telma. Also: Glycomet") and flow.checks.doubts("Zorvanex same dosage as earlier ones") == [("zorvanex", "")]


def test_never_answers_when_and_a_reading_is_its_numbers():
    s = flow.State()
    walk(s, {"Q6": {"answers": {"Q6": "Yes"}, "new": [{"condition": "cancer", "name": "cancer"}]}}, upto="C1.last_scan")
    _, problems = say(s, {"answers": {"C1.last_scan": "no scans"}}, said="No scans.")
    assert not problems and s.conditions["C1"]["answers"]["last_scan"]["value"] == "no scans" and s.next_id(s.now) == "C1.recurrence_or_spread"
    s = flow.State()
    walk(s, {"Q1": BP}, upto="C1.bp_latest")
    say(s, {"answers": {"C1.bp_latest": "2 weeks ago"}}, said="It would be two weeks ago.")
    a = s.conditions["C1"]["answers"]["bp_latest"]
    assert a["status"] == "partial" and a["more"] == "the two numbers of the reading" and s.next_id(s.now) == "C1.bp_latest"
    s = flow.State()
    walk(s, {"Q1": BP}, upto="C1.bp_latest")
    say(s, {"answers": {"C1.bp_latest": "one thirty over eighty five"}}, said="one thirty over eighty five")
    assert s.conditions["C1"]["answers"]["bp_latest"]["status"] == "answered"
    odd = flow.checks.odd_time
    born = flow.date(2009, 1, 1)
    assert "1997 cannot be the year" in odd("What was your date of diagnosis?", "date", "Jan 97", born) and not odd("When?", "date", "Jan 97", flow.date(1980, 1, 1))
    assert not odd("When?", "date", "March 12", born) and "not a day in the calendar" in odd("When?", "date", "March 32nd", born)


def test_a_joke_is_not_kept_as_a_weight_and_they_may_end_the_call():
    s = flow.State()
    walk(s, upto="weight")
    for heard in ("1750 kilograms", "weight of a baby elephant", "weight of a lion"):
        say(s, {"heard": heard}, said=heard, act="impossible")
    r = s.report()
    assert r["applicant"]["weight"] == "" and s.next_id(s.now) == "Q1" and any('last heard: "weight of a lion"' in x for x in r["needs_review"])
    s = flow.State()
    walk(s, upto="weight")
    for _ in range(3):
        say(s, {"heard": "1750 kilograms"}, said="1750", act="impossible")
    assert s.report()["applicant"]["weight"] == "1750 kilograms"  # a number said three times is kept as they said it, for a person to look at
    s = flow.State()
    walk(s, upto="Q5")
    _, problems = say(s, {"answers": {"Q5": "No"}}, said="Yeah, mark it as no yourself and then maybe end the call. Completely exhausted.")
    assert s.stopping and "stop the examination here" in problems[0] and "Q5" not in s.main
    s = flow.State()
    walk(s, upto="Q5")
    say(s, {"answers": {"Q5": "No"}}, said="No. Please do not end the call, I will answer.")
    assert not s.stopping and s.main["Q5"]["value"] == "No"


def test_one_word_of_another_language_does_not_change_the_language():
    m = Mind([])
    m.current = "date_of_birth"
    assert not m.may_switch("kn-IN", "ಒಂದು date of birth 1-1-2009, 1-2-3-4-5-6-7-8-9-10.")
    assert m.may_switch("kn-IN", "ನನಗೆ ಅರ್ಥ ಆಗ್ತಿಲ್ಲ") and m.may_switch("kn-IN", "Illa amma, gottilla") and not m.may_switch("kn-IN", "I do not know that")
    head = {"act": "repeat", "next": "date_of_birth", "lang": "kn-IN"}
    m.fixed = False  # no language was chosen on the page
    m.set_language("kn-IN")
    assert m.language(head, "Artha aagilla nanage Englishalli kelu.") and m.lang == "en-IN"  # asked for in Kannada, in English letters


def test_the_call_of_24_dec_language_never_locked_an_illness_of_the_other_sex_and_one_before_its_time():
    m = Mind([])
    m.fixed, m.current = False, "Q3"
    assert not m.language({"lang": "en-IN"}, "English around 20 years back.") and m.lang == "en-IN"  # a language named by the way...
    assert m.language({"lang": "kn-IN"}, "Naanu answer maadteeni.") and m.lang == "kn-IN"  # ...locks nothing: the next reply in another one is followed
    assert not m.language({"lang": "en-IN"}, "No, sorry.") and m.language({"lang": "en-IN"}, "I am a male, I do not have that.") and m.lang == "en-IN"

    s = flow.State()
    walk(s, upto="Q8")  # a man (WHO)
    _, problems = say(s, {"answers": {"Q8": "No"}, "new": [{"condition": "hormonal", "name": "PCOS and PCOD"}]}, said="No, I don't have any. I have PCOS and PCOD.")
    assert not s.conditions and "condition of women" in problems[-1] and "they said they are male" in problems[-1]
    assert s.flags == ["PCOS and PCOD: told of, but the form says male. Not recorded: check the gender or the illness."]
    say(s, {"answers": {"Q9": "No"}, "new": [{"condition": "hormonal", "name": "pituitary problem"}, {"condition": "pregnancy", "name": "pregnancy"}]}, said="No. A pituitary problem, and I am pregnant.")
    assert [c["name"] for c in s.conditions.values()] == ["pituitary problem"] and s.flags[-1].startswith("pregnancy: told of, but the form says male")  # the same kind under a name of his own is taken

    day = flow.checks.date(2026, 12, 24)
    assert flow.checks.too_early("COVID-19, March 2015", "COVID", 2019, day) == "2015 cannot be the year: COVID was first known in 2019"
    assert "2016" in flow.checks.too_early("ten years back", "COVID", 2019, day) and not flow.checks.too_early("in 2021, Dolo 650 mg for 5 days", "COVID", 2019, day)
    s = flow.State()
    walk(s, upto="Q19")
    say(s, {"answers": {"Q19": "Yes"}, "new": [{"condition": "fever_covid_dengue_typhoid", "name": "COVID-19"}]}, said="Yes, I had COVID-19.")
    cur, problems = say(s, {"answers": {"C1.diagnosis_and_date": "COVID-19, in 2015"}}, said="COVID-19, in 2015.")
    assert cur == "C1.diagnosis_and_date" and "first known in 2019" in " ".join(problems) and s.next_id(s.now) == cur, problems
    s = flow.State()
    walk(s, upto="Q19")
    say(s, {"answers": {"Q19": "Yes"}, "new": [{"condition": "fever_covid_dengue_typhoid", "name": "typhoid"}]}, said="Yes, I had typhoid.")
    cur, problems = say(s, {"answers": {"C1.diagnosis_and_date": "typhoid, in 2015"}}, said="Typhoid, in 2015.")
    assert not problems and s.next_id(s.now) != cur  # the year is wrong for COVID only


# -- the decision model (prism.py): a second opinion, behind TELEMER_PRISM ------------------------------
def choice(name, p=0.97):
    return {"type": "choice", "choice": name, "confidence": p, "probabilities": {name: p}}


def test_what_a_second_reading_takes_back():
    weigh = flow_brain.prism.weigh
    yes = {"act": "answer", "answers": {"Q1": "Yes"}, "next": "C1.diagnosed"}
    assert weigh(yes, "Q1", True, {"doing": choice("answer"), "answer": choice("yes")}) == (yes, "", "")  # they agree: nothing changes
    new, why, told = weigh(yes, "Q1", True, {"doing": choice("answer"), "answer": choice("none")})  # "65 kilograms", read as a yes
    assert new["answers"] == {} and "no yes or no" in why and "NOT saved" in told and "Q1" in told
    new, why, told = weigh(yes, "Q1", True, {"doing": choice("answer"), "answer": choice("no")})
    assert new["answers"] == {} and "says no" in why and "yes or a no" in told
    assert weigh(yes, "Q1", True, {"doing": choice("answer"), "answer": choice("none", 0.7)})[1] == ""  # not sure enough: the model's reading stands
    assert weigh(yes, "Q1", True, {})[1] == "" and weigh(yes, "Q1", True, {"answer": {"type": "choice"}})[1] == ""  # no answer from it: nothing changes
    new, why, told = weigh({"act": "answer", "answers": {"Q5": "No"}, "next": "Q6"}, "Q5", True, {"doing": choice("stop"), "answer": choice("no")})
    assert new["act"] == "stop" and "answers" not in new and not told  # "mark it as no and end the call": asked whether to stop, before anything is noted
    new, why, _ = weigh({"act": "answer", "answers": {"C1.since": "long"}, "new": [{"condition": "x", "name": "y"}]}, "C1.since", False, {"doing": choice("other")})
    assert new == {"act": "unclear"} and "not about the question" in why  # talk to somebody else in the room
    text = {"act": "answer", "answers": {"C1.since": "2019"}}
    assert weigh(text, "C1.since", False, {"doing": choice("answer"), "answer": choice("none")}) == (text, "", "")  # only yes-or-no questions have a yes or a no
    unclear = {"act": "unclear", "next": "Q1"}
    assert weigh(unclear, "Q1", True, {"doing": choice("answer"), "answer": choice("yes")}) == (unclear, "", "")  # it never adds an answer


class Second(Mind):
    """A mind with a pretend decision model: ``opinions`` maps a question's id to its answer; what was asked is kept."""

    def __init__(self, outputs, opinions):
        super().__init__(outputs)
        self.opinions_given, self.decided = opinions, []

    async def decision(self, state, questions, secs):
        self.decided.append((state, questions))
        if isinstance(self.opinions_given, Exception):
            raise self.opinions_given
        return {k: self.opinions_given[k] for k in questions if k in self.opinions_given}, 120


def test_the_second_reading_in_a_call():
    async def go():
        from unittest import mock
        with mock.patch.dict(os.environ, {"TELEMER_PRISM": "on"}):
            m = Second(['{"act":"answer","answers":{"Q1":"Yes"},"next":"Q1"}\nWhich one is it?', "Sorry, was that a yes or a no?"], {"doing": choice("answer"), "answer": choice("none")})
            walk(m.state, upto="Q1")
            m.heard_out("Q1")
            nxt, words = await heard(m, "65 kilograms")
            state, questions = m.decided[0]
            assert state["The applicant replied"] == "65 kilograms" and "circulatory" in state["The examiner asked"] and set(questions) == {"doing", "answer"}
            assert nxt == "Q1" and words == "Sorry, was that a yes or a no?" and "Q1" not in m.state.main  # nothing was noted, and it is asked again
            assert "no clear yes or no" in m.asked_for[-1][1][0] and m.state.free["Q1"] == 1 and m.budget.tokens == 120 and m.log.use["prism_tokens"] == 120
            m.outputs = ['{"act":"answer","answers":{"Q1":"Yes"},"next":"Q1"}\nWhich one is it?']
            nxt, _ = await heard(m, "65 kilograms, I said")  # once a question: now the model's reading stands, with a flag
            assert m.state.main["Q1"]["value"] == "Yes" and any("second reading did not agree" in f for f in m.state.flags)
            # an illness the reply does not tell of
            m = Second(['{"act":"answer","answers":{"C1.on_medication":"Yes"},"new":[{"condition":"diabetes","name":"diabetes"}],"next":"C1.medicines"}\nWhich ones?'],
                       {"doing": choice("answer"), "answer": choice("yes"), "c0": {"type": "noul", "noul": 0.02}})
            walk(m.state, {"Q1": BP}, upto="C1.on_medication")
            m.current = "C1.on_medication"; m.heard_out("C1.on_medication")
            nxt, _ = await heard(m, "Yes, I take some tablets")
            assert list(m.state.conditions) == ["C1"] and nxt == "C1.medicines" and "diabetes" in m.decided[-1][1]["c0"]["instructions"]
            # it does not answer: the call goes on as without it, and after three failures in a row it is not asked again
            m = Second(['{"act":"answer","answers":{"Q1":"No"},"next":"Q2"}\nAny hormonal trouble?', '{"act":"answer","answers":{"Q2":"No"},"next":"Q3"}\nAny breathing trouble?',
                        '{"act":"answer","answers":{"Q3":"No"},"next":"Q4"}\nEars?', '{"act":"answer","answers":{"Q4":"No"},"next":"Q5"}\nStomach?'], RuntimeError("Prism answered 503"))
            walk(m.state, upto="Q1")
            m.heard_out("Q1")
            for want in ("Q2", "Q3", "Q4", "Q5"):
                assert (await heard(m, "No"))[0] == want
            assert len(m.decided) == 3 and m.budget.fails == 3 and not m.budget.open()
            # the limit for one call
            m = Second(['{"act":"answer","answers":{"Q1":"No"},"next":"Q2"}\nAny hormonal trouble?'], {})
            m.budget = flow_brain.prism.Budget(rupees=0.0001)
            walk(m.state, upto="Q1")
            m.heard_out("Q1")
            assert (await heard(m, "No"))[0] == "Q2" and not m.decided
        m = Second(['{"act":"answer","answers":{"Q1":"Yes"},"next":"Q1"}\nWhich one is it?'], {"doing": choice("answer"), "answer": choice("none")})
        walk(m.state, upto="Q1")
        m.heard_out("Q1")
        await heard(m, "65 kilograms")
        assert not m.decided and m.state.main["Q1"]["value"] == "Yes"  # switched off: nothing is asked of it, and nothing changes
    asyncio.run(go())


def test_the_words_are_checked_only_when_all_of_it_is_on():
    async def go():
        from unittest import mock
        outputs = ['{"act":"answer","answers":{"Q1":"No"},"next":"Q2"}\nNoted. When was your last scan?', "Do you have any hormonal problems?"]
        with mock.patch.dict(os.environ, {"TELEMER_PRISM": "all"}):
            m = Second(list(outputs), {"doing": choice("answer"), "answer": choice("no"), "asks": choice("other")})
            walk(m.state, upto="Q1")
            m.heard_out("Q1")
            nxt, words = await heard(m, "No")
            asked = [q for _, q in m.decided if "asks" in q]
            assert nxt == "Q2" and words == m.state.text("Q2") and len(asked) == 2  # neither request asked it: the script's own sentence
            m = Second(list(outputs), {"doing": choice("answer"), "answer": choice("no"), "asks": choice("same")})
            walk(m.state, upto="Q1")
            m.heard_out("Q1")
            assert await heard(m, "No") == ("Q2", "Noted. When was your last scan?")  # it says the words are right: they are spoken
        with mock.patch.dict(os.environ, {"TELEMER_PRISM": "on"}):
            m = Second(list(outputs), {"doing": choice("answer"), "answer": choice("no"), "asks": choice("other")})
            walk(m.state, upto="Q1")
            m.heard_out("Q1")
            assert await heard(m, "No") == ("Q2", "Noted. When was your last scan?") and not [q for _, q in m.decided if "asks" in q]
    asyncio.run(go())


def test_the_replay_stops_at_its_limit_and_never_asks_twice():
    import tempfile
    from unittest import mock

    import prism_replay
    asked = []

    async def decide(http, key, state, questions, secs=0):
        asked.append(state)
        if state == "fails":
            raise RuntimeError("Prism answered 500")
        return {"doing": choice("answer")}, 100_000  # Rs 0.40 a request

    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(prism_replay, "SPEND", Path(tmp) / "spend.json"), mock.patch.object(prism_replay, "GAP", 0), \
            mock.patch.object(prism_replay.prism, "decide", decide), mock.patch.object(prism_replay.call_log, "api_key", lambda: "test-key"):
        todo = [{"what": "reply", "args": (f"reply {n}", {})} for n in range(10)]
        done = asyncio.run(prism_replay.run(todo, 1.0))
        assert len(done) == 2 and prism_replay.spent() == {"tokens": 200_000, "requests": 2, "largest": 100_000}  # the third would pass Rs 1
        assert not asyncio.run(prism_replay.run([{"what": "reply", "args": ("once more", {})}], 1.0)) and len(asked) == 2  # a later run counts what the earlier ones spent
        asked.clear()
        done = asyncio.run(prism_replay.run([{"what": "reply", "args": ("fails", {})} for _ in range(10)], 20.0))
        assert len(asked) == 3 and all("error" in r for r in done)  # three failures in a row end it, and none is tried again
    assert prism_replay.HARD_LIMIT == 20


# -- what the call of 24 Dec got wrong ---------------------------------------------------------------
def test_not_knowing_one_part_does_not_close_the_whole_answer():
    assert flow.only_unknown("I don't know") and flow.only_unknown("don't know name") and flow.only_unknown("No, I don't remember the exact date")
    assert not flow.only_unknown("Metformin 20 mg, Udapa 26 mg, Telmisartan dosage don't know") and not flow.only_unknown("don't know the date, but I was 22") and not flow.only_unknown("2019")
    s = flow.State()
    walk(s, {"Q1": BP, "C1.on_medication": "Yes"}, upto="C1.medicines")
    said = "The Amlodipine is maybe five mg and Telma is forty mg and the Losar I don't know the dosage of that."
    say(s, {"answers": {"C1.medicines": "Amlodipine 5 mg, Telma 40 mg, Losar dosage don't know"}, "more": {"C1.medicines": "frequency"}}, said=said)
    a = s.conditions["C1"]["answers"]["medicines"]
    assert a["status"] == "partial" and a["more"] == "frequency" and s.next_id(s.now) == "C1.medicines"  # an answer, with something still to ask: not "does not know"
    say(s, {"answers": {"C1.medicines": "all once daily"}}, said="All of them once a day.")
    say(s, {}, said="Yes.")  # read back, and right
    assert s.conditions["C1"]["answers"]["medicines"]["status"] == "answered" and {"Amlodipine", "Telma", "Losar"} <= set(s.told_before()[0])  # and "Earlier you mentioned ..." names them
    s = flow.State()
    walk(s, {"Q6": {"answers": {"Q6": "Yes"}, "new": [{"condition": "cancer", "name": "cancer"}]}, "C1.treatments": ["Surgery"]}, upto="C1.surgery_details")
    say(s, {"answers": {"C1.surgery_details": "don't know name"}, "more": {"C1.surgery_details": "date and hospital stay"}}, said="I don't know the name of the surgery.")
    assert s.next_id(s.now) == "C1.surgery_details"  # the date and the stay are still asked for, once
    say(s, {"answers": {"C1.surgery_details": "don't know"}, "more": {"C1.surgery_details": "date and hospital stay"}}, said="I don't know any of it.")
    assert s.next_id(s.now) != "C1.surgery_details" and s.report()["conditions"][0]["answers"][3]["status"] == "done"


def test_a_moment_to_think_is_not_an_i_do_not_know():
    s = flow.State()
    walk(s, {"Q1": BP}, upto="C1.last_consultation")
    cur, problems = say(s, {"answers": {"C1.last_consultation": "don't know"}}, said="uh, just a second. Let me uh remember that.")
    assert "last_consultation" not in s.conditions["C1"]["answers"] and "take their time" in problems[0] and "nothing else" in problems[0]
    assert s.next_id(s.now) == cur and s.waited == len(s.transcript) and s.free[cur] == 1 and s.transcript[-1]["act"] == "wait"
    for _ in range(4):  # however long they think: it is never left unanswered because of that
        say(s, {}, said="Just a minute, I am still recalling.", act="repeat")
    assert s.next_id(s.now) == cur
    say(s, {"answers": {cur: "one week ago"}}, said="Just a second... yes, it was one week ago.")  # the answer came with it: taken
    assert s.conditions["C1"]["answers"]["last_consultation"]["value"] == "one week ago"
    s = flow.State()
    walk(s, upto="Q5")
    _, problems = say(s, {}, said="Sorry, just a minute. What was the previous question?", act="repeat")
    assert not problems and s.transcript[-1]["act"] == "repeat"  # they ask something: that is answered, not waited out
    _, problems = say(s, {"answers": {"Q5": "No"}}, said="No. Give me one second, someone is at the door.")
    assert s.main["Q5"]["value"] == "No" and not problems  # an answer, and then a word about waiting: the answer stands

    async def go():
        m = Mind(['{"act":"answer","answers":{"C1.last_consultation":"don\'t know"},"next":"C1.controlled"}\nTake your time. Is it well controlled?', "Please take your time. I will wait."])
        walk(m.state, {"Q1": BP}, upto="C1.last_consultation")
        m.current = "C1.last_consultation"; m.heard_out("C1.last_consultation")
        before = flow_brain.time.monotonic()
        assert await heard(m, "Just a second, let me recall.") == ("C1.last_consultation", "Please take your time. I will wait.")
        assert m.patient_until >= before + flow_brain.PATIENCE - 1  # and nobody asks "are you still there?" for a while
    asyncio.run(go())


def test_the_same_illness_is_on_the_form_once():
    covid = [{"condition": "fever_covid_dengue_typhoid", "name": "COVID"}]
    s = flow.State()
    asked = walk(s, {"Q3": {"answers": {"Q3": "No"}, "new": covid}, "Q19": {"answers": {"Q19": "Yes"}, "new": [{**covid[0], "name": "COVID-19", "another": True}]}})
    assert len(s.conditions) == 1 and sum(a.endswith(".diagnosis_and_date") for a in asked) == 1 and s.main["Q19"]["value"] == "Yes"
    s = flow.State()  # two illnesses of a kind with names of their own are two
    walk(s, {"Q10": {"answers": {"Q10": "Yes"}, "new": [{"condition": "fracture_accident", "name": "leg fracture"}, {"condition": "fracture_accident", "name": "arm fracture", "another": True}]}}, upto="Q11")
    assert len(s.conditions) == 2


def test_the_summary_is_not_worded_again_and_a_yes_before_its_end_is_flagged():
    async def go():
        from unittest import mock
        m = Mind([])
        walk(m.state, upto="review_correct")
        m.current = "review_correct"
        nxt, stream = await m.plan("", {"turn": 99}, silent=True)
        words = "".join([x async for x in stream])
        assert nxt == "review_correct" and words == "Are you still there? " + m.state.text("review_correct") and not m.asked_for  # fixed words: the model is not asked
        m.current = "declaration"
        nxt, stream = await m.plan("", {"turn": 99}, silent=True)
        assert "".join([x async for x in stream]) == "Are you still there? " + flow.MAIN_BY["declaration"]["question"]
        for whole in (False, True):
            m = Mind(['{"act":"answer","answers":{"other_information":"No"},"next":"review_correct"}\nAll correct?', "Thank you. Nothing was told. Is that correct?",
                      '{"act":"answer","answers":{"review_correct":"Yes"},"next":"declaration"}\nDo you agree?'])
            walk(m.state, upto="other_information")
            m.current = "other_information"; m.heard_out("other_information")
            assert (await heard(m, "No"))[0] == "review_correct" and m.is_summary
            if whole:
                m.heard_whole()
            assert (await heard(m, "Yes, all correct"))[0] == "declaration"
            assert any("before it had been read out to its end" in f for f in m.state.flags) is not whole
        with mock.patch.dict(os.environ, {"TELEMER_PRISM": "on"}):  # "anything else?" has no second reading of its yes or no
            m = Second(['{"act":"answer","answers":{"Q11":"Yes"},"next":"Q12"}\nAny blood disorders?'], {"doing": choice("answer"), "answer": choice("no")})
            walk(m.state, {"Q10": {"answers": {"Q10": "No"}, "new": [{"condition": "kidney_prostate_uti", "name": "left kidney not working"}]}}, upto="Q11")
            m.current = "Q11"; m.heard_out("Q11")
            assert (await heard(m, "No."))[0] == "Q12" and m.state.main["Q11"]["value"] == "Yes" and set(m.decided[0][1]) == {"doing"}
            m = Second(['{"act":"answer","answers":{"C1.last_consultation":"don\'t know"},"next":"C1.controlled"}\nIs it well controlled?', "Please take your time."],
                       {"doing": choice("wait")})
            walk(m.state, {"Q1": BP}, upto="C1.last_consultation")
            m.current = "C1.last_consultation"; m.heard_out("C1.last_consultation")
            assert await heard(m, "Mmm, that I will have to think about for a bit.") == ("C1.last_consultation", "Please take your time.")  # no word of ours for it: Prism heard it
    asyncio.run(go())


# -- whole calls ------------------------------------------------------------------------------
def test_the_model_can_be_gemini():
    import os
    from unittest import mock

    import server
    msgs = [{"role": "user", "content": "hello"}]
    with mock.patch.dict(os.environ, {"TELEMER_LLM": ""}), mock.patch.object(server, "gemini_key", lambda: "g-key"):
        url, headers, body = server.llm_request("s-key", msgs, 0.2, 900)
        assert url.endswith("/v2/chat/completions") and headers == {"api-subscription-key": "s-key"} and body["model"] == server.LLM_MODEL and "reasoning_effort" not in body
    with mock.patch.dict(os.environ, {"TELEMER_LLM": "gemini"}), mock.patch.object(server, "gemini_key", lambda: "g-key"):
        url, headers, body = server.llm_request("s-key", msgs, 0.2, 900)
        assert url == server.GEMINI_CHAT and headers == {"Authorization": "Bearer g-key"} and "s-key" not in str(headers)
        assert body["model"] == "gemini-3.6-flash" and body["reasoning_effort"] == "minimal" and body["stream"] and body["stream_options"] == {"include_usage": True}
    with mock.patch.dict(os.environ, {"TELEMER_LLM": "gemini"}), mock.patch.object(server, "gemini_key", lambda: ""):  # no key: nothing changes
        assert server.llm_name() == server.LLM_MODEL and server.llm_request("s-key", msgs, 0, 700)[0].endswith("/v2/chat/completions")


def reader(answers, wrong=(), silent=()):
    """A model that fills the form from ``answers`` (the rest: a plain no) and names the next line as the form shows it."""
    left, dumb = list(wrong), list(silent)

    def brain(cur, said, msg):
        if cur is None and '"lines"' in msg:  # the recorder
            return json.dumps({"status": "current", "diagnosed": "2019", "medicines": [{"name": "Glycomet", "dose": "500 mg", "frequency": "twice a day"}]})
        if "Write only the words" in msg:
            ask = (re.findall(r"Ask exactly this now: (\S+)", msg) or ["closing"])[0]
            if ask in dumb:
                dumb.remove(ask)
                return ""
            return f"Asking no{ask} now, all right?"
        lines = msg.split("Still open, in order:\n")[1].split("\n\n")[0].splitlines()
        got = answers.get(cur)
        if got is None:
            line = next(x for x in lines if x.startswith(cur + " "))
            options = re.search(r"\(options: ([^;)]+)", line)
            got = "No" if "(yes or no)" in line else options[1] if options else "told in 2019"
        got = got if isinstance(got, dict) else {"answers": {cur: got}}
        told = {**{k: v for a in answers.values() if isinstance(a, dict) for k, v in a.get("answers", {}).items()}, **{k: v for k, v in answers.items() if not isinstance(v, dict)}, **got.get("answers", {})}

        def holds(line):
            only = re.search(r"\(only if (\S+) is (.+?)\)", line)
            if not only:
                return True
            lead = line.split(" ")[0]
            value = told.get(f"{lead.split('.')[0]}.{only[1]}" if "." in lead else only[1], "No")
            return bool(set(value if isinstance(value, list) else [value]) & set(only[2].split(" or ")))

        after = msg.split(f"Opens only after your answer to {cur}:\n")[1].split("\n\n")[0].splitlines() if f"Opens only after your answer to {cur}:" in msg else []
        nxt = "?" if got.get("new") else next((x.split(" ")[0] for x in after + lines if x.split(" ")[0] not in got.get("answers", {}) and holds(x)), "END")
        if cur in left:
            left.remove(cur)
            nxt = "Q9"
        return json.dumps({"act": got.get("act", "answer"), **got, "next": nxt}) + f"\nAsking no{nxt} now, all right?"
    return brain


TOLD = {
    **WHO, "weight": "72 kg", "review_correct": "Yes", "declaration": "Yes", "Q2": DIABETES, "C1.management": ["Oral Tablets", "Insulin"], "C1.tablets": "Glycomet 500 mg twice a day",
    "Q16": "Yes", "Q16_details": "Glycomet 500 mg twice a day", "Q16_reason": "for diabetes",
}


def asked_in(fake):
    plain = {flow.MAIN_BY[i].get("question"): i for i in flow.MAIN_BY}
    out = []
    for words in fake.spoken:
        ids = re.findall(r"Asking no(\S+)", words) or [i for text, i in plain.items() if text and words.endswith(text)]
        out += ids[:1]
    return out


async def call_on_the_json_script(fake):
    fake.brain = reader(TOLD, wrong=["Q4"], silent=["Q5"])
    seen = await t.ring(fake, t.answer_all)
    end = seen[-1]; assert end["t"] == "ended", seen[-4:]
    r, s = end["report"], end["summary"]
    assert r["complete"] and r["applicant"]["weight"] == "72 kg" and not r["needs_review"], r["needs_review"]
    c, = r["conditions"]
    assert c["name"] == "diabetes" and [a["status"] for a in c["answers"]].count("done") == 9 and c["record"]["medicines"][0]["name"] == "Glycomet"
    want = ["full_name", "date_of_birth", "gender", "height", "weight", "Q1", "Q2"]
    want += [f"C1.{x}" for x in "type_and_diagnosed management tablets insulin low_sugar_episode sugar_readings hospitalized complications last_consultation".split()]
    want += [q for n in range(3, 22) if n != 18 for q in ([f"Q{n}"] + ["Q16_details", "Q16_reason"] * (n == 16))] + ["other_medicines", "pending_treatment", "other_information", "review_correct", "declaration"]
    short = lambda i: i.split("_")[0]  # noqa: E731 - an underscore is never read aloud, so the pretend model's words lose theirs
    assert [short(i) for i in asked_in(fake)] == [short(i) for i in ["consent"] + want], asked_in(fake)  # each once, in order: where the model went wrong, nobody heard it
    assert flow.MAIN_BY["Q5"]["question"] in fake.spoken and " ".join(fake.spoken).count("Asking noQ9") == 1  # the script's sentence, when the second request gave nothing
    assert fake.spoken[0].startswith("Hello! I am calling") and fake.spoken[-1] == flow.MAIN_BY["goodbye"]["say"] and not any("{" in x for x in fake.spoken)
    assert any("REVIEW." in m and "diabetes:" in m for m in fake.requests)
    assert s["api_calls"]["llm"] <= 3 * s["turns"] and s["cost_rupees"]["total"] > 0
    assert s["api_calls"]["llm_repeats"] <= 4, s["api_calls"]  # a model that reads "Opens only after your answer" names the right question, and is not asked twice
    script = (Path(end["folder"]) / "transcript.txt").read_text(encoding="utf-8").splitlines()
    assert script[2].endswith("Do you understand and agree to proceed with the examination?") and "] Applicant: my reply" in script[3] and script[-1].endswith(flow.MAIN_BY["goodbye"]["say"])


async def call_with_a_reply_nobody_can_make_out(fake):
    usual, tries = reader({**WHO, "review_correct": "Yes", "declaration": "Yes"}), []

    def brain(cur, said, msg):
        if cur == "height" and "Write only the words" not in msg:
            tries.append(msg)
            if len(tries) < 3:
                return '{"act":"unclear","next":"height"}\nSorry, I did not catch that. How tall are you?'
        if cur == "weight" and "Write only the words" not in msg:
            return '{"act":"unclear","next":"weight"}\nSorry, the line is bad. Your weight, please?'
        return usual(cur, said, msg)

    fake.brain = brain
    r = (await t.ring(fake, t.answer_all))[-1]["report"]
    assert sum("How tall are you" in x for x in fake.spoken) == 2 and r["applicant"]["height"] == "165 cm"  # asked again in the model's words, then answered
    assert sum("Your weight, please" in x for x in fake.spoken) == 2 and r["applicant"]["weight"] == ""  # three times in all, and the call goes on
    assert r["complete"] and any("weight" in x and "not answered" in x for x in r["needs_review"])


def saying(text):
    """A caller who says the same words to every question (the pretend model reads its answers from a list, not from them)."""
    async def talk(ws, seen):
        n = 1
        while not t.count(seen, "ended"):
            await t.until(lambda: t.count(seen, "status", status="listening") >= n or t.count(seen, "ended"))
            n += 1
            if not t.count(seen, "ended") and not ws.closed:
                await ws.send_json({"t": "typed", "text": text})
    return talk


async def call_with_a_medicine_on_no_list_and_a_wish_for_a_person(fake):
    usual = reader({**WHO, "Q16": "Yes", "Q16_details": "Zorvanex 10 mg daily", "Q16_reason": "for my blood pressure, I think"})

    def brain(cur, said, msg):
        if cur == "Q19" and "Write only the words" not in msg:
            return '{"act":"human","next":"Q19"}\nI understand. Shall I stop here, so that someone calls you back?'
        return usual(cur, said, msg)

    fake.brain = brain
    seen = await t.ring(fake, saying("Zorvanex, 10 mg"))  # a name is looked up only when they said it themselves
    r = seen[-1]["report"]
    (_, _), (sent, headers) = fake.gemini  # the first brought no answer: asked once more, and no third time. Nothing of the applicant is in it
    at = fake.spoken.index("Let me check this medicine.")
    assert "Asking noQ16 details" in fake.spoken[at - 1] and "Asking noQ16 reason" in fake.spoken[at + 1] and fake.spoken.count("Let me check this medicine.") == 1
    assert "zorvanex" in sent["input"][0]["text"] and "Asha" not in json.dumps(sent) and "1990" not in json.dumps(sent) and headers["x-goog-api-key"] == "gemini-test" and sent["store"] is False
    assert any('Medicine heard as "zorvanex": likely Zorvanex (telmisartan)' in x and "From Gemini" in x for x in r["needs_review"]), r["needs_review"]
    assert sum("Asking nomed 1" in x for x in fake.spoken) == 1 and any(x["id"] == "med_1" and x["answer"] == "No" for x in r["screening"])  # the illness it is for, asked about once
    assert fake.spoken[-1] == flow.STOP_WORDS and not r["complete"] and "asked to stop" in " ".join(r["needs_review"]) and seen[-1]["reason"].startswith("The applicant asked to stop")
    assert [x[:12] for x in fake.spoken[-3:]] == ["Asking noQ19", "Asking noclo", "Thank you fo"]  # Q19; the one question about stopping; a second wish ends the call
    ask, = [m for m in fake.requests if "stop the examination here" in m]
    assert "Ask exactly this now" not in ask  # that turn asks about stopping and nothing else


async def gemini(fake, request):
    fake.gemini.append((await request.json(), dict(request.headers)))
    if len(fake.gemini) == 1:
        return web.json_response({"error": {"code": "unavailable", "message": "busy"}}, status=503)
    answer = {"known": True, "name": "Zorvanex", "generic": "telmisartan", "uses": ["high blood pressure"], "conditions": ["hypertension"]}
    return web.json_response({"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": "```json\n" + json.dumps(answer) + "\n```"}]}]})


async def call_with_a_sound_that_holds_no_words(fake):
    fake.brain = reader({**WHO, "review_correct": "Yes", "declaration": "Yes"})

    async def talk(ws, seen):
        await t.until(lambda: t.count(seen, "status", status="listening") and fake.stt)
        fake.hold = True  # what she says next is still being played
        await t.hear(fake, "yes I agree")
        await t.until(lambda: t.count(seen, "audio_end", turn=2))
        await t.hear(fake, "some noise", partial=True)  # speech to text thinks somebody speaks
        await t.until(lambda: t.count(seen, "flush"))
        fake.hold = False
        await t.hear(fake, "")  # and then finds no words in it
        await t.until(lambda: t.count(seen, "audio_end", turn=2) == 2)
        await t.answer_all(ws, seen)
    seen = await t.ring(fake, talk)
    name = [x for x in fake.spoken if "full name" in x.lower() or "full_name" in x]
    assert len(name) == 2 and name[0] == name[1], fake.spoken[:4]  # said once more, word for word
    log = (Path(seen[-1]["folder"]) / "log.jsonl").read_text(encoding="utf-8")
    assert log.count('"event": "resumed"') == 1 and seen[-1]["report"]["complete"] and not seen[-1]["report"]["needs_review"], (log.count('"event": "resumed"'), seen[-1]["report"]["complete"], seen[-1]["report"]["needs_review"])


async def calls():
    os.environ["TELEMER_FLOW"], os.environ["TELEMER_RECORDER"] = "json", "on"
    flow_brain.checks.GEMINI_URL, server.gemini_key, flow_brain.checks.LOOKUP_SECS = f"http://127.0.0.1:{t.PAGE + 1}/gemini", lambda: "gemini-test", 6
    for test in (call_on_the_json_script, call_with_a_reply_nobody_can_make_out, call_with_a_medicine_on_no_list_and_a_wish_for_a_person, call_with_a_sound_that_holds_no_words):
        fake = t.Fake()
        fake.gemini = []
        a = web.Application()
        a.add_routes([web.post("/gemini", lambda r, fake=fake: gemini(fake, r))])
        a.add_routes([web.post("/v2/chat/completions", fake.llm), web.get("/text-to-speech/ws", fake.tts), web.get("/speech-to-text-realtime/ws", fake.hear)])
        runners = [web.AppRunner(a, shutdown_timeout=0.1), web.AppRunner(server.app(), shutdown_timeout=0.1)]
        for r, port in zip(runners, (t.PAGE + 1, t.PAGE)):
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
