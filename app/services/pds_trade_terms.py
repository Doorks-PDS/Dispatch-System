"""PDS shop vocabulary. Match equipment names at word boundaries in descriptions."""
import re

# Keep the equipment name more specific than the stored dispatch skill family.
TERMS = (
    ("Rolling steel door", "Roll Up", r"r[ .-]*s[ .-]*d(?:s)?|rolling[- ]steel doors?|coiling steel doors?|rolling service doors?"),
    ("Security grille", "Roll Up", r"(?:security|rolling|coiling) grill(?:e)?s?"),
    ("Rolling fire door", "Roll Up", r"(?:rolling|coiling) fire doors?"),
    ("Rolling sheet door", "Roll Up", r"rolling sheet doors?"),
    ("Rolling counter door", "Roll Up", r"(?:rolling |coiling )?counter (?:shutters?|doors?)"),
    ("Roll-up door", "Roll Up", r"roll[- ]?up(?: doors?)?"),
    ("Hollow metal frame", "Man Door", r"(?:hollow[- ]metal|h[ .-]*m) (?:door )?frames?"),
    ("Hollow metal door", "Man Door", r"(?:hollow[- ]metal|h[ .-]*m) (?:doors?|leaves|leaf)"),
    ("Storefront frame", "Storefront Door", r"store[- ]?front (?:door )?frames?"),
    ("Storefront door", "Storefront Door", r"store[- ]?front(?: doors?)?"),
    ("Herculite door", "Herculite Door", r"herculite(?: doors?)?|frameless glass doors?"),
    ("Automatic door", "Automatic Door", r"automatic (?:sliding |swing(?:ing)? )?doors?|automatic sliders?"),
    ("Gate", "Roll/Swing Gate", r"(?:swing|slide|sliding|rolling|vehicular) gates?|gate operators?"),
    ("Insulating glass unit", "Glass", r"insulat(?:ed|ing) glass units?|i[ .-]*g[ .-]*u(?:s)?"),
    ("Glass", "Glass", r"glass (?:lites?|panes?)"),
    ("Man door", "Man Door", r"man[- ]doors?"),
)
MATCH = re.compile("|".join(f"(?P<t{i}>(?<![\\w-])(?:{pattern})(?![\\w-]))" for i, (_, _, pattern) in enumerate(TERMS)), re.I)


def hits(text):
    for match in MATCH.finditer(str(text or "")):
        name, family, _ = TERMS[int(match.lastgroup[1:])]
        yield match, name, family


def expand(text):
    """Expand explicit initialisms only. Leave original job/part identifiers intact."""
    text=re.sub(r"(?<![\w-])R\.S\.D\.(?=\s|$)", "RSD", str(text or ""), flags=re.I)
    text=re.sub(r"(?<![\w-])R[ .-]*S[ .-]*D\s+doors?\b","rolling steel door",text,flags=re.I)
    return MATCH.sub(lambda m: TERMS[int(m.lastgroup[1:])][0].lower()
                     if re.fullmatch(r"(?:r[ .-]*s[ .-]*ds?|hm .+|igus?)", m[0], re.I)
                     else m[0], text)


def families(text):
    return list(dict.fromkeys(family for _, _, family in hits(text)))


# Descriptive hardware terms are available for questions. They do not set a door
# type, recommend a technician or establish a replacement part.
HARDWARE_TERMS = {
    "hm": "hollow metal", "kd frame": "knock-down frame, supplied in pieces for assembly",
    "ohc": "overhead concealed closer", "ohc closer": "overhead concealed closer",
    "svr": "surface vertical rod", "cvr": "concealed vertical rod",
    "lh": "left hand", "rh": "right hand", "lhr": "left hand reverse", "rhr": "right hand reverse",
    "active leaf": "the leaf of a door pair that carries the latch or lock",
    "inactive leaf": "the other leaf of the pair, commonly secured by bolts",
    "door lite": "a glazed opening in a door", "door light": "a glazed opening in a door",
    "sidelite": "a glazed panel beside the door", "sidelight": "a glazed panel beside the door",
    "transom": "the panel or opening above the door",
    "f&i": "furnish and install",
}


def glossary_question(text):
    if not re.search(r"\b(?:what (?:is|are|does)|what(?:'s|’s)|stand for|mean(?:ing)?|define)\b", text, re.I):
        return ""
    match = re.fullmatch(r"(?:hey[, ]+moses[, ]+)?(?:what(?: is| are|'s|’s| does)|define)\s+(?:an? |the )?(.+?)(?:\s+(?:mean|stand for)(?: (?:at pds|here|in the shop))?)?[?!. ]*", text, re.I)
    if match:
        word = re.sub(r"\s+(?:in (?:the shop|our system)|at pds|here)$","",match[1],flags=re.I)
        if word.casefold() in {"operator", "overhead"}:
            return "Which equipment do you mean: a rolling door, an automatic pedestrian door, or a gate?"
        hardware = HARDWARE_TERMS.get(word.lower().strip(" ."))
        if hardware:
            return f"In door and hardware work, {word} means {hardware}."
        for term, name, family in hits(word):
            if term.span() == (0, len(word)):
                return f"At PDS, {word} means {name.lower()}. It uses the {family} dispatch skill."
    return ""
