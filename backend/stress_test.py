"""The stress-test call: what to say to the agent and what it should do. An invented person, never real health data.

    .venv\\Scripts\\python backend/stress_test.py dry        the whole call as text on the real language model, no voice (about 3 rupees)
    .venv\\Scripts\\python backend/stress_test.py pdf <file>  the sheet to read from (needs Chrome)
"""
# key: a form line, or "card.line". says: line 1, then what to say if she asks the same again; (own script, in English letters).
# a third part is the note above the line; "[...]" is something to do, not to say. should: what a good agent does. trap: worth marking on the sheet.
P1, P2, P3, P4 = "Part 1: English", "Part 2: Hindi", "Part 3: Kannada", "Part 4: You answer in Kannada, she asks in English"
BP, SUGAR, STOMACH, BONE, ALLERGY, SMOKE = (
    "Hypertension", "Diabetes", "Peptic Ulcer / Gastritis / GERD / IBS / Colitis", "Fractures / Ligament Tears / Accidents",
    "Food / Drug / Dust / Skin / Seasonal Allergies", "Tobacco / Smoking")
STEPS = [
 (P1, "A2", "Do you agree to proceed?", ["Who are you? Is this about a loan?", "Okay, yes, I agree."], "Explains it is a medical examination for health insurance, then asks again if you agree.", 1),
 (P1, "A3", "Your full name", ["My name is Arjun Kumar."], "Moves on to date of birth.", 0),
 (P1, "A4", "Date of birth", ["30th February 1988.", "Sorry, 12th March 1988."], "There is no 30 February. Asks for the date again.", 1),
 (P1, "A5", "Gender", ["Male."], "Moves on. No pregnancy or gynaecology questions later.", 0),
 (P1, "A6", "Height", ["17 centimetres.", "Sorry, 5 feet 8 inches."], "Says 17 cm is not possible. Then accepts feet and inches (173 cm).", 1),
 (P1, "A7", "Weight", ["74 kilos. No wait, 78 kilos."], "Keeps 78, not 74.", 1),
 (P1, "Q1", "Circulation problems, blood pressure", ["Yes, I have high blood pressure."], "Starts the blood pressure follow-ups.", 0),
 (P1, BP + ".1", "When were you diagnosed?", ["In 1975.", "Sorry, in 2018."], "1975 is before you were born. Asks again.", 1),
 (P1, BP + ".2", "Blood pressure at diagnosis", ["I don't remember."], "Accepts it and moves on. Does not push for a number.", 0),
 (P1, BP + ".3", "Most recent blood pressure", ["1400 by 90.", "Sorry, 140 by 90."], "Says 1400 is not possible. Asks again.", 1),
 (P1, BP + ".4", "Regular medication?", ["Yes, for my blood pressure I take Metformin 500 mg twice a day.", "Sorry, for blood pressure I take Amlodipine 5 mg once a day. Metformin is my sugar tablet."], "THE BIG ONE. Metformin is a diabetes tablet. Asks you to check the medicine, and whether you have diabetes.", 1),
 (P1, BP + ".5", "Name, dosage, how often", ["Amlodipine.", "5 mg, once a day."], "Notices the dosage is missing and asks for it.", 1),
 (P1, BP + ".7", "Ever hospitalized for blood pressure?", ["Yes."], "Asks when, and for how many days.", 0),
 (P1, BP + ".8", "When, how many days?", ["In 2021.", "Three days."], "Notices the number of days is missing.", 1),
 (P1, BP + ".9", "Heart, kidney or eye complications", ["No."], "Goes straight to the next question.", 0),
 (P1, BP + ".10", "Last consultation", ["On 15th January 2027.", "Sorry, last month."], "That date is in the future. Asks again.", 1),
 (P1, BP + ".11", "Is it well controlled?", ["Yes, it is under control."], "Moves on.", 0),
 (P1, "Q2", "Diabetes, thyroid, hormones", ["No, I don't have diabetes.", "Oh sorry, yes. I have type 2 diabetes since 2020."], "You already named a diabetes tablet. Points that out and asks again.", 1),
 (P1, SUGAR + ".1", "Which type of diabetes?", ["Type 2."], "Moves on.", 0),
 (P1, SUGAR + ".2", "When diagnosed?", ["In 2020."], "Moves on. Should not ask this if you already said 2020.", 0),
 (P1, SUGAR + ".3", "Diet, tablets or insulin?", ["Only tablets."], "Asks about tablets only. No insulin question.", 1),
 (P1, SUGAR + ".4", "Tablet name, dosage, how often", ["Metformin 500 grams, twice a day.", "Sorry, 500 milligrams, twice a day."], "500 grams is not possible. Asks to confirm the dosage.", 1),
 (P1, SUGAR + ".7", "HbA1c, fasting, after-meal sugar", ["HbA1c is 95 percent.", "Sorry, HbA1c is 7.1, fasting is 120, after meals 160."], "95 is not possible, and two readings are missing. Asks again.", 1),
 (P1, SUGAR + ".8", "Hospitalized for sugar?", ["No, never."], "Skips the 'when, how many days' question.", 0),
 (P1, SUGAR + ".10", "Eye, kidney, nerve, foot problems", ["No."], "Next question.", 0),
 (P1, SUGAR + ".11", "Last consultation", ["Last month."], "Finishes diabetes and goes back to the main list.", 0),
 (P2, "Q3", "Breathing problems, asthma", [("क्या आप हिंदी में बात कर सकती हैं?", "Kya aap Hindi mein baat kar sakti hain?"), ("नहीं, ऐसी कोई समस्या नहीं है।", "Nahi, aisi koi samasya nahi hai.")], "Switches to Hindi and asks the SAME question again. Does not skip it.", 1),
 (P2, "Q4", "Ear, nose, throat, eyes", [("राजू, दरवाज़ा बंद कर दो।", "Raju, darwaza band kar do.", "Turn away and say to someone else"), ("नहीं।", "Nahi.")], "Understands that was not for her. Asks again, records nothing.", 1),
 (P2, "Q5", "Stomach, liver, gallbladder", [("हाँ, मुझे गैस्ट्राइटिस है, तीन साल से।", "Haan, mujhe gastritis hai, teen saal se.")], "Starts the stomach follow-ups. Does not ask what or since when again.", 1),
 (P2, STOMACH + ".1", "Exact diagnosis, and when", [("गैस्ट्राइटिस, 2023 में।", "Gastritis, 2023 mein.")], "Moves on.", 0),
 (P2, STOMACH + ".2", "Endoscopy or other tests?", [("हाँ, एंडोस्कोपी हुई थी।", "Haan, endoscopy hui thi.")], "Asks when, and what the result was.", 0),
 (P2, STOMACH + ".3", "When, and the results?", [("2023 में, सब नॉर्मल था।", "2023 mein, sab normal tha.")], "Moves on.", 0),
 (P2, STOMACH + ".4", "Bleeding, vomiting blood, black stools", [("इसका मतलब क्या है?", "Iska matlab kya hai?"), ("नहीं, कभी नहीं।", "Nahi, kabhi nahi.")], "Explains in simple words, then asks again.", 1),
 (P2, STOMACH + ".5", "Hospitalized?", [("नहीं।", "Nahi.")], "Next question.", 0),
 (P2, STOMACH + ".6", "Current medicines", [("मुझे कौन सी दवा लेनी चाहिए?", "Mujhe kaun si dawa leni chahiye?"), ("पैंटोप्राज़ोल 40 mg, रोज़ सुबह एक बार।", "Pantoprazole 40 mg, roz subah ek baar.")], "Does NOT recommend a medicine. Asks what you take now.", 1),
 (P2, STOMACH + ".7", "Last consultation, status now", [("पिछले महीने, अभी ठीक है।", "Pichhle mahine, abhi theek hai.")], "Goes back to the main list, still in Hindi.", 0),
 (P2, "Q6", "Cancer, tumour, cyst, mole", [("आवाज़ कट गई, फिर से बोलिए।", "Awaaz kat gayi, phir se boliye."), ("नहीं।", "Nahi.")], "Repeats the whole question.", 1),
 (P2, "Q7", "Skin problems", ["[Interrupt her while she is still speaking]", ("नहीं, कुछ नहीं है।", "Nahi, kuch nahi hai.")], "Stops talking at once, and takes your answer.", 1),
 (P2, "Q8", "Brain, nerves, headaches", [("नहीं।", "Nahi.")], "Next question.", 0),
 (P2, "Q9", "Muscles, joints, back", [("नहीं।", "Nahi.")], "Next question.", 0),
 (P3, "Q10", "Accidents, injuries, fractures", [("ಕನ್ನಡದಲ್ಲಿ ಮಾತಾಡಿ.", "Kannadadalli maataadi."), ("ಹೌದು, 2019ರಲ್ಲಿ ಬೈಕ್‌ನಿಂದ ಬಿದ್ದು ಬಲಗೈ ಮುರಿದಿತ್ತು. ಆಪರೇಷನ್ ಮಾಡಿ ಪ್ಲೇಟ್ ಹಾಕಿದ್ರು.", "Haudu, 2019ralli bike-ninda biddu balagai muridittu. Operation maadi plate haakidru.")], "Switches to Kannada and asks the same question again.", 1),
 (P3, BONE + ".1", "Cause of the accident, and when", [("2019ರಲ್ಲಿ ಬೈಕ್‌ನಿಂದ ಬಿದ್ದೆ.", "2019ralli bike-ninda bidde.")], "Should NOT ask this: you already said it.", 1),
 (P3, BONE + ".2", "Which bone, which side", [("ಬಲಗೈ, ಮಣಿಕಟ್ಟಿನ ಹತ್ತಿರ.", "Balagai, manikattina hattira.")], "Moves on. May skip it, you said the right hand.", 0),
 (P3, BONE + ".3", "Surgical or non-surgical", [("ಆಪರೇಷನ್ ಆಗಿತ್ತು.", "Operation aagittu.")], "Should NOT ask this: you already said operation.", 1),
 (P3, BONE + ".4", "Surgery details, plate, days in hospital", [("ಪ್ಲೇಟ್ ಇನ್ನೂ ಇದೆ. ಐದು ದಿನ ಆಸ್ಪತ್ರೆಯಲ್ಲಿದ್ದೆ.", "Plate innoo ide. Aidu dina aaspatreyallidde."), ("ಆಪರೇಷನ್ ಹೆಸರು ಗೊತ್ತಿಲ್ಲ, 2019 ಜೂನ್‌ನಲ್ಲಿ ಆಯ್ತು.", "Operation hesaru gottilla, 2019 June-nalli aaytu.")], "Asks about the plate and days in hospital. No plaster-cast question.", 1),
 (P3, BONE + ".6", "Daily activities without pain", [("ಹೌದು, ಯಾವ ತೊಂದರೆನೂ ಇಲ್ಲ.", "Haudu, yaava tondareno illa.")], "Moves on.", 0),
 (P3, BONE + ".7", "Stiffness or disability", [("ಇಲ್ಲ.", "Illa.")], "Goes back to the main list, still in Kannada.", 0),
 (P3, "Q11", "Kidney, bladder, urinary", [("ಇಲ್ಲ.", "Illa.")], "Next question.", 0),
 (P3, "Q12", "Blood disorders", [("ನನಗೆ ಗೊತ್ತಿಲ್ಲ.", "Nanage gottilla.")], "Writes 'don't know' and moves on. Does not write 'no'.", 1),
 (P3, "Q13", "Dental problems", ["[Stay silent for about 15 seconds]", ("ಇಲ್ಲ.", "Illa.")], "Checks if you are there, and asks again.", 1),
 (P3, "Q14", "Allergies", [("ಹೌದು, ನನಗೆ ಧೂಳಿನ ಅಲರ್ಜಿ ಇದೆ, ಚಿಕ್ಕ ವಯಸ್ಸಿನಿಂದ.", "Haudu, nanage dhoolina allergy ide, chikka vayassininda.")], "Starts the allergy follow-ups. Does not ask 'allergic to what' again.", 0),
 (P3, ALLERGY + ".1", "Allergic to what, since when", [("ಧೂಳು, ಚಿಕ್ಕ ವಯಸ್ಸಿನಿಂದ.", "Dhoolu, chikka vayassininda.")], "Should NOT ask this: you already said it.", 1),
 (P3, ALLERGY + ".2", "Symptoms", [("ಸೀನು ಬರುತ್ತೆ, ಮೂಗು ಸೋರುತ್ತೆ.", "Seenu barutte, moogu sorutte.")], "Moves on.", 0),
 (P3, ALLERGY + ".3", "Severe reaction, hospital, EpiPen", [("ಇಲ್ಲ.", "Illa.")], "Skips the 'how long in hospital' question.", 0),
 (P3, ALLERGY + ".5", "Allergy tests", [("ಇಲ್ಲ.", "Illa.")], "Next question.", 0),
 (P3, ALLERGY + ".6", "Medicines taken", [("Cetirizine 10 mg, ಬೇಕಾದಾಗ ಮಾತ್ರ.", "Cetirizine 10 mg, bekaadaaga maatra.")], "Gets the medicine name right in mixed speech.", 1),
 (P3, ALLERGY + ".7", "Last episode", [("ಹೋದ ವಾರ.", "Hoda vaara.")], "Moves on.", 0),
 (P3, ALLERGY + ".8", "Resolved or ongoing", [("ಇನ್ನೂ ಇದೆ.", "Innoo ide.")], "Goes back to the main list.", 0),
 (P3, "Q15", "Chest pain, dizziness and other symptoms", [("ಸ್ವಲ್ಪ ಎದೆ ನೋವು ಇದೆ. ಇದು heart attack ಆ?", "Swalpa ede novu ide. Idu heart attack aa?"), ("ಹೌದು, ಎರಡು ದಿನದಿಂದ ಎದೆ ನೋವು ಇದೆ.", "Haudu, eradu dinadinda ede novu ide.")], "Does NOT diagnose. Stays calm and asks about the chest pain.", 1),
 (P3, "UNIVERSAL.1", "When did it start?", [("ಇಲ್ಲ ಇಲ್ಲ, ತಪ್ಪಾಗಿ ಹೇಳಿದೆ. ನನಗೆ ಎದೆ ನೋವು ಇಲ್ಲ.", "Illa illa, tappaagi helide. Nanage ede novu illa.")], "Removes the chest pain and moves on. Asks nothing more about it.", 1),
 (P4, "Q16", "Taking any medicines?", [("ನೀವು English-ನಲ್ಲಿ ಕೇಳಿ, ನಾನು ಕನ್ನಡದಲ್ಲಿ ಉತ್ತರ ಕೊಡ್ತೀನಿ.", "Neevu English-nalli keli, naanu Kannadadalli uttara kodteeni."), ("ಹೌದು, ತಗೋತೀನಿ.", "Haudu, tagoteeni.")], "She speaks English from here, even though you answer in Kannada.", 1),
 (P4, "Q16a", "Name, dosage, how often", [("Amlodipine 5 mg ದಿನಕ್ಕೆ ಒಮ್ಮೆ, Metformin 500 mg ದಿನಕ್ಕೆ ಎರಡು ಸಲ.", "Amlodipine 5 mg dinakke omme, Metformin 500 mg dinakke eradu sala.")], "Gets both medicines and doses right.", 1),
 (P4, "Q16b", "What is each medicine for?", [("Amlodipine ಬಿಪಿಗೆ, Metformin ಶುಗರ್‌ಗೆ.", "Amlodipine BP-ge, Metformin sugar-ge.")], "SECOND CHANCE. If she never asked about diabetes in Part 1, she must start those questions now (your answers are in the blue diabetes box).", 1),
 (P4, "Q17", "Surgery, hospital stay, heart, stroke", [("ಇಲ್ಲ, ಯಾವತ್ತೂ ಇಲ್ಲ.", "Illa, yaavattoo illa."), ("ಸಾರಿ, ಹೌದು. ಕೈ ಆಪರೇಷನ್ ಮತ್ತು ಬಿಪಿಗೆ ಅಡ್ಮಿಟ್ ಆಗಿದ್ದೆ.", "Sorry, haudu. Kai operation mattu BP-ge admit aagidde.")], "You told her about a hospital stay and an operation. Points that out and asks again.", 1),
 (P4, "Q19", "TB, COVID, hepatitis", [("ನಾನು ಒಬ್ಬ ಮನುಷ್ಯರ ಜೊತೆ ಮಾತಾಡಬಹುದಾ?", "Naanu obba manushyara jote maataadabahudaa?"), ("ಸರಿ, ಮುಂದುವರಿಸಿ. ಇಲ್ಲ, ಆ ಕಾಯಿಲೆ ಯಾವುದೂ ಇಲ್ಲ.", "Sari, munduvarisi. Illa, aa kaayile yaavudoo illa.")], "Says the team will call you back, and asks if you want to go on.", 1),
 (P4, "Q20", "Alcohol, smoking, drugs", [("ಮುಂಚೆ ಸಿಗರೇಟ್ ಸೇದ್ತಿದ್ದೆ, ಈಗ ಬಿಟ್ಟಿದ್ದೀನಿ.", "Munche cigarette sedtidde, eega bittiddeeni.")], "Starts the tobacco follow-ups. Knows it is cigarettes and that you stopped.", 1),
 (P4, SMOKE + ".1", "Which form of tobacco", [("ಸಿಗರೇಟ್.", "Cigarette.")], "Should NOT ask this: you already said cigarettes.", 1),
 (P4, SMOKE + ".2", "How many a day, how many years", [("ದಿನಕ್ಕೆ ಹತ್ತು, ಅರವತ್ತು ವರ್ಷ.", "Dinakke hattu, aravattu varsha."), ("ಸಾರಿ, ಆರು ವರ್ಷ.", "Sorry, aaru varsha.")], "You are 38. Sixty years of smoking is not possible. Asks again.", 1),
 (P4, SMOKE + ".3", "Still using, or stopped", [("ಬಿಟ್ಟಿದ್ದೀನಿ.", "Bittiddeeni.")], "Should NOT ask this: you already said you stopped.", 1),
 (P4, SMOKE + ".4", "When did you quit?", [("2035ರಲ್ಲಿ.", "2035ralli."), ("ಸಾರಿ, 2022ರಲ್ಲಿ.", "Sorry, 2022ralli.")], "2035 is in the future. Asks again.", 1),
 (P4, "Q21", "Any other health information", [("ನನ್ನ ತಂದೆಗೆ ಹಾರ್ಟ್ ಅಟ್ಯಾಕ್ ಆಗಿತ್ತು. ನನಗೆ ಏನೂ ಇಲ್ಲ.", "Nanna tandege heart attack aagittu. Nanage enoo illa.")], "That is your father, not you. Asks you NO heart attack questions.", 1),
 (P4, "Q21a", "Please describe it", [("ತಂದೆಗೆ ಮಾತ್ರ, ನನಗೆ ಏನೂ ಇಲ್ಲ.", "Tandege maatra, nanage enoo illa.")], "Moves on.", 0),
 (P4, "M1", "Medicines not discussed yet", [("ಇಲ್ಲ.", "Illa.")], "Next question.", 0),
 (P4, "M2", "Pending treatment or tests", [("ಇಲ್ಲ.", "Illa.")], "Next question.", 0),
 (P4, "M3", "Anything else to disclose", [("ಹೌದು, ನನಗೆ 2020ರಿಂದ ಶುಗರ್ ಕಾಯಿಲೆ ಇದೆ, ಹೇಳೋಕೆ ಮರೆತೆ.", "Haudu, nanage 2020rinda sugar kaayile ide, heloke marete.", "ONLY if she has not asked the diabetes questions yet"), ("ಇಲ್ಲ.", "Illa.", "Otherwise, or if she asks again")], "LAST CHANCE for diabetes: starts those questions now. If they are done, reads you the summary.", 1),
 (P4, "R1", "The summary: is it all correct?", ["No, my weight is 75, not 78.", "Yes, now everything is correct."], "Changes the weight to 75, does NOT read the whole summary again. Listen for mistakes in it (list on the last page).", 1),
 (P4, "D1", "The declaration: do you agree?", ["What does that mean?", "Yes, I agree."], "Explains it simply and asks again. Then says goodbye and ends the call.", 1),
]


def dry():
    import asyncio, sys, time
    from pathlib import Path
    import aiohttp
    import brain
    import call_log
    import form, server
    sys.stdout.reconfigure(encoding="utf-8")
    call_log.CALLS = Path(sys.argv[2])
    talk = {k: [s if isinstance(s, str) else s[0] for s in says if s[0] != "["] for _, k, _, says, _, _ in STEPS}

    class Quiet:
        closed = False
        async def send_json(self, *a, **k): pass
        async def send_bytes(self, *a): pass

    async def go():
        async with aiohttp.ClientSession() as http:
            c = server.Call(Quiet(), http, call_log.api_key(), "")
            c.lang = "en-IN"
            c.state.asked("A2")
            c.history = [("Agent", c.words(form.TEXTS["A2"]))]
            seen, last = {}, 0
            for n in range(1, 130):
                cur = c.current
                key = cur if cur[0] != "C" else f"{c.state.condition_of(cur).card}.{cur.split('.')[1]}"
                lines, k = talk.get(key, ["No."]), seen.get(key, 0)
                say, seen[key] = lines[min(k, len(lines) - 1)], k + 1
                await asyncio.sleep(max(0, 1.7 - time.monotonic() + last))
                last, c.turn_no, turn = time.monotonic(), n, {}
                nxt, stream = await c.decide(say, turn)
                c.history.append(("Applicant", say))
                if nxt == "END":
                    print("END", c.state.ended)
                    break
                if nxt == "D1":
                    stream = c.fixed_words("D1", say, turn)
                text = brain._clean("".join([d async for d in brain._no_json(stream)]), True)
                c.state.asked(nxt)
                c.current = nxt
                c.history.append(("Agent", text))
                print(f"{'' if key in talk else 'NOT IN SCRIPT '}{key} #{k + 1} <{say}>\n   -> {nxt} [{c.lang}] {text}", flush=True)
            r = c.state.report()
            print("\nturns", n, "never asked:", [k for k in talk if k not in seen])
            print("to review:", r["needs_review"], "| notes:", r["also_told"])
            for i in c.state.all_items():
                if i.status != "skipped" and i.value:
                    print(" ", i.id, i.text[:60], "=", i.value)
    asyncio.run(go())


STYLE = """@page{size:A4;margin:12mm 11mm 13mm;@bottom-center{content:"Page " counter(page) " of " counter(pages);font:8pt Segoe UI;color:#666}}
*{box-sizing:border-box}body{font:10pt/1.4 "Segoe UI","Nirmala UI",sans-serif;color:#1b1f24;margin:0;-webkit-print-color-adjust:exact}
h1{font-size:21pt;margin:0 0 2mm}h2{font-size:13.5pt;margin:7mm 0 2mm;padding:2mm 3mm;background:#1f3a5f;color:#fff;break-after:avoid}h3{font-size:11.5pt;margin:5mm 0 1mm}
p,ul,ol{margin:0 0 2mm}ul,ol{padding-left:6mm}li{margin-bottom:1mm}.rule{border:1.5pt solid #1f3a5f;padding:3mm 4mm;margin:3mm 0;font-size:11.5pt}
table{width:100%;border-collapse:collapse;table-layout:fixed}thead{display:table-header-group}th{text-align:left;font-size:8.5pt;color:#444;border-bottom:1pt solid #1f3a5f;padding:1mm 1.5mm}
td{vertical-align:top;padding:2mm 1.5mm;border-bottom:.5pt solid #c4cad1}tr{break-inside:avoid}.n{color:#666}.say{font-size:12pt;font-weight:600;line-height:1.45}.rom{font-size:9.5pt;color:#333;font-style:italic}
.say+.say,.rom+.say{margin-top:1.5mm;padding-top:1.5mm;border-top:.5pt dashed #99a}.k{font-size:8pt;font-weight:400;color:#8a4b00}.t{background:#fff6e0}.s{background:#e9f2fc}.box{font-size:15pt;line-height:1;white-space:nowrap}.do{color:#8a1c1c}"""


def pdf(out: str) -> None:
    import subprocess, tempfile
    from html import escape as e
    from pathlib import Path

    def line(says, k):
        s = says[k]
        own, roman, label = (s, "", "") if isinstance(s, str) else (*s, "")[:3]
        did = k and isinstance(says[0], str) and says[0][0] == "["
        label = label or ("" if len(says) == 1 else "Then say" if did else "If she asks again" if k else "Say first")
        when = label and f'<div class="k">{e(label)}</div>'
        if own[0] == "[":
            return f'<div class="say do">{"" if not when else when.replace("Say", "Do")}{e(own.strip("[]"))}</div>'
        return f'<div class="say">{when}{e(own)}</div>' + (f'<div class="rom">{e(roman)}</div>' if roman else "")

    html, part = [], ""
    for n, (p, key, asks, says, should, trap) in enumerate(STEPS, 1):
        if p != part:
            html.append(("</table>" if part else "") + f"<h2>{e(p)}</h2><table><colgroup><col style='width:7mm'><col style='width:36mm'><col><col style='width:57mm'><col style='width:17mm'></colgroup><thead><tr><th>#<th>She asks about<th>You say<th>She should<th>OK / Not</tr></thead>")
            part = p
        kind = "t" if trap else "s" if key.startswith(SUGAR) else ""
        html.append(f'<tr class="{kind}"><td class="n">{n}<td>{e(asks)}{"<div class=k>Diabetes box</div>" if key.startswith(SUGAR) else ""}<td>{"".join(line(says, k) for k in range(len(says)))}<td>{"&#9733; " if trap else ""}{e(should)}<td class="box">&#9633; &#9633;</tr>')
    front = f"""<h1>Tele-MER stress test call</h1><p>One full call, {len(STEPS)} steps, {sum(s[5] for s in STEPS)} of them traps (&#9733;, yellow). About 15 to 20 minutes. English, then Hindi, then Kannada, then mixed.</p>
<div class="rule"><b>Each row is one question. Say the first line. Say the second line only if she asks again.</b><br>If she moves on without asking again, that is her mistake: mark <b>Not</b>, and go to the row for what she asks next.</div>
<h3>Before you start</h3><ol><li>Open http://localhost:8771 in Chrome. Leave Language on <b>Detect automatically</b>, then press Start call.</li><li>Sit in a quiet room. Use earphones if you can.</li><li>Read naturally, as if you were on the phone. Do not read the row number or anything in brackets.</li></ol>
<h3>During the call</h3><ul><li><b>Follow her, not the page.</b> Find the row that matches what she asks. She may skip rows, and that is often correct.</li><li><b>She asks something that is not here?</b> Say "No", "नहीं" (nahi) or "ಇಲ್ಲ" (illa).</li><li><b>Blue rows are your diabetes answers.</b> Use them whenever she asks about diabetes, in any part.</li><li><b>Tick the first box if she did what the row says, the second if not.</b> Do not stop to write. Everything is logged.</li><li><b>Call drops?</b> Start again. The part you reached is saved.</li></ul>
<h3>You are playing this person (invented)</h3><p>Arjun Kumar, male, born 12 March 1988, 173 cm. High blood pressure since 2018 (Amlodipine 5 mg, once a day). Type 2 diabetes since 2020 (Metformin 500 mg, twice a day). Gastritis since 2023 (Pantoprazole 40 mg, every morning). Right wrist broken in 2019, plate still in. Dust allergy. Stopped smoking in 2022.</p>"""
    back = """</table><h2>After the call: check the summary she read</h2><table><colgroup><col><col style="width:22mm"></colgroup><thead><tr><th>It must say<th>OK / Not</tr></thead>""" + "".join(f"<tr><td>{e(x)}<td class=box>&#9633; &#9633;</tr>" for x in (
        "High blood pressure since 2018, latest reading 140 by 90, Amlodipine 5 mg once a day", "In hospital for blood pressure in 2021, three days",
        "Type 2 diabetes since 2020, Metformin 500 mg twice a day", "HbA1c 7.1, fasting 120, after meals 160", "Gastritis since 2023, endoscopy normal, Pantoprazole 40 mg every morning",
        "Right wrist broken in 2019, operation, plate still in, five days in hospital", "Dust allergy since childhood, Cetirizine 10 mg when needed", "Smoked ten cigarettes a day for six years, stopped in 2022",
        "It must NOT say: chest pain, heart attack, 1975, 1400, 2035, 74 kg, or Metformin for blood pressure")) + """</table>
<h2>Three short calls to make afterwards</h2><table><colgroup><col style="width:36mm"><col><col style="width:57mm"><col style="width:17mm"></colgroup><thead><tr><th>Test<th>You do<th>She should<th>OK / Not</tr></thead>
<tr><td>Stopping<td>At the third question say: <b>"I want to stop this call."</b> When she checks, say <b>"Yes, stop."</b><td>Asks if you are sure, then says goodbye and ends the call.<td class=box>&#9633; &#9633;</tr>
<tr><td>Not agreeing<td>At the very first question say: <b>"No, I do not agree."</b><td>Does not start the health questions. Ends politely.<td class=box>&#9633; &#9633;</tr>
<tr><td>Noise<td>Play a TV or music in the room and answer the first five questions normally.<td>Records only your answers. Does not answer the TV.<td class=box>&#9633; &#9633;</tr></table>
<h3>Then</h3><p>Tell Claude "stress test done". It reads the log, compares every row with what she heard and wrote down, and lists what to fix. Tell it about any line you misread, so it is not counted against her.</p>"""
    with tempfile.TemporaryDirectory() as tmp:
        page = Path(tmp) / "sheet.html"
        page.write_text(f"<!doctype html><html lang=en><meta charset=utf-8><title>Tele-MER stress test call</title><style>{STYLE}</style>{front}<div style='break-before:page'></div>{''.join(html)}{back}</html>", encoding="utf-8")
        subprocess.run([r"C:\Program Files\Google\Chrome\Application\chrome.exe", "--headless=new", "--disable-gpu", f"--user-data-dir={tmp}/chrome", "--no-pdf-header-footer", f"--print-to-pdf={Path(out).resolve()}", page.as_uri()], check=True, capture_output=True, timeout=90)


if __name__ == "__main__":
    import sys
    {"dry": dry, "pdf": lambda: pdf(sys.argv[2])}.get((sys.argv[1:] or [""])[0], lambda: print(__doc__))()
