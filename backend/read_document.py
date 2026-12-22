"""Makes script.txt, everything the agent asks and reads out, from the challenge document.

    .venv\\Scripts\\python backend/read_document.py "C:\\path\\HACKATHON CHALLENGE.docx"

A changed document needs only this run again. Nothing of it is typed into the code.
"""
import re
import sys
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
COMMON = {"disorders", "disorder", "history", "medical", "and", "of", "the", "abuse", "use"}
#: Not in the document's own lists, but asked for in its text (the section is named).
GENDER = "What is your gender?"  # 4A: name, date of birth and gender
MEDICINES = ("What is the name, dosage and frequency of each medicine?", "What condition is each medicine for?")  # 7 and 4F


def lines(path: str) -> list[tuple[str, str]]:
    """(kind, text): kind is "h" a heading, "*" a list line, "" plain."""
    out = []
    for p in ET.fromstring(zipfile.ZipFile(path).read("word/document.xml")).iter(W + "p"):
        text = " ".join("".join((t.text or "") if t.tag == W + "t" else " " for t in p.iter() if t.tag in (W + "t", W + "br", W + "tab")).split())
        style = p.find(f"{W}pPr/{W}pStyle")
        kind = "h" if style is not None and style.get(W + "val").startswith("Heading") else "*" if p.find(f"{W}pPr/{W}numPr") is not None else ""
        if text:
            out.append((kind, text))
    return out


def part(doc, start: str, end: str):
    i = next(n for n, (k, t) in enumerate(doc) if k == "h" and start in t)
    return doc[i + 1: next((n for n, (k, t) in enumerate(doc) if n > i and k == "h" and end in t), len(doc))]


def words(title: str) -> set[str]:
    return {w.rstrip("s") for w in re.findall(r"[a-z]+", title.lower())} - {w.rstrip("s") for w in COMMON}


def only_if(line: str) -> bool:
    """"If yes: ...", "Surgical: ...", "For liver disease: ..." apply only after the right answer."""
    return bool(re.match(r"If |For (?!previous)[^?]*[:,]|[A-Z][^?:.]{1,60}: ", line)) and not re.match(r"(?:What|Which|When|How|Was|Were|Are|Is|Do|Did|Have|Has)\b", line)


def said(block) -> str:
    return " ".join(t for k, t in block if k != "h" and not re.match(r"Agent:$|Expected response", t))


def build(path: str) -> str:
    doc, out = lines(path), ["# Made by read_document.py from the challenge document. '== id' a question or a text to read out;",
                             "# '-- name @ ids' a condition and the questions it belongs to; '> ' a line asked only when it applies.", ""]
    out.append("== A2 " + said(part(doc, "A1. Introduction", "A3. Applicant")))
    details = [t for k, t in part(doc, "A3. Applicant", "SECTION B") if k == "*"]
    for iid, word in (("A3", "name"), ("A4", "birth"), ("A5", ""), ("A6", "height"), ("A7", "weight")):
        text = next(t for t in details if word in t) if word else GENDER
        # "What is your current weight? (Kilograms.)" as it is said aloud.
        out.append(f"== {iid} " + re.sub(r"\? \((.*?)\.?\)$", lambda m: f", in {m[1].lower()}?", text))

    titles, q = {}, None
    for k, t in part(doc, "SECTION B", "6. Condition"):
        m = re.match(r"Q(\d+)\. (.*)", t)
        if k == "h":
            title = t
        elif m:
            q = f"Q{m[1]}"
            titles[q] = title
            out.append(f"== {q} " + ("{female} " if "female" in title.lower() else "") + m[2].rstrip(":"))
            fresh = True
            if "taking any medicines" in t:
                out += [f"> {x}" for x in MEDICINES]
        elif k == "*":
            t = t.rstrip(".")
            t = t[0].lower() + t[1:] if t[1:2].islower() and not re.match(r"Hepatitis|Tuberc|Leprosy", t) else t
            start = ": " if out[-1].endswith("following") or out[-1].endswith("infections") else " "
            out[-1] += (start if fresh else ", or " if t.endswith("?") else ", ") + t
            fresh = False
        elif q and re.match(r"If YES, ask the applicant to ", t):
            out.append("> Please " + t.split("applicant to ", 1)[1])
        elif q and "?" in t:
            out.append(t.split("?")[0] + "?")

    group: set[str] = set()
    for k, t in part(doc, "6. Condition", "7. Additional"):
        c = re.match(r"C\d+\. (.*)", t)
        if k == "h" and c:
            group = {n for n, title in titles.items() if words(title.split(" ", 1)[1].split("(")[0]) & words(c[1])}
            if "Universal" in t:
                out += ["", "-- UNIVERSAL @"]
        elif k == "h":
            out += ["", f"-- {t} @ " + " ".join(sorted(group, key=lambda x: int(x[1:])))]
        elif k == "*":
            out.append(("> " if only_if(t) else "") + t)

    more = [t for k, t in part(doc, "7. Additional", "8. Examination") if k == "*"]
    out += ["", f"== M1 {more[0]}", f"> {more[1]}"] + [f"== M{n} {t}" for n, t in enumerate(more[2:], 2)]
    review = part(doc, "A. Information Review", "B. Final")
    agent = [t.removeprefix("Agent:").strip() for k, t in review if not k and not re.match(r"Agent:$|Expected|If NO|The agent should", t)]
    out.append(f"== R1 REVIEW: say \"{' '.join(agent[:-1])}\" Then summarise what is on the form: {' '.join(t for k, t in review if k == '*')} Then ask: {agent[-1]}")
    out.append("== D1 " + said(part(doc, "B. Final Declaration", "C. Closing")))
    out.append("== END " + said(part(doc, "C. Closing", "9. Expected")))
    out.append("# Not in the document: read out when they do not agree, or want to stop.")
    out.append("== STOP Thank you for your time. We will stop the examination here, and someone from our team will contact you. Have a good day.")
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    text = build(sys.argv[1])
    Path(__file__).with_name("script.txt").write_text(text, encoding="utf-8", newline="\n")
    print(f"script.txt written: {len(re.findall('^== Q', text, re.M))} questions, {len(re.findall('^-- ', text, re.M)) - 1} conditions and the universal one.")
