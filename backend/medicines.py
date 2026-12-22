"""What medicines.json (made by build_medicines.py from official lists) says of a medicine. Looked up here, never online."""
import difflib
import json
import re
from functools import lru_cache
from pathlib import Path



def _load(name: str) -> dict:
    path = Path(__file__).with_name(name)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


_local = _load("brands.json")  # brand names: only on a computer where build_medicines.py has made it
TABLE: dict[str, dict] = _load("medicines.json") | _local.get("medicines", {})
#: Every name a medicine goes by, with what is in it: {"glycomet": ("metformin",), "acetaminophen": ("paracetamol",)}.
NAMES: dict[str, tuple[str, ...]] = {b: tuple(i) for b, i in _local.get("brands", {}).items()} | {x: (n,) for x, n in _local.get("names", {}).items()}
NAMES |= {x: (n,) for n, m in TABLE.items() for x in [n, *m.get("also", [])]}
#: Which condition of the form a medicine can belong to: by the illnesses it treats, or by its class (WHO ATC code).
CARDS = {
    "Hypertension": (r"^hypertension(?!, (?:pulm|ocul|port|intra))", "C02 C03 C07 C08 C09"),
    "High Cholesterol": (r"lipid|cholesterol", "C10"),
    "Deep Vein Thrombosis (DVT)": (r"thrombo|embol", "B01"),
    "Diabetes": (r"diabetes mell", "A10"),
    "Thyroid Disorder": (r"hypothyroid|hyperthyroid|goiter|graves", "H03"),
    "Hormonal Disorders (PCOS/PCOD, Adrenal or Pituitary)": (r"polycystic|pituit|adrenal|acromeg|hypogonad|amenorr", "G03 H01 H02 A10BA"),
    "Asthma / Bronchitis / COPD": (r"asthma|bronch|obstructive", "R03"),
    "Peptic Ulcer / Gastritis / GERD / IBS / Colitis": (r"ulcer|gastr|dyspep|colitis|irritable|heartburn|nausea|vomit", "A02 A03 A04 A07"),
    "Cancer / Malignancy": (r"neoplasm|carcinoma|leukemia|lymphoma|melanoma|myeloma", "L01 L02"),
    "Eczema / Psoriasis / Chronic Skin Conditions": (r"dermat|psoria|eczema|acne|prurit|urtic", "D"),
    "Migraines / Chronic Headaches": (r"migraine|headache", "N02"),
    "Epilepsy / Fits / Seizures": (r"epilep|seizure", "N03"),
    "Mental Health Conditions": (r"depress|anxi|schizo|bipolar|psychot|sleep|insomnia|obsess|panic", "N05 N06"),
    "Arthritis / Gout": (r"arthrit|gout|pain|inflamm", "M01 M02 M04 N02"),
    "Kidney Disease / Prostate / UTI": (r"prostat|urinary|kidney|renal|\bedema", "G04 J01"),
    "Anaemia / Abnormal Blood Tests": (r"anemia|iron", "B03"),
    "Food / Drug / Dust / Skin / Seasonal Allergies": (r"allerg|hypersens|rhinitis|urtic|anaphyl", "R06 R01"),
    "Heart Attack / Coronary Artery Disease": (r"angina|myocard|coronary|heart(?!burn)|arrhyth|fibrillat", "C01 C03 C07 C08 C09 C10 B01"),
    "Stroke / TIA / Paralysis": (r"stroke|cerebr|ischemic att", "B01"),
    "Tuberculosis": (r"tubercul", "J04"),
    "Fever / COVID-19 / Dengue / Typhoid": (r"fever|malaria|covid|typhoid|infection|pain", "N02 J01 J05 P01"),
}
#: A medicine that belongs to these and nothing else says much about the illness; paracetamol does not.
TELLING = {
    "Hypertension", "High Cholesterol", "Deep Vein Thrombosis (DVT)", "Diabetes", "Thyroid Disorder", "Asthma / Bronchitis / COPD", "Cancer / Malignancy",
    "Hormonal Disorders (PCOS/PCOD, Adrenal or Pituitary)", "Epilepsy / Fits / Seizures", "Mental Health Conditions", "Tuberculosis",
    "Heart Attack / Coronary Artery Disease", "Stroke / TIA / Paralysis",
}

#: What people take every day, so what a caller is most likely to name: families of medicines (ATC), for blood pressure, sugar, cholesterol, heart, thyroid,
#: breathing, allergy, acidity, fits and mood.
EVERYDAY = "C09 C08 A10BA A10A A10BB A10BH A10BK C07AB C03 C10AA B01AC H03 R03 R06AE A02BC N03 N05B N06A N02BE".split()

#: Brands most people in India know, for speech to text to listen for. ponytail: by hand; the lists do not say how much of a brand is sold.
BRANDS = ("Glycomet Telma Ecosprin Thyronorm Eltroxin Pan Dolo Crocin Amlokind Januvia Concor Shelcal Storvas Atorva Montair Asthalin Foracort Clopilet Galvus Amaryl "
          "Combiflam Losar").split()


@lru_cache(None)
def cards(name: str) -> frozenset[str]:
    """The conditions of the form that a medicine, or anything in it, is for."""
    return frozenset(
        c for m in (TABLE[i] for i in NAMES[name]) for c, (use, atc) in CARDS.items()
        if any(re.search(use, u, re.I) for u in m["uses"]) or any(a.startswith(tuple(atc.split())) for a in m["atc"]))


def uses(name: str) -> list[str]:
    return list(dict.fromkeys(u for i in NAMES[name] for u in TABLE[i]["uses"])) or sorted(cards(name))


def named(text: str) -> list[str]:
    """The medicines and brands in a text, each once, the longest name first: "Telma H", not "Telma"."""
    words, out, n = re.findall(r"[a-z]+", text.lower()), [], 0
    while n < len(words):
        for size in (3, 2, 1):
            name = " ".join(words[n:n + size])
            if name in NAMES and (len(name) > 3 or name.capitalize() in BRANDS):
                out.append(name)
                break
        n += size if name in out else 1
    return list(dict.fromkeys(out))


@lru_cache(256)
def nearly(text: str) -> tuple[tuple[str, str], ...]:
    """What was heard and is no medicine, with the one it sounds like: ("amlo difeen", "amlodipine")."""
    words, out = [w for w in re.findall(r"[a-z]+", text.lower()) if w not in ("and", "for", "the", "with", "my")], []
    for said in words + [" ".join(p) for p in zip(words, words[1:])]:
        joined = said.replace(" ", "")
        if len(joined) >= 7 and said not in NAMES and not any(w in TABLE for w in said.split()) and (like := difflib.get_close_matches(joined, [n for n in TABLE if n[:4] == joined[:4]], 1, 0.68 if " " in said else 0.8)):
            out.append((said, like[0]))
    return tuple(out)


def telling(name: str) -> frozenset[str]:
    """The conditions it speaks for: those of each thing in it that is for nothing else."""
    return frozenset().union(*(cards(i) for i in NAMES[name] if cards(i) <= TELLING))


def common(limit: int = 50) -> list[str]:
    """The names speech to text should listen for: the most stocked of each family, in turns."""
    ranked = sorted((n for n in TABLE if TABLE[n]["products"]), key=lambda n: -TABLE[n]["products"] - 5 * TABLE[n]["essential"])
    families = [[n for n in ranked if any(a.startswith(f) for a in TABLE[n]["atc"])] for f in EVERYDAY]
    out = dict.fromkeys(names[turn] for turn in range(6) for names in families if len(names) > turn)
    return [n.capitalize() for n in list(out)[:limit - len(BRANDS)]] + BRANDS
