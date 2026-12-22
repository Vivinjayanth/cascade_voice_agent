"""Makes medicines.json, once, from official lists: which medicines there are in India, and what each is used for.

    python backend/build_medicines.py <folder with ja.txt and nlem.txt> [folder of the unpacked brand list]

ja.txt    pdftotext -layout of the Jan Aushadhi list, 2,110 medicines (Press Information Bureau, Government of India):
          https://static.pib.gov.in/WriteReadData/specificdocs/documents/2026/feb/doc202626781701.pdf
nlem.txt  the same of the National List of Essential Medicines 2022 (Ministry of Health and Family Welfare):
          https://qps.nhsrcindia.org/sites/default/files/2022-09/nlem2022.pdf
Uses      RxClass, U.S. National Library of Medicine: "may treat" (MED-RT), and the WHO's drug classes (ATC).

Brands    Common Drug Codes for India, Flat Files Package (C-DAC, Pune): https://www.nrces.in/services/national-releases, to be downloaded by hand.
          It may be passed on within India only, so what is made of it, brands.json, stays on this computer and out of git. Without it the app
          works, and knows no brands.

One medicine is one entry: other names of it (acetaminophen for paracetamol) are found by RxNorm's number of the ingredient and kept under "also".
Only names of medicines are sent, never anything about a caller. The app itself never goes online for a medicine.
"""
import csv
import json
import re
import sys
import time
from pydoc_data.topics import topics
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
    r"hydrobromide|nitrate|dihydrate|dihydrochloride|anhydrous|micronized|acefyllinate|etabonate|hyclate|cutaneous|actuation|trihydrate|medoxomil|diethylamine|bromide|propionate|dipropionate|valerate|furoate|axetil|proxetil|human|ip)\b).*", re.I)


#: Sold here under a name RxNorm does not have: the same medicine under the name it does have.
SAME = {
    "acetylsalicylic acid": "aspirin", "aciclovir": "acyclovir", "adrenaline": "epinephrine", "amoxycillin": "amoxicillin", "frusemide": "furosemide", "insulin": "insulin, regular, human",
    "insulin aspart": "insulin aspart, human", "isophane": "insulin isophane", "levosalbutamol": "levalbuterol", "lignocaine": "lidocaine", "nicoumalone": "acenocoumarol", "noradrenaline": "norepinephrine",
    "paracetamol": "acetaminophen", "rifampicin": "rifampin", "salbutamol": "albuterol", "thyroxine": "levothyroxine", "beclometasone": "beclomethasone", "cyclosporin": "cyclosporine",
    "nortryptyline": "nortriptyline", "divalproex": "valproate", "sodium valproate": "valproate", "phenobarbitone": "phenobarbital", "cyanocobalamin": "vitamin b12", "dabigatran": "dabigatran etexilate",
    "ethinylestradiol": "ethinyl estradiol", "norethisterone": "norethindrone", "erythropoietin": "epoetin alfa", "pheniramine maleate": "pheniramine", "dosulepine": "dothiepin",
}
#: Said in answers all the time, and in none of the texts that ordinary words are taken from.
SPOKEN = """ okay once twice thrice daily weekly morning afternoon evening night breakfast lunch dinner tablet capsule january february march april may june july august september
october november december monday tuesday wednesday thursday friday saturday sunday mother father wife husband sorry thanks hello doctor hospital
haan nahi nahin subah shaam raat dopahar khana goli dawa dawai roz lena leta leti mera meri mujhe thi tha the hai hoon kiya abhi pehle saal mahina hafta din ek do teen char kabhi thoda pata yaad theek
beligge madhyahna sanje ratri oota maatre maatregalu dina vaara tingalu varsha ond ondu eradu mooru nanage nanna illa howdu haudu beku beda hinde gottilla """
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


def classes(name: str, source: str, rela: str = "") -> tuple[dict, set]:
    """Its classes, and the number RxNorm gives the ingredient: the same for paracetamol and acetaminophen."""
    query = {"drugName": name, "relaSource": source} | ({"relas": rela} if rela else {})
    for wait in (1, 3, 0):
        try:
            with urlopen(API + urlencode(query), timeout=20) as r:
                found = (json.load(r).get("rxclassDrugInfoList") or {}).get("rxclassDrugInfo") or []
                return ({x["rxclassMinConceptItem"]["classId"]: x["rxclassMinConceptItem"]["className"] for x in found},
                        {x["minConcept"]["rxcui"] for x in found if x["minConcept"]["tty"] == "IN"})
        except OSError:
            if not wait:
                raise
            time.sleep(wait)


def look_up(name: str, folder: Path):
    kept = folder / "found" / f"{name}.json"  # a run that stops goes on from here
    if not kept.exists():
        kept.parent.mkdir(exist_ok=True)
        ask = SAME.get(name, name)
        (uses, one), (atc, two) = classes(ask, "MEDRT", "may_treat"), classes(ask, "ATC")
        kept.write_text(json.dumps([name, sorted(set(uses.values())), sorted(atc), sorted(one | two)]))
    name, uses, atc, number = json.loads(kept.read_text())
    return name, number, uses, atc or ([] if uses else [code for stem, code in STEMS.items() if name.endswith(stem)])


def one_each(rows, count, essential) -> dict:
    """The table, with every medicine in it once, under the name most used in India."""
    same: dict = {}
    for name, number, uses, atc in rows:
        if uses or atc:
            same.setdefault(tuple(number) or SAME.get(name, name), []).append((name, uses, atc))
    table = {}
    for group in same.values():
        group.sort(key=lambda g: (-count[g[0]], g[0] not in essential, g[0] not in SAME, g[0]))
        table[group[0][0]] = {
            "uses": sorted({u for g in group for u in g[1]}), "atc": sorted({a for g in group for a in g[2]}), "products": sum(count[g[0]] for g in group),
            "essential": any(g[0] in essential for g in group), "also": sorted(({g[0] for g in group} | {SAME[g[0]] for g in group if g[0] in SAME and "," not in SAME[g[0]]}) - {group[0][0]}),
        }
    return dict(sorted(table.items()))


def branded(folder: Path) -> dict[str, set[str]]:
    """{"glycomet": {"metformin"}}: every brand once, without its strength, with the ingredients of all that is sold under it."""
    base = next(folder.rglob("BrandMaster.txt")).parent

    def rows(name):
        with open(base / name, encoding="utf-8-sig", newline="") as f:
            return list(csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE))[1:]

    generic = {r[0]: names(re.sub(r"\(as [^)]*\)", "", r[1])) for r in rows("GenericMaster.txt")}
    product = {r[0]: " ".join(re.findall(r"[a-z]+", r[1].lower())) for r in rows("ProductMaster.txt")}
    out: dict[str, set[str]] = {}
    for r in rows("BrandMaster.txt"):
        if product.get(r[2]) and generic.get(r[4]):
            out.setdefault(product[r[2]], set()).update(generic[r[4]])
    # There are brands called "Okay", "Once" and "March": they would be found in ordinary talk. English is taken from the list's own descriptions,
    # Python's manual and the questions we ask; the rest is by hand.
    ordinary = Counter(w for r in rows("SubstanceMaster.txt") for w in re.findall(r"(?<![.!?] )\b[a-z]{2,}\b", r[4]))
    ordinary.update(re.findall(r"[a-z]+", (" ".join(topics.values()) + Path(__file__).with_name("script.txt").read_text(encoding="utf-8") + SPOKEN).lower()))
    return {b: i for b, i in out.items() if any(len(w) > 2 and not ordinary[w] for w in b.split())}


def save(name: str, data: dict) -> None:
    rows = ",\n".join(f"{json.dumps(k)}: {json.dumps(v)}" for k, v in data.items())
    Path(__file__).with_name(name).write_text("{\n" + rows + "\n}\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    here = Path(sys.argv[1])
    count, essential = listed(here)
    brands = branded(Path(sys.argv[2])) if len(sys.argv) > 2 else {}
    sold = Counter(i for made_of in brands.values() for i in made_of)
    wanted = sorted(set(count) | essential | {"thyroxine", "salbutamol"})
    extra = sorted(n for n, times in sold.items() if times >= 5 and n not in wanted)
    with ThreadPoolExecutor(10) as pool:  # well under the 20 a second they allow
        rows = list(pool.map(lambda n: look_up(n, here), wanted + extra))
    table = one_each(rows[:len(wanted)], count, essential)
    save("medicines.json", table)
    print(len(wanted), "names,", len(table), "medicines,", sum(len(m["also"]) for m in table.values()), "other names folded in")
    if brands:
        full = one_each(rows, count, essential)
        # The same medicine must have the same name in both files.
        new = {n: m for n, m in full.items() if n not in table and not set(m["also"]) & {x for k, m2 in table.items() for x in [k, *m2["also"]]}}
        name_of = {x: k for t in (new, table) for k, m in t.items() for x in [k, *m["also"]]}
        name_of |= {x: name_of[y] for k, m in full.items() for x in [k, *m["also"]] if x not in name_of for y in [k, *m["also"]] if y in name_of}
        known = {b: sorted({name_of[i] for i in made_of if i in name_of}) for b, made_of in sorted(brands.items()) if b not in name_of}
        save("brands.json", {"medicines": new, "names": {x: k for x, k in name_of.items() if x not in table and x not in new}, "brands": {b: i for b, i in known.items() if i}})
        print(len(brands), "brands,", sum(map(bool, known.values())), "with a known ingredient;", len(new), "more medicines")
