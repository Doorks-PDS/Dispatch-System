"""Draft answers about PDS line items. Caller verifies the document and recipient.

Never look up current prices, infer visits from charges, or repeat the customer's
proposed amounts. Only the printed quantities, prices and tax flags are evidence.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from math import isfinite
import re

from app.services.documents_store import document_amounts


# Operational policy, not confirmation that a particular customer was charged.
_TRIP = "The trip charge covers the time we pay our technicians to drive to the job site."
_FUEL = "The fuel charge covers the fuel used for the trip."
_MISC = "Miscellaneous parts are small supplies such as screws, shims and lubricant."
_POLICIES = {
    "labor": "Labor is billed using the hours and rate on each labor line. A crew rate applies to the crew as a whole.",
    "parts": "Parts and materials are listed by quantity and unit price.",
    "misc": _MISC,
    "freight": "Freight covers shipping parts or materials.",
    "tax": "The sales tax calculation uses the items marked taxable on the document.",
}

_ASK = re.compile(
    r"\?|\b(?:what|why|how|which|where|explain|clarify|clarification|question|curious|understand|"
    r"wondering|confused|help me|break ?down|itemi[sz](?:e[ds]?|ation)|waiv\w*|remov\w*|adjust|combin\w*|"
    r"disput\w*|wrong|incorrect|charged twice|double charged|overcharg\w*|duplicat\w*|too high|too much|billed twice|consolidat\w*|merge)\b"
)
_BILLING = re.compile(
    r"\$|\b(?:bill(?:ed|ing)?|invoic\w*|charge\w*|surcharge\w*|fees?|amount|itemi[sz]\w*|price|"
    r"break ?down|rates?|costs?|pricing|paying|quoted|calculated|include[sd]?|tax(?:es|ed|able)?|line items?|listed)\b"
)
_TOPICS = {
    "trip": r"\b(?:trips?|truck rolls?|dispatch fee|service call (?:charge|fee)|drive time|travel(?: time| fees?| charges?)?|mileage)\b",
    "fuel": r"\b(?:fuel|gas(?:oline)? (?:charge|fee|surcharge)|gas and (?:trip|travel))\b",
    "labor": r"\b(?:labou?r|hourly|crew rate|man[- ]?hours?|(?:tech|technician) rates?|overtime)\b",
    "misc": r"\b(?:misc(?:ellaneous)?(?:\.? parts?)?|consumables?|small supplies)\b",
    "parts": r"\b(?:parts?|hardware|materials?)\b",
    "freight": r"\b(?:freight|shipping(?: costs?| fees?| charges?| surcharge)|delivery (?:fee|charge))\b",
    "tax": r"\b(?:tax(?:es|able|ation|ed)?|non[- ]?taxable)\b",
    "discount": r"\bdiscounts?\b",
    "itemization": r"\b(?:itemi[sz]\w*|break ?down|line[- ]items?|list (?:out )?(?:the )?charges|"
                   r"explain (?:all )?(?:these|the|your) (?:fees|charges|bill|invoice|estimate)|"
                   r"what (?:was i|were we) charged for|what(?: is|'s) included (?:in|on) (?:our|your|the|this) (?:bill|invoice|estimate)|"
                   r"what (?:are|were) (?:these|the) (?:charges|fees)(?: for)?)\b",
}
_CHANGE = re.compile(
    r"\b(?:disput\w*|waiv\w*|remov\w*|reduc\w*|reverse|change|adjust|deduct|refund|take off|"
    r"take .{0,30} off|wrong|incorrect|duplicate\w*|charged twice|double (?:charg\w*|bill\w*)|"
    r"charg\w* .{0,24}twice|billed twice|overcharg\w*|too much|too high|didn't (?:use|come|agree)|never (?:came|agreed)|"
    r"not (?:approved|authorized)|shouldn't|not paying|won't pay)\b"
)
_COMBINE = re.compile(r"\b(?:combine|consolidate|merge|group|bundle|roll) (?:the |these |both |those |two |your |my |this |our )*(?:trip|travel|fuel|fees|charges|into|as)|\b(?:one|single) (?:line|charge|fee)\b")
_MONEY = re.compile(r"\$\s*([0-9][0-9,]{0,14}(?:\.\d{1,2})?)(?!\d)")
_LINE_LABELS = {
    "trip": r"trip(?: charge| fee)?|travel charge",
    "fuel": r"fuel(?: surcharge| charge| fee)?",
    "labor": r"(?:(?:single|crew|\d+)(?: tech(?:nician)?)? )?labou?r|crew|crew[-_]labor",
    "misc": r"misc(?:ellaneous)?\.?(?: parts?)?",
    "freight": r"(?:freight|shipping)(?: charge| surcharge)?",
    "discount": r"discount",
    "parts": r"parts?|materials?|hardware",
}


def _clean(text):
    return " ".join((text or "").casefold().replace("’", "'").split())


def topics(text: str) -> list[str]:
    question = _clean(text)
    if not _ASK.search(question):
        return []
    hits = [key for key, pattern in _TOPICS.items() if re.search(pattern, question)]
    billing = _BILLING.search(question)
    if "tax" in hits and not re.search(_TOPICS["tax"], re.sub(
            r"\btax (?:id|identification|number|form|certificate|payer|documents?)\b", "", question)):
        hits.remove("tax")
    if "trip" in hits and not billing and not re.search(
            r"\b(?:drive time|travel time|mileage|fuel|truck rolls?|why (?:[0-9]+|two|three|multiple) trips)\b", question):
        hits.remove("trip")
    if "freight" not in hits and "shipping" in question and re.search(
            r"\$|\b(?:charged|paying|price|cost)\b", question):
        hits.append("freight")
    if "parts" in hits:
        # Avoid treating an ETA, an order or deposit terms as a price question.
        rest = re.sub(r"\bmisc(?:ellaneous)?\.? parts?\b|\bmaterials? deposit\b|\bpart of\b", "", question)
        if re.search(r"\b(?:eta|arriv\w*|when|status|track\w*|ordered|in stock|backorder\w*)\b", rest) and not re.search(
                r"\b(?:price|cost|charged|pay|included)\b", rest):
            hits.remove("parts")
        elif not re.search(_TOPICS["parts"], rest) or not (billing or re.search(
                r"\b(?:what|which) (?:parts?|materials?|hardware) (?:were|are|did|will|do|was)\b", rest)):
            hits.remove("parts")
    if "labor" not in hits and re.search(r"\b(?:hours?|hrs?)\b(?! (?:until|before|from now|away|of operation))", question) and re.search(
            r"\b(?:billed|paid|worked|charging|charged|labou?r|invoice|estimate|how many)\b", question):
        hits.append("labor")
    if "itemization" in hits and len(hits) > 1 and not re.search(
            r"\b(?:all|entire|every|each|full|whole|itemi[zs]\w*)\b", question):
        hits.remove("itemization")
    if not hits and _MONEY.search(question) and re.search(r"\b(?:fees?|charges?|line|item|surcharge)\b|what(?: is|'s| was) (?:the )?\$", question):
        hits.append("amount")
    return hits


def _money(amount):
    return f"{'-' if amount < 0 else ''}${abs(amount):,.2f}"


def _number(raw):
    if isinstance(raw, bool):
        raise ValueError
    n = float(raw)
    if not isfinite(n) or abs(n) > 1_000_000_000:
        raise ValueError
    return n


def _category(item):
    code, kind, desc = (_clean(str(item.get(k) or "")) for k in ("code", "kind", "description"))
    heading = re.split(r"\s+[·–-]\s+", desc)[0]
    matches = {key for key, pattern in _LINE_LABELS.items()
               if any(re.fullmatch(pattern, x) for x in (code, kind, heading))}
    if matches.intersection({"misc", "freight", "discount"}):
        matches.discard("parts")
    if len(matches) > 1:
        raise ValueError
    category = next(iter(matches), "parts" if item.get("catalog_part_id") else "other")
    if category == "labor":
        crew = "crew" in code or "crew" in heading
        if crew and "single" in heading:
            raise ValueError
        name = "Crew labor" if crew else "Single-technician labor" if "single" in heading else "Labor"
        date = re.search(r"\b(\d{4}-\d{2}-\d{2})$", desc)
        if date:
            name += " on " + date[1]
    elif category == "parts":
        # Use a controlled hardware vocabulary, never vendor notes or freeform
        # descriptions, private prices, internal identifiers or message content.
        part = re.fullmatch(
            r"(?:(?:lcn|dorma|von duprin|norton|sargent|adams rite|schlage|rytan|hes|pemko|stanley) "
            r"[a-z]{0,3}[0-9]{1,5}[a-z]{0,4} )?"
            r"(?:(?:top|bottom|upper|lower|automatic|electric|continuous|door|floor|heavy duty|"
            r"overhead|concealed|mortise|hydraulic|panic) ){0,3}(?:closer(?: arm)?|pivot|"
            r"hinge|lock|strike|latch|handle|sensor|roller|sweep|operator|motor|track|"
            r"threshold|spring|guide|exit device|push bar|seal|cylinder|door|arm)s?", desc)
        name = " ".join(item["description"].split()) if part else "Parts and materials"
        name = name[0].upper() + name[1:]
    else:
        name = {"trip": "Trip charge", "fuel": "Fuel charge", "misc": "Miscellaneous parts",
                "freight": "Freight", "discount": "Discount"}.get(category, "")
    return category, name


@dataclass(frozen=True)
class _Line:
    category: str
    label: str
    qty: float
    rate: float
    total: float
    taxable: bool

    @property
    def cents(self):
        return Decimal(f"{self.total:.2f}")

    def describe(self):
        if self.total < 0:
            return f"The {self.label.lower()} line reduces the subtotal by {_money(-self.total)}."
        if self.category == "discount":
            return f"The line labeled Discount shows {_money(self.total)}."
        # Do not present rounded unit prices as exact factors.
        if self.qty * float(f"{self.rate:.2f}") != self.total or float(f"{self.qty:g}") != self.qty:
            return f"{self.label} — {_money(self.total)}."
        if self.category == "labor":
            hours = "hour" if self.qty == 1 else "hours"
            return f"{self.label} comes to {_money(self.total)} for {self.qty:g} {hours} at {_money(self.rate)} per hour."
        if self.qty == 1:
            return f"{self.label} — {_money(self.total)}."
        return f"{self.label} — {self.qty:g} at {_money(self.rate)} each, totaling {_money(self.total)}."


def _lines(doc):
    rows = doc.get("items")
    if doc.get("type") not in ("invoice", "estimate", None) or doc.get("_read_only_pdf_fallback"):
        raise ValueError
    if not isinstance(rows, list) or not rows:
        raise ValueError
    result = []
    for i, item in enumerate(rows, 1):
        if not isinstance(item, dict) or not isinstance(item.get("taxable", True), bool):
            raise ValueError
        qty, rate = _number(item.get("qty")), _number(item.get("rate"))
        if not qty or (qty < 0 and rate <= 0):
            raise ValueError
        category, label = _category(item)
        result.append(_Line(category, label or f"Line {i}", qty, rate, qty * rate, item.get("taxable", True)))
    return result


def _tax(doc, lines, asked):
    rate = _number(doc.get("tax_rate"))
    exempt = doc.get("tax_exemption")
    if not 0 <= rate <= 100 or (exempt and (rate or exempt not in ("tribal", "government"))):
        raise ValueError
    basis = [dict(total=line.total, taxable=line.taxable) for line in lines]
    _, taxable, tax, _ = document_amounts(basis, rate)
    if taxable < 0 or tax < 0:
        raise ValueError
    if exempt:
        return f"The {exempt} exemption is shown on the document, with no sales tax added."
    if not rate or not taxable:
        return "No sales tax was added."
    label = f"{rate:.3f}".rstrip("0").rstrip(".")
    summary = [f"Sales tax is {_money(tax)}, calculated at {label}% on {_money(taxable)} in taxable charges."]
    if "tax" in asked:
        names = {"labor": "Labor", "trip": "The trip charge", "fuel": "The fuel charge",
                 "parts": "Parts", "misc": "Miscellaneous parts", "freight": "Freight"}
        for key in asked:
            if key not in names:
                continue
            flags = {x.taxable for x in lines if x.category == key and x.total > 0}
            if len(flags) == 1:
                verb = "are" if key in {"parts", "misc"} else "is"
                status = "included in" if True in flags else "excluded from"
                summary.append(f"{names[key]} {verb} {status} that taxable amount.")
            elif flags:
                summary.append(f"Only some of the {key} charges are included in that taxable amount.")
    return " ".join(summary)


def _travel(lines, asked, noun, review):
    trip = [line for line in lines if line.category == "trip"]
    fuel = [line for line in lines if line.category == "fuel"]
    # A two-line explanation also answers why a separate charge appears.
    both = len(trip) == len(fuel) == 1 and all(x.qty == 1 and x.total > 0 for x in trip + fuel)
    clauses = []
    for name, group, policy in (("trip", trip, _TRIP), ("fuel", fuel, _FUEL)):
        if not group and name not in asked:
            continue
        if not group:
            clauses.append(f"I don’t see a separate {name} charge on this {noun}.")
            review.append(f"Check for a bundled or missing {name} charge.")
        elif len(group) == 1 and group[0].qty == 1 and group[0].total > 0:
            clauses.append(policy.replace("The ", f"The {_money(group[0].total)} ", 1))
        else:
            clauses.append(policy + " " + " ".join(x.describe() for x in group[:5]))
            if len(group) > 5:
                clauses.append(f"The {noun} lists {len(group)} {name} lines in all.")
            if len(group) > 1 or any(x.qty != 1 or x.total < 0 for x in group):
                review.append(f"Verify the {name} quantities against the service visits.")
    if both:
        clauses.append("Both are standard service call charges.")
        if (not review and "tax" not in asked and not any(x.total < 0 for x in lines)
                and trip[0].taxable == fuel[0].taxable and
                all(float(x.cents) == x.total for x in trip + fuel)):
            amount = trip[0].cents + fuel[0].cents
            clauses.append(f"If it’s easier for your records, we can show them as one {_money(amount)} trip charge "
                           f"without changing the {noun} total.")
    return " ".join(clauses)


def answer(doc: dict | None, text: str) -> dict:
    """Return customer-facing paragraphs separately from private office checks."""
    asked = topics(text)
    paragraphs, review = [], []
    result = dict(paragraphs=paragraphs, topics=asked, review=review)
    if not asked:
        return result
    question = _clean(text)
    if _CHANGE.search(question) or ("discount" in asked and re.search(r"\b(?:can|give|apply|offer)\b", question)):
        review.append("Review the requested change or disputed charge before replying.")
    try:
        lines = _lines(doc or {})
    except (ValueError, TypeError, OverflowError):
        review.append("Verify the source document and its line items.")
        if {"trip", "fuel"}.intersection(asked):
            paragraphs.append(" ".join([_TRIP, _FUEL, "Both are standard service call charges."]))
        paragraphs.extend(_POLICIES[key] for key in _POLICIES if key in asked)
        return result

    noun = "estimate" if doc.get("type") == "estimate" else "invoice"
    amounts = {Decimal(match.group(1).replace(",", "")) for match in _MONEY.finditer(question)}
    if "amount" in asked:
        found = [line for line in lines if line.cents in amounts]
        if len(found) != 1 or len(amounts) != 1 or found[0].category == "other":
            review.append("Identify the specific charge with the customer.")
            paragraphs.append(f"Which line on the {noun} are you asking about? The item name would help me identify it.")
            return result
        asked.append(found[0].category)
    full = "itemization" in asked
    requested = [x for x in lines if full or x.category in asked or ("parts" in asked and x.category == "misc")]
    if any(x.total < 0 or x.category == "discount" and x.rate > 0 for x in requested):
        review.append("Verify the adjustment and how it affects the charges.")
    if amounts and not full and "amount" not in asked:
        categories = set(asked)
        if categories.intersection({"trip", "fuel"}):
            categories.update({"trip", "fuel"})
        if "parts" in categories:
            categories.add("misc")
        check = [x for x in lines if x.category in categories]
        known = {n for x in check for n in (x.cents, Decimal(f"{x.rate:.2f}"))}
        for name in ("trip", "fuel"):
            expected = {v for x in check if x.category == name for v in (x.cents, Decimal(f"{x.rate:.2f}"))}
            pair = re.search(rf"\b{name}(?: charge| fee| surcharge)? (?:for |of |is |at )?{_MONEY.pattern}", question)
            if pair and Decimal(pair[1].replace(",", "")) not in expected:
                review.append(f"Check the {name} amount in the email against the document.")
        if not review and check and "tax" not in asked and not amounts.issubset(known):
            review.append("Check the amounts in the email against the listed charges.")
    if "tax" in asked and re.search(r"\b(?:exempt\w*|resale|certificate)\b", question):
        review.append("Verify the exemption documentation before making a tax change.")
    if "labor" in asked and re.search(
            r"\b(?:why (?!.*tax)|only |just |same time|how many (?:people|tech\w*|men))", question):
        review.append("Verify the billed time or crew assignment against the service report.")
    if full and any(sum(x.category == category for x in lines) > 1 for category in ("trip", "fuel")):
        review.append("Verify the separate travel charges against the service visits.")
    if len(requested) > 12:
        review.append("Check the remaining line items on the full document.")
        paragraphs.append(f"The first 12 of {len(requested)} items are shown below. The {noun} has the full list.")
        requested = requested[:12]
    if not full and {"trip", "fuel"}.intersection(asked):
        paragraphs.append(_travel(lines, asked, noun, review))
        if _COMBINE.search(question):
            review.append("Review the request to combine the lines without changing the total.")
    other = [x for x in requested if full or x.category not in ("trip", "fuel")]
    if other:
        paragraphs.append("\n".join(("• " if len(other) > 1 else "") + x.describe() for x in other))
        if "labor" in asked and any(x.label.startswith("Crew labor") for x in other):
            paragraphs.append("The hourly rate covers the entire crew.")
        if any(x.category == "misc" and x.total > 0 for x in other):
            paragraphs.append(_MISC)
        if "freight" in asked and any(x.category == "freight" and x.total > 0 for x in other):
            paragraphs.append(_POLICIES["freight"])
    for key, label in {"labor": "labor", "parts": "parts", "misc": "miscellaneous parts",
                       "discount": "discount", "freight": "freight"}.items():
        if key in asked and not any(x.category == key or (key == "parts" and x.category == "misc") for x in lines):
            paragraphs.append(f"I don’t see a separate {label} line on this {noun}.")
            review.append(f"Confirm the {label} details before replying.")
    if full or "tax" in asked:
        try:
            paragraphs.append(_tax(doc, lines, asked))
        except (TypeError, ValueError, OverflowError):
            review.append("Verify the taxable items and tax rate.")
    return result
