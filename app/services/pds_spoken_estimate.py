"""Extract an office user's spoken estimate into an unsaved, editable PDS draft."""
import re
from collections import Counter


WORDS = "zero one two three four five six seven eight nine ten eleven twelve".split()
NUMBER = r"(?:\d{1,3}(?:\.\d+)?|an?|" + "|".join(WORDS[1:]) + ")"
DURATION = re.compile(
    rf"\b(?P<count>{NUMBER})(?P<half> and (?:a |one )?half)?[ -]+"
    r"(?P<unit>hours?|hrs?|minutes?|mins?)\b(?P<extra> and (?:a |one )?half)?"
    r"|\bhalf (?:an? )?hour\b", re.I)
EMAIL = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I)
OPTIONAL = r"(?:may(?:be)?|might|possibly|perhaps|not sure|if (?:we|i|needed|necessary)|could (?:need|have to))"
ACTION = r"(?:furnish|supply|install|replace|remove|adjust|repair|service|inspect|re[- ]?secure|rekey|provide|troubleshoot|fix|retrofit)"
CUE = re.compile(
    rf"\b(?:in the field|lock[ -]?sets?|(?:customer|client)(?:'s)? name|(?:this |the )?e-?mail|{OPTIONAL})\b", re.I)
NAME = re.compile(
    r"\b(?:customer|client|company)(?:'s)?(?: name)?\s*(?:is\b|:|=|called\b)\s*"
    r"|\b(?:estimate|proposal|quote) for (?:(?:the )?(?:customer|client) )?", re.I)
SITE = re.compile(r"(?<!mail )\b(?:(?:job ?site|site|service) )?address\s*(?:(?:is|at)\b|[:,=])?\s*|\bat (?=\d)", re.I)
WORK = re.compile(rf"\b(?:{ACTION})\b(?!\s+address)|\b(?:work|scope)\s*:\s*", re.I)
MAYBE = re.compile(rf"\b{OPTIONAL}\b", re.I)
# Delimit a dictated clause even when the phone omits sentence punctuation.
BREAK = re.compile(
    rf"(?:[;!?]|(?<!\bSt)(?<!\bDr)(?<!\bRd)(?<!\bAve)(?<!\bBlvd)\.(?!\d))\s*|"
    rf"[,\s]+(?=(?:with (?:this |the )?address|(?:the |this )?(?:job ?site |site )?address\b|"
    rf"(?:and )?(?:(?:we|i) (?:need|want|have|will|might|may|don't|do not)\b|(?:to )?{ACTION}\b)|"
    rf"(?:it |this )?(?:should|will|would|could) take\b|(?:about )?{NUMBER}[ -]+(?:hours?|minutes?)\b|"
    rf"(?:labor|(?:no |the |their )?e-?mail|{OPTIONAL}|net[- ]?\d)\b))", re.I)


def number(value):
    value = value.casefold()
    return WORDS.index(value) if value in WORDS else 1 if value in {"a","an"} else float(value)


def duration(text):
    durations = list(DURATION.finditer(text))
    if not durations:
        return None
    match = durations[0]
    if re.search(rf"\b{NUMBER}\s*(?:or|to|through|[-–])\s*$", text[:match.start()], re.I):
        return None
    if len(durations) == 2:
        minutes = durations[1]
        if (match["unit"] and match["unit"].lower().startswith("h") and minutes["unit"]
                and minutes["unit"].lower().startswith("m") and number(minutes["count"]) < 60
                and text[match.end():minutes.start()].strip().lower() in {"", "and"}):
            total = number(match["count"]) + number(minutes["count"]) / 60
            return round(total, 3) if 0 < total <= 24 else None
    if len(durations) > 1:
        return None
    if not match["count"]:
        return 0.5
    value = number(match["count"]) + (0.5 if match["half"] or match["extra"] else 0)
    if match["unit"].lower().startswith("m"):
        value /= 60
    return round(value, 3) if 0 < value <= 24 else None


def is_field(text):
    return bool(CUE.search(text) or DURATION.search(text) or EMAIL.search(text))


def _clip(text):
    return BREAK.split(text, 1)[0].strip(" ,:;.!?")


def party(text):
    # Company names can include work verbs, such as "Door Service & Repair".
    text = re.split(
        rf"[.;!?]\s*|[, ]+(?=(?:no |the |their )?e-?mail\b|(?:we|i) (?:need|want|have|don't|do not)\b|"
        rf"(?:and |with )?(?:this |the )?(?:site )?address\b|(?:to |for ){ACTION}\b|net[- ]?\d)|"
        rf",\s*(?={ACTION}\b)", text, 1, flags=re.I)[0]
    return re.sub(r"[, ]+(?:(?:and )?with (?:this|the)|at|(?:and )?the|and)?$", "", text.strip(" ,."), flags=re.I)


def collect(fields, text, wait):
    """Only extract explicitly spoken facts. Unknown email and pricing can wait."""
    fields["field_draft"] = True
    name = NAME.search(text)
    site = SITE.search(text)
    work = WORK.search(text)
    email = EMAIL.findall(text)
    if len(email) == 1:
        fields["email"] = email[0]
    if name:
        end = site.start() if site and site.start() > name.end() else len(text)
        value = party(text[name.end():end])
        if value and not re.match(rf"^(?:{ACTION}|a new customer|me|this|the customer|the client)\b", value, re.I):
            fields["customer"] = value.strip(" ,.")
    elif wait == "standalone_customer" and (site or not (email or is_field(text))):
        value = party(text[:site.start()] if site else text)
        value = re.sub(r"^(?:it's|it is|for|use) ", "", value, flags=re.I)
        if value and not WORK.match(value):
            fields["customer"] = value
    if site:
        address = _clip(text[site.end():])
        if address and re.search(r"\d", address):
            fields["address"] = address
    if time := DURATION.search(text):
        hours = duration(text)
        if hours is None or MAYBE.search(text[:time.start()].split(".")[-1]):
            fields["check_hours"] = True
            fields.pop("labor_hours", None)
        else:
            fields.pop("check_hours", None)
            fields["labor_hours"] = hours
            if re.search(r"\b(?:crew|two (?:techs|technicians))\b", text, re.I):
                fields["labor_type"] = "crew"
    if uncertain := MAYBE.search(text):
        note = re.split(r"[;!?]|\.(?!\d)", text[uncertain.start():],1)[0].strip(" ,")
        if not DURATION.search(note) or WORK.search(note):
            fields["check_work"] = note[:240]
    if work and fields.get("customer"):
        start = text.casefold().find(fields["customer"].casefold())
        end = start + len(fields["customer"])
        if start >= 0 and start <= work.start() < end:
            work = WORK.search(text, end)
    if work:
        start = work.start()
        # Keep conditional work out of the priced scope, including new sentences.
        preceding = text[:start].split(".")[-1]
        if MAYBE.search(preceding) or re.search(r"\b(?:do not|don't|not to)\s*$", preceding, re.I):
            return
        scope = text[start:]
        # Preserve multiple work verbs, e.g. furnish and install / remove and replace.
        clauses = []
        for clause in BREAK.split(scope):
            clause = clause.strip(" ,.;:")
            if not clause:
                continue
            if clause.casefold() in {"and","and then","then","also","to"}:
                clauses.append(clause)
                continue
            if not WORK.match(clause):
                break
            clauses.append(clause)
        scope = " ".join(clauses)
        scope = re.sub(r"^(?:scope|work)\s*:\s*", "", scope, flags=re.I)
        scope = re.split(r"\s+at (?=\d)|\s+(?:for )?(?:the )?(?:customer|client)(?:'s)?(?: name)? is\b",scope,1,flags=re.I)[0]
        if scope and not EMAIL.search(scope):
            fields["scope"] = scope.rstrip(" ,.")
    elif wait == "standalone_scope" and not (email or name or site or is_field(text)):
        fields["scope"] = text.strip(" .")


def rank(request, groups):
    """Use prior document frequency solely to order choices, never to authorize one."""
    store = getattr(request.app.state, "documents_store", None)
    if not store or not any(len(group["options"]) > 1 for group in groups):
        return
    counts = Counter()
    for document in store.list_indexed_documents():
        if document.get("type") in {"estimate", "invoice"} and not document.get("voided"):
            counts.update({str(row["catalog_part_id"]) for row in document.get("items") or []
                           if isinstance(row, dict) and row.get("catalog_part_id")})
    for group in groups:
        group["options"].sort(key=lambda part: -counts[part["id"]])


def offer(response):
    card = response["standalone_estimate"]
    if not card.get("field_draft"):
        return
    groups = response["estimate_review"]["parts"]
    if len(groups) == 1 and not groups[0].get("chosen") and groups[0]["options"]:
        response["task_choices"] = [
            {"text":f"Use estimate option {i}", "label":f"Use {option['code']}"}
            for i, option in enumerate(groups[0]["options"][:4], 1)]
        response["task_choices"].append({"text":"Skip estimate parts","label":"Choose in editor"})


def followup(message, previous):
    card = dict(previous["standalone_estimate"])
    text = re.sub(r"^(?:actually|okay|ok|please)[ ,]+", "", message.strip(" .!?"), flags=re.I)
    if EMAIL.fullmatch(text) or re.fullmatch(
            rf"(?:(?:add|set|use|change) )?(?:(?:their|his|her|the|customer's|customer) )?e-?mail(?: address)?(?: is| to|:)?\s+{EMAIL.pattern}",
            text, re.I):
        card.update(email=EMAIL.search(text)[0], field_draft=True)
        return card
    if DURATION.search(text) and re.fullmatch(
            rf"(?:(?:make (?:that|it)|allow|change (?:the )?labor to|labor(?: is|:)?|"
            rf"(?:it |this )?(?:should|will|would) take(?: (?:me|us))?) )?(?:about |around )?"
            rf"(?:{DURATION.pattern})(?: (?:of )?(?:labor|crew labor|instead))?(?:[,. ]+(?:and )?{OPTIONAL} .+)?",
            text, re.I):
        hours = duration(text)
        if hours:
            card.update(labor_hours=hours, field_draft=True)
            card.pop("check_hours", None)
            if "crew" in text.lower():
                card["labor_type"] = "crew"
            if note := MAYBE.search(text):
                card["check_work"] = text[note.start():][:240]
            return card
    if MAYBE.match(text) and not DURATION.search(text):
        card.update(field_draft=True,check_work=text[:240])
        return card
    if not card.get("field_draft"):
        return
    groups = previous["estimate_review"]["parts"]
    # Correct a quantity only when the named item and its count occur once.
    quantity = re.fullmatch(rf"(?:make (?:it|that)|change (?:that|it) to) ({NUMBER}) (.+?)(?: instead)?",text,re.I)
    if quantity and len(groups) == 1:
        count = number(quantity[1])
        item = re.sub(r"\block[ -]sets?\b","lockset",quantity[2].lower()).rstrip("s")
        scope = re.sub(r"\block[ -]sets?\b","lockset",card["scope"],flags=re.I)
        pattern = rf"\b{NUMBER} (?:new )?(?:[a-z-]+ ){{0,3}}{re.escape(item)}s?\b"
        found = list(re.finditer(pattern,scope,re.I))
        if count == int(count) and count > 0 and len(found)==1:
            hit = found[0]
            name = hit[0].split(" ",1)[1].rstrip("s")
            card["scope"] = scope[:hit.start()] + str(int(count)) + " " + name + ("s" if count>1 else "") + scope[hit.end():]
            return card
    if re.fullmatch(r"skip estimate parts|skip (?:the )?part(?:s)?|no(?:,? (?:neither|skip it|that's not it))?", text, re.I):
        card.pop("selected_part", None)
        card["skip_parts"] = True
        return card
    if len(groups) != 1:
        return
    options = groups[0]["options"]
    pick = re.fullmatch(r"(?:use )?(?:estimate )?option ([1-8])", text, re.I)
    ordinal = re.fullmatch(r"(?:use )?(?:the )?(first|second|third|fourth)(?: one)?", text, re.I)
    yes = re.fullmatch(r"(?:(?:yes|yeah|yep)[, ]*)?(?:that's (?:the one|it)|that one|use (?:that|it|that one))|yes|yeah|yep", text, re.I)
    by_code = [i for i,p in enumerate(options)
               if text.casefold() in {p["code"].casefold(), "use "+p["code"].casefold()}]
    if len(by_code) == 1:
        index = by_code[0]
    elif pick:
        index = int(pick[1])-1
    elif ordinal:
        index = ("first","second","third","fourth").index(ordinal[1].lower())
    elif yes and len(options) == 1:
        index = 0
    elif yes:
        return card  # Re-present ambiguous choices.
    else:
        return
    if index < len(options):
        card["selected_part"] = options[index]
        card.pop("skip_parts",None)
    return card
