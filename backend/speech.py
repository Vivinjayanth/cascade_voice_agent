"""What speech to text gives, made readable for the rules: sentences that are not finished, words spelled letter by letter, other scripts, dates.
No network and no model. What comes out is for matching and checking only: the transcript, and what the model reads, keep the caller's own words."""
import re
import unicodedata
from datetime import date

EDGE = " \t\n.,;:!?…।॥\"'()-"

#: A sentence that ends with one of these goes on ("Metformin for my"). A set for each language: only the last word is looked up, so a longer list costs no time.
#: Words that also end a full answer are left out ("so", Hindi "पर", "के लिए"): a wrong one costs the caller a wait.
#: ponytail: made by hand; a native speaker should read the languages other than English.
GOES_ON = {k: set(v.split()) for k, v in {
    "en-IN": "and or but because my the a an by around about for from with at in of to since then also it's if until during into than",
    "hi-IN": "और या लेकिन मगर क्योंकि कि तथा एवं मुझे मेरा मेरी मेरे मैं aur lekin magar kyunki kyonki mujhe mera meri mere",
    "mr-IN": "आणि किंवा परंतु कारण मला माझा माझी माझे",
    "kn-IN": "ಮತ್ತು ಆದರೆ ಅಥವಾ ಹಾಗೂ ಯಾಕೆಂದರೆ ಏಕೆಂದರೆ ನನ್ನ ನನಗೆ mattu aadre adre athava nanna nanage",
    "ta-IN": "மற்றும் மேலும் ஆனால் அல்லது ஏனென்றால் ஏனெனில் என் எனது எனக்கு",
    "te-IN": "మరియు కానీ కాని లేదా ఎందుకంటే నా నాకు",
    "ml-IN": "പക്ഷേ പക്ഷെ കൂടാതെ അല്ലെങ്കിൽ കാരണം എന്റെ എനിക്ക്",
    "bn-IN": "আর এবং কিন্তু অথবা কারণ আমার আমাকে",
    "gu-IN": "અને અથવા પરંતુ કારણકે મારો મારી મારું મને",
    "pa-IN": "ਅਤੇ ਤੇ ਪਰ ਜਾਂ ਕਿਉਂਕਿ ਮੈਨੂੰ ਮੇਰਾ ਮੇਰੀ ਮੇਰੇ",
    "od-IN": "ଏବଂ ଓ ଆଉ କିନ୍ତୁ କିମ୍ବା କାରଣ ମୋର ମୋତେ",
}.items()}
_ENDS = {unicodedata.normalize("NFC", w) for words in GOES_ON.values() for w in words}
#: More than one word. "Yes, I take." is a full answer, "I take" alone is not.
_PHRASES = re.compile(r"\b(?:name is|dosage is|dose is|it is called|the (?:first|second|third)|and i (?:didn't|don't|was|am|have|had))$", re.I)
_VERBS = re.compile(r"\bi(?:'m| am| was| have been|'ve been|)(?: also| currently| only)? (?:take|taking|took|using)$", re.I)
_YES_NO = re.compile(r"^\W*(?:yes|yeah|yep|no|nope|haan?|nahi|howdu|haudu|illa)\b", re.I)
#: "My blood group is A": a letter, not the start of something.
_LETTER_A = re.compile(r"\b(?:group|type|vitamin|hepatitis|grade|class|plan)(?: is| was)? a$", re.I)


def unfinished(said: str) -> bool:
    text = unicodedata.normalize("NFC", said).strip(EDGE)
    words = [w.strip(EDGE).lower() for w in re.sub(r"(?<=\b\w)[.-](?=\w\b)", " ", text).split()]
    if len(words) < 2:
        return False
    if words[-1] in _ENDS:
        return not _LETTER_A.search(text)
    if len(words) > 2 and any(all(len(w) <= 2 for w in words[-n:]) and "".join(words[-n:]) in _ENDS for n in (2, 3, 4)):
        return True  # "a n d", "औ र"
    return bool(_PHRASES.search(text)) or bool(_VERBS.search(text) and not _YES_NO.match(text))


# -- spelled letter by letter ---------------------------------------------------------------------
#: How Hindi and Kannada write the names of the English letters. ponytail: these two first; the others once real calls show what Sarvam sends for them.
_LETTERS = {
    "a": "ए ಎ ಏ", "b": "बी ಬಿ ಬೀ", "c": "सी ಸಿ ಸೀ", "d": "डी ಡಿ ಡೀ", "e": "ई इ ಇ ಈ", "f": "एफ एफ़ ಎಫ್", "g": "जी ಜಿ ಜೀ", "h": "एच ಎಚ್ ಹೆಚ್", "i": "आई आइ ಐ",
    "j": "जे ಜೆ ಜೇ", "k": "के ಕೆ ಕೇ", "l": "एल ಎಲ್", "m": "एम ಎಂ ಎಮ್", "n": "एन ಎನ್", "o": "ओ ಓ ಒ", "p": "पी ಪಿ ಪೀ", "q": "क्यू ಕ್ಯೂ ಕ್ಯು", "r": "आर ಆರ್", "s": "एस ಎಸ್",
    "t": "टी ಟಿ ಟೀ", "u": "यू ಯು ಯೂ", "v": "वी ವಿ ವೀ", "w": "डब्ल्यू डबल्यू ಡಬ್ಲ್ಯೂ ಡಬ್ಲ್ಯು", "x": "एक्स ಎಕ್ಸ್", "y": "वाई वाय ವೈ", "z": "ज़ेड जेड ಝಡ್ ಜೆಡ್",
}
_LETTER = {unicodedata.normalize("NFC", w): k for k, v in _LETTERS.items() for w in v.split()} | {c: c for c in _LETTERS}


def spelled(said: str) -> list[str]:
    """Words told letter by letter, three letters or more: "D O L O 650", "डी ओ एल ओ" -> ["dolo"]. Never "BP" or "mg"."""
    out, run = [], ""
    for w in [*re.sub(r"(?<=\b[A-Za-z])[.-](?=[A-Za-z]\b)", " ", unicodedata.normalize("NFC", said)).split(), ""]:
        letter = _LETTER.get(w.strip(EDGE).lower(), "")
        if not letter and len(run) >= 3:
            out.append(run)
        run = run + letter if letter else ""
    return out


# -- other scripts, in English letters --------------------------------------------------------------
#: The scripts of India lie in Unicode one after the other, each letter at the same place in its own block of 128: one table reads them all.
_ROMAN = dict(zip(range(0x05, 0x15), "a aa i ii u uu ri li e e e ai o o o au".split())) | dict(zip(range(0x15, 0x3A), (
    "k kh g gh n ch chh j jh n t th d dh n t th d dh n n p ph b bh m y r r l l l v sh sh s h").split())) | dict(zip(range(0x3E, 0x4D), "aa i ii u uu ri ri e e e ai o o o au".split()))
_ROMAN |= {0x01: "n", 0x02: "n", 0x03: "h", 0x58: "k", 0x59: "kh", 0x5A: "g", 0x5B: "z", 0x5C: "r", 0x5D: "rh", 0x5E: "f", 0x5F: "y"}


def roman(text: str) -> str:
    """"डोलो", "ಡೋಲೋ" -> "dolo": near enough to look a name up by its sound."""
    out, text = "", unicodedata.normalize("NFC", text)
    for ch, after in zip(text, text[1:] + " "):
        at = ord(ch) - 0x0900
        if not 0 <= at < 0x480:
            out += ch
            continue
        at, then = at % 0x80, (ord(after) - 0x0900) % 0x80 if 0x0900 <= ord(after) < 0x0D80 else 0
        if at == 0x3C or at == 0x4D:
            continue
        out += _ROMAN.get(at, "")
        if (0x15 <= at < 0x3A or 0x58 <= at < 0x60) and not 0x3E <= then <= 0x4D and then != 0x3C and 0 < then:
            out += "a"  # a consonant without a sign carries an "a", but not at the end of a word
    return out


# -- numbers -------------------------------------------------------------------------------------------
def digits(text: str) -> str:
    """"one twenty by eighty" -> "120 by 80", "three ninety six" -> "396", "one lakh" -> "100000"."""
    big = {"hundred": 100, "thousand": 1000, "lakh": 100000}
    word = rf"(?:{'|'.join([*NUMBERS, *big])})\b"

    def number(m):
        out, now = [], None
        for w in re.findall(word, m[0].lower()):
            n = NUMBERS.get(w)
            if w in big:
                now = (now or 1) * big[w]
            elif now is None:
                now = n
            elif now >= 100 and now % 100 == 0 or (n < 10 and now % 10 == 0 and now % 100 >= 20):
                now += n
            elif now < 10 or (n < 10 and now % 10 == 0 and now % 100 < 20):
                now = now * (100 if n >= 10 else 10) + n
            else:
                out, now = [*out, now], n
        return " ".join(map(str, [*out, now]))
    return re.sub(rf"\b{word}(?:(?:[\s-]+|(?<=hundred) and ){word})*\b", number, text, flags=re.I)


# -- dates --------------------------------------------------------------------------------------------
NUMBERS = {w: n for n, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split())}
NUMBERS |= {w: n * 10 for n, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
_ORDINALS = {w: n for n, w in enumerate("first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth twentieth".split(), 1)}
_ORDINALS |= {"thirtieth": 30}
MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
#: ponytail: made by hand; a spelling that is missing is left to the model, as before.
_MONTHS_IN = {unicodedata.normalize("NFC", w): MONTHS[n] for line in (
    "जनवरी फरवरी मार्च अप्रैल मई जून जुलाई अगस्त सितंबर अक्टूबर नवंबर दिसंबर", "जनवरी फ़रवरी मार्च अप्रैल मई जून जुलाई अगस्त सितम्बर अक्तूबर नवम्बर दिसम्बर",
    "जानेवारी फेब्रुवारी मार्च एप्रिल मे जून जुलै ऑगस्ट सप्टेंबर ऑक्टोबर नोव्हेंबर डिसेंबर", "ಜನವರಿ ಫೆಬ್ರವರಿ ಮಾರ್ಚ್ ಏಪ್ರಿಲ್ ಮೇ ಜೂನ್ ಜುಲೈ ಆಗಸ್ಟ್ ಸೆಪ್ಟೆಂಬರ್ ಅಕ್ಟೋಬರ್ ನವೆಂಬರ್ ಡಿಸೆಂಬರ್",
    "ஜனவரி பிப்ரவரி மார்ச் ஏப்ரல் மே ஜூன் ஜூலை ஆகஸ்ட் செப்டம்பர் அக்டோபர் நவம்பர் டிசம்பர்", "జనవరి ఫిబ్రవరి మార్చి ఏప్రిల్ మే జూన్ జూలై ఆగస్టు సెప్టెంబర్ అక్టోబర్ నవంబర్ డిసెంబర్",
    "ജനുവരി ഫെബ്രുവരി മാർച്ച് ഏപ്രിൽ മേയ് ജൂൺ ജൂലൈ ഓഗസ്റ്റ് സെപ്റ്റംബർ ഒക്ടോബർ നവംബർ ഡിസംബർ", "জানুয়ারি ফেব্রুয়ারি মার্চ এপ্রিল মে জুন জুলাই আগস্ট সেপ্টেম্বর অক্টোবর নভেম্বর ডিসেম্বর",
    "જાન્યુઆરી ફેબ્રુઆરી માર્ચ એપ્રિલ મે જૂન જુલાઈ ઓગસ્ટ સપ્ટેમ્બર ઓક્ટોબર નવેમ્બર ડિસેમ્બર", "ਜਨਵਰੀ ਫਰਵਰੀ ਮਾਰਚ ਅਪ੍ਰੈਲ ਮਈ ਜੂਨ ਜੁਲਾਈ ਅਗਸਤ ਸਤੰਬਰ ਅਕਤੂਬਰ ਨਵੰਬਰ ਦਸੰਬਰ",
    "ଜାନୁଆରୀ ଫେବୃଆରୀ ମାର୍ଚ୍ଚ ଅପ୍ରେଲ ମଇ ଜୁନ ଜୁଲାଇ ଅଗଷ୍ଟ ସେପ୍ଟେମ୍ବର ଅକ୍ଟୋବର ନଭେମ୍ବର ଡିସେମ୍ବର") for n, w in enumerate(line.split())}
_NAME = rf"(?:{'|'.join(MONTHS)})[a-z]*"
_DATES = re.compile(
    rf"\b(?P<y1>(?:19|20)\d\d)-(?P<m1>\d\d?)-(?P<d1>\d\d?)\b|\b(?P<d2>\d\d?)(?:st|nd|rd|th)?\W+(?:of )?(?P<n2>{_NAME})\W+(?P<y2>\d{{4}}|\d\d)\b|\b(?P<n3>{_NAME})\W+(?P<d3>\d\d?)(?:st|nd|rd|th)?\W+(?P<y3>\d{{4}}|\d\d)\b|"
    r"\b(?P<d4>\d\d?)[\s/.-]+(?P<m4>\d\d?)[\s/.-]+(?P<y4>\d{4}|\d\d)\b(?![\s/.-]*\d)|\b(?P<d5>\d\d)(?P<m5>\d\d)(?P<y5>(?:19|20)\d\d)\b", re.I)


def _found(text: str) -> list[tuple[int, int, str]]:
    out = []
    for m in _DATES.finditer(text):
        g = {k[0]: v for k, v in m.groupdict().items() if v}
        year, month = int(g["y"]), int(g["m"]) if "m" in g else MONTHS.index(g["n"][:3].lower()) + 1
        if year < 100:  # "5 March 01": the latest such year that is not still to come
            year += 2000 if year <= date.today().year % 100 else 1900
        out.append((m.start(), m.end(), f"{year}-{month:02}-{int(g['d']):02}"))
    return out


def iso_date(value: str) -> str:
    """"12th March 1988", "March 12, 1988" or "12/3/1988" as 1988-03-12; anything else as it is."""
    found = _found(value)
    return found[0][2] if found else value


def said_date(said: str, read: str = "") -> str:
    """The date in their own words, "1 1 2001" or "one one two thousand one", as 2001-01-01; "" where there is none.
    A model reads such a row of numbers as another date now and then, so its version is not used. Of two dates the last counts: "15 March 2001, sorry, 5 March 2001".
    ``read``: the date the model read. When their words hold several dates and this is one of them, it is the one: "1-1-2009, 1-2-3-4-5-6-7-8-9-10" is not 8-9-10."""
    def number(m):
        a, b = NUMBERS.get(m["tens"].lower(), 0), NUMBERS.get(m["ones"].lower(), 0) or _ORDINALS.get(m["ones"].lower(), 0)
        return str(a + b)
    ones, tens = "|".join([w for w, n in NUMBERS.items() if 0 < n < 10] + [w for w, n in _ORDINALS.items() if n < 10]), "|".join(w for w, n in NUMBERS.items() if n >= 20)
    text = " ".join(_MONTHS_IN.get(w.strip(EDGE), w) for w in unicodedata.normalize("NFC", said).split())
    text = re.sub(r"\d", lambda m: str(int(m[0])), text)  # ५ is a digit too
    text = re.sub(rf"\b(?P<tens>{tens})[ -](?P<ones>{ones})\b", number, text, flags=re.I)
    text = re.sub(rf"\b(?:{'|'.join([*_ORDINALS, *NUMBERS])})\b", lambda m: str(NUMBERS.get(m[0].lower(), _ORDINALS.get(m[0].lower()))), text, flags=re.I)
    text = re.sub(r"\b2 thousand(?: and)?(?: (\d\d?))?\b", lambda m: str(2000 + int(m[1] or 0)), text, flags=re.I)
    text = re.sub(r"\b(19|20) (\d\d)\b(?! \d)", r"\1\2", text)
    found = [f for f in _found(text) if not re.search(r"\bnot\W+(?:on |the )*$", text[:f[0]], re.I)]  # "1 1 2001, not 1 1 1991"
    if not found or re.search(r"\b(?:19|20)\d\d\b", text[found[-1][1]:]) and not re.search(r"\bnot\b", text[found[-1][1]:], re.I):
        return ""  # "5 March 2001, no, 2002": for the model to read
    dates = [f[2] for f in found]
    if len(set(dates)) > 1 and read in dates and not re.search(r"\b(?:sorry|no|not|mean|actually|correction|rather)\b", text[found[0][1]:found[-1][0]], re.I):
        return read  # nothing between them takes the first one back: a row of numbers after it is no second date
    return dates[-1]
