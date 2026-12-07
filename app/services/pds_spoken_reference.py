"""Interpret number groups in a ticket reference or street address."""
import re

ONES = "zero one two three four five six seven eight nine".split()
TEENS = "ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
VALUES = {word: str(i) for i, word in enumerate(ONES + TEENS)}
VALUES.update({word: str(n * 10) for n, word in enumerate(TENS, 2)})
VALUES["oh"] = "0"
DIGIT_WORD = r"(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)"
DIGIT_RUN = re.compile(r"\b" + DIGIT_WORD + r"(?:\s+" + DIGIT_WORD + r"){1,7}\b", re.I)
STREET = re.compile(r"\b(\d{1,7})\s+((?:[a-z][\w'-]*\s+){1,5}(?:way|rd|road|st|street|ave|avenue|ln|lane|dr|drive|blvd|boulevard|ct|court))\b", re.I)
ENDINGS = dict(road="rd", street="st", avenue="ave", lane="ln", drive="dr", boulevard="blvd", court="ct")
PREFIX = re.compile(r"^(?:(?:it['’]s|use|for|the|job|ticket|number|work order)\s+|#\s*)*", re.I)


def number_group(words):
    parts = re.split(r"[\s-]+", words.strip().lower())
    out = []
    prior = None
    for word in parts:
        if word.isascii() and word.isdigit():
            out.append(word)
        elif word in VALUES:
            if out and prior in TENS and word in ONES[1:]:
                out[-1] = str(int(out[-1]) + int(VALUES[word]))
            else:
                out.append(VALUES[word])
        else:
            return ""
        prior = word
    return "".join(out)


def job_number(text):
    value = PREFIX.sub("", text.strip().strip(".?! "), count=1)
    separator = r"\b(?:dash|hyphen)\b" if re.search(r"\b(?:dash|hyphen)\b", value, re.I) else "[-–—]"
    match = re.fullmatch(r"(.{1,65}?)\s*" + separator + r"\s*(.{1,50})", value, re.I)
    if not match:
        return ""
    prefix, sequence = (number_group(part) for part in match.groups())
    if len(prefix) == 4 and 1 <= int(prefix[:2]) <= 12 and 1 <= len(sequence) <= 5:
        return prefix + "-" + sequence
    return ""


def street_key(text):
    text = DIGIT_RUN.sub(lambda m: "".join(VALUES[w] for w in m[0].lower().split()), text)
    match = STREET.search(text)
    if not match:
        return ""
    words = match[2].casefold().split()
    words[-1] = ENDINGS.get(words[-1], words[-1])
    return " ".join([match[1], *words])
