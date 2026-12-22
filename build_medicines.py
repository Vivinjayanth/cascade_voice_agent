"""Makes medicines.json, once, from official lists: which medicines there are in India, and what each is used for.

    python build_medicines.py <folder with ja.txt and nlem.txt>

ja.txt    pdftotext -layout of the Jan Aushadhi list, 2,110 medicines (Press Information Bureau, Government of India):
          https://static.pib.gov.in/WriteReadData/specificdocs/documents/2026/feb/doc202626781701.pdf
nlem.txt  the same of the National List of Essential Medicines 2022 (Ministry of Health and Family Welfare):
          https://qps.nhsrcindia.org/sites/default/files/2022-09/nlem2022.pdf
Uses      RxClass, U.S. National Library of Medicine: "may treat" (MED-RT), and the WHO's drug classes (ATC).

Only names of medicines are sent, never anything about a caller. The app itself never goes online for a medicine.
"""
import json
import re
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

API = "https://rxnav.nlm.nih.gov/REST/rxclass/class/byDrugName.json?"
#: Where the name of the medicine ends: "Metformin | Hydrochloride Tablets IP 500 mg".
END = re.compile(
    r"\s*(?:\d|\(|%|\b(?:tablets?|capsules?|injections?|syrup|gel|cream|ointment|drops?|oral|suspension|solution|powder|lotion|inhal\w*|spray|eye|ear|nasal|respirator|"
    r"sachets?|soap|shampoo|for|with|in|i\.?p|b\.?p|usp|gastro\w*|prolonged|sustained|extended|modified|delayed|enteric|dispersible|film|soft|hard|chewable|mouth\w*|"
    r"hydrochloride|hcl|sodium|potassium|maleate|besylate|besilate|sulphate|sulfate|tartrate|succinate|fumarate|phosphate|acetate|citrate|calcium|magnesium|mesylate|"
    r"hydrobromide|nitrate|dihydrate|trihydrate|medoxomil|diethylamine|bromide|propionate|dipropionate|valerate|furoate|axetil|proxetil|human|ip)\b).*", re.I)


#: Sold here under a name RxNorm does not have: the same medicine under the name it does have.
SAME = {
    "acetylsalicylic acid": "aspirin", "aciclovir": "acyclovir", "adrenaline": "epinephrine", "amoxycillin": "amoxicillin", "frusemide": "furosemide", "insulin": "insulin, regular, human",
    "insulin aspart": "insulin aspart, human", "isophane": "insulin isophane", "levosalbutamol": "levalbuterol", "lignocaine": "lidocaine", "nicoumalone": "acenocoumarol", "noradrenaline": "norepinephrine",
    "paracetamol": "acetaminophen", "rifampicin": "rifampin", "salbutamol": "albuterol", "thyroxine": "levothyroxine", "beclometasone": "beclomethasone", "cyclosporin": "cyclosporine",
    "nortryptyline": "nortriptyline", "divalproex": "valproate", "sodium valproate": "valproate", "phenobarbitone": "phenobarbital", "cyanocobalamin": "vitamin b12", "dabigatran": "dabigatran etexilate",
    "ethinylestradiol": "ethinyl estradiol", "norethisterone": "norethindrone", "erythropoietin": "epoetin alfa", "pheniramine maleate": "pheniramine", "dosulepine": "dothiepin",
}
#: Not sold in the US at all: the family, by the ending the WHO gives to all its members (INN stems).
STEMS = {"dipine": "C08CA", "gliptin": "A10BH", "gliflozin": "A10BK", "sartan": "C09CA", "pril": "C09AA", "olol": "C07AB", "vastatin": "C10AA", "prazole": "A02BC", "glitazone": "A10BG", "phylline": "R03DA"}


def names(text: str) -> list[str]:
    out = []
    for part in re.split(r",|\+|&|\band\b|/", text):
        name = END.sub("", " " + part.strip()).strip(" .-*").lower()
        if re.fullmatch(r"[a-z][a-z -]{3,30}", name) and len(name.split()) <= 2:
            out.append(name)
    return out


def listed(folder: Path):
    products, line = [], ""
    for raw in (folder / "ja.txt").read_text(encoding="utf-8", errors="ignore").splitlines():
        m = re.match(r"\s*\d+\s+\d+\s{2,}(\S.*)", raw)
        text = re.split(r"\s{3,}", (m[1] if m else raw).strip())[0]
        if m:
            products.append(line)
            line = text
        elif text:
            line += " " + text
    count = Counter(n for p in products + [line] for n in set(names(p)))
    essential = set()
    for raw in (folder / "nlem.txt").read_text(encoding="utf-8", errors="ignore").splitlines():
        if m := re.match(r"\s*\d{1,3}\.\s+([A-Z][A-Za-z -]{3,}.*)", raw):
            essential.update(names(re.split(r"\s{3,}", m[1])[0]))
    return count, essential


def classes(name: str, source: str, rela: str = "") -> dict:
    query = {"drugName": name, "relaSource": source} | ({"relas": rela} if rela else {})
    for wait in (1, 3, 0):
        try:
            with urlopen(API + urlencode(query), timeout=20) as r:
                found = (json.load(r).get("rxclassDrugInfoList") or {}).get("rxclassDrugInfo") or []
                return {x["rxclassMinConceptItem"]["classId"]: x["rxclassMinConceptItem"]["className"] for x in found}
        except OSError:
            if not wait:
                raise
            time.sleep(wait)


def look_up(name: str, folder: Path):
    kept = folder / "found" / f"{name}.json"  # a run that stops goes on from here
    if not kept.exists():
        kept.parent.mkdir(exist_ok=True)
        ask = SAME.get(name, name)
        kept.write_text(json.dumps([name, sorted(set(classes(ask, "MEDRT", "may_treat").values())), sorted(classes(ask, "ATC"))]))
    name, uses, atc = json.loads(kept.read_text())
    return name, uses, atc or ([] if uses else [code for stem, code in STEMS.items() if name.endswith(stem)])


if __name__ == "__main__":
    count, essential = listed(Path(sys.argv[1]))
    wanted = sorted(set(count) | essential | {"thyroxine", "salbutamol", "levothyroxine", "cetirizine"})
    with ThreadPoolExecutor(8) as pool:  # well under the 20 a second they allow
        rows = list(pool.map(lambda n: look_up(n, Path(sys.argv[1])), wanted))
    table = {n: {"uses": uses, "atc": atc, "products": count[n], "essential": n in essential} for n, uses, atc in rows if uses or atc}
    Path(__file__).with_name("medicines.json").write_text(
        "{\n" + ",\n".join(f"{json.dumps(n)}: {json.dumps(v)}" for n, v in table.items()) + "\n}\n", encoding="utf-8", newline="\n")
    print(len(wanted), "names,", len(table), "medicines known. Not known:", ", ".join(n for n, u, a in rows if not (u or a)))
