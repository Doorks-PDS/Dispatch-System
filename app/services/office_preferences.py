"""Workspace-specific policy for editable drafts. Never authorizes sending or booking."""
import re
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from app.services import workspace_revisions as revisions

SECTION = "draft-preferences"


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    lead_days: int = Field(default=3, ge=1, le=14)
    prefers_mornings: bool = True
    adapt_style: bool = True
    ask_availability: bool = False
    greeting: Literal["auto", "Hello", "Hi", "Hey"] = "auto"
    closing: Literal["auto", "Thank you", "Thanks"] = "auto"
    request_phrase: Literal["auto", "Could you", "Can you"] = "auto"


DEFAULTS = Preferences().model_dump()


def read(req):
    version, values = revisions.current(req, SECTION, DEFAULTS)
    return dict(revision=version, values=Preferences(**values).model_dump())


def scheduling(req, platform):
    try:
        if platform in {"pds","sdc"} and req.session.get("active_platform") == platform and getattr(req.app.state, "data_dir", None):
            return read(req)["values"]
    except (AttributeError, AssertionError):
        pass  # Offline preparation has no active workspace.
    return DEFAULTS.copy()


def adapt_style(req, platform):
    return scheduling(req, platform)["adapt_style"]


def draft_wording(req, platform, body):
    """Apply office choices after learned style, before the company signature."""
    if not body or not body.strip():
        return body
    values = scheduling(req, platform)
    greeting, closing, phrase = (values.get(key, "auto") for key in ("greeting", "closing", "request_phrase"))
    if greeting != "auto":
        opener = r"^(?:Hi|Hey|Hello|Good morning|Good afternoon)\b"
        if re.match(opener, body, re.I):
            body = re.sub(opener, greeting, body, count=1, flags=re.I)
        else:
            body = greeting + ",\n\n" + body
    if phrase != "auto":
        body = re.sub(r"(?<!\w)(?:Could|Can) you(?= (?:send|confirm|provide|share|let us know|tell us|give us)\b)",
                      phrase, body)
    if closing != "auto":
        end = r"(?im)^(?:Thanks|Thank you|Best|Regards)[!,]?[\t ]*\Z"
        if re.search(end, body.rstrip()):
            body = re.sub(end, closing + ",", body.rstrip())
        else:
            body = body.rstrip() + "\n\n" + closing + ","
    return body


LABELS = {"lead_days": "Scheduling lead time", "prefers_mornings": "Prefer mornings",
          "ask_availability": "Ask for availability first", "adapt_style": "Use office reply style",
          "greeting": "Greeting", "closing": "Sign-off", "request_phrase": "Request wording"}
CHOICES = {"greeting": ("Hello", "Hi", "Hey"), "closing": ("Thank you", "Thanks"),
           "request_phrase": ("Could you", "Can you")}
CHOICE_KEY = {"greeting": r"greeting|salutation", "closing": r"closing|sign[ -]?off",
              "request_phrase": r"request (?:wording|phrase)"}


def preference_action(platform, title, lines, proposal):
    return dict(workspace=platform, read_only=True, answer=title, editor_preview=lines,
                navigation=[dict(target="office_preferences", label="Review draft preferences", proposal=proposal)])


def display(key, value):
    if key == "lead_days":
        return str(value)+(" day" if value == 1 else " days")
    if key in CHOICES:
        return "Automatic" if value == "auto" else value
    return "On" if value else "Off"


def preview_choice(text, key):
    options = {choice.casefold(): choice for choice in CHOICES[key]}
    options.update({"automatic": "auto", "auto": "auto", "default": "auto"})
    choices = "|".join(options)
    target = r"(?:(?:our|the|my|default|reply|draft|email) )*(?:" + CHOICE_KEY[key] + r")"
    match = re.fullmatch(r"(?:please )?(?:change|set|make|use) " + target +
                         r" (?:(?:to|as) )?(" + choices + r")(?: instead)?", text)
    if not match:
        match = re.fullmatch(r"(?:please )?use (" + choices + r") (?:as|for) " + target, text)
    return options.get(match[1]) if match else None


def wording_changes(request, previous, title):
    """Accept a complete list of supported changes, without guessing about other clauses."""
    if len(request) > 200:
        return {}
    changes = {}
    clauses = re.split(r"\s+and\s+|,\s*(?:and\s+)?", request)
    if request.startswith("actually,"):
        clauses = [request]
    for index, clause in enumerate(clauses):
        for key in CHOICES:
            action = clause
            if not index and previous.startswith(title + LABELS[key] + " is "):
                action = re.sub(r"^(?:actually[, ]+)?(?:make (?:that|it)|use|change (?:that|it) to) ",
                                "set " + LABELS[key].lower() + " to ", clause)
            value = preview_choice(action, key)
            if index and not value:
                value = preview_choice("set " + clause, key)
            if value:
                if key in changes:
                    return {}
                changes[key] = value
                break
        else:
            return {}
    return changes


def propose(req, platform, message, history):
    """An edit is an editable preview only. The last turn can refine that preview."""
    if (platform not in {"pds", "sdc"} or platform != req.session.get("active_platform")
            or getattr(req.state, "auth_role", None) != "office_admin" or not getattr(req.state, "auth_user", None)):
        return
    words = "one two three four five six seven eight nine ten eleven twelve thirteen fourteen".split()
    s = " ".join(message.casefold().split()).strip(" .!?")
    s = re.sub(r'["“”]', "", s)
    s = re.sub(r"\b(" + "|".join(words) + r")\b", lambda m:str(words.index(m[0])+1), s)
    s = re.sub(r"\b(?:a|1) week\b", "7 days", s)
    s = re.sub(r"\b2 weeks\b", "14 days", s)
    last = history[-1] if history and history[-1].get("role") == "assistant" else {}
    previous = last.get("content","")
    title = "Review the draft preferences for "+platform.upper()+". "
    restore = re.fullmatch(r"(?:please )?(?:undo|restore|revert|reset)(?: the)? (?:draft|reply) (?:preferences|settings)(?: to (?:revision|version) #?(\d{1,8})| to defaults)?", s)
    if restore:
        current = read(req)
        target = int(restore[1]) if restore[1] else (0 if s.endswith('defaults') or 'reset' in s else max(0, current["revision"]-1))
        if target >= current["revision"]:
            return preference_action(platform, title + "Choose a previous version in Version history & restore.",
                                     [], {"revision":current["revision"]})
        restored = Preferences(**revisions.at(req, SECTION, target, DEFAULTS)).model_dump()
        return preference_action(platform, title + f"Review version {target} before restoring it. Nothing has changed.",
                                 [label+" · "+display(key,restored[key]) for key,label in LABELS.items()],
                                 {"revision":current["revision"], "restore":target})
    follow = previous.startswith(title + "Scheduling lead time") and re.fullmatch(
        r"(?:actually[, ]+)?(?:(?:make (?:that|it)|use|change (?:that|it) to) )?(\d{1,2})(?: days?)?(?: instead)?",s)
    picks = wording_changes(s, previous, title)
    availability = re.fullmatch(r"(?:please )?(?:(?:turn (?:on|off)|enable|disable|stop|start) )?(?:ask(?:ing)? (?:the )?(?:customer )?for (?:their )?(?:availability|preferred (?:dates|windows|times)) first|customer[ -]first (?:scheduling|availability))(?: (?:in |for )?(?:scheduling )?(?:drafts|replies))?(?: on| off)?", s)
    wording = re.fullmatch(r"(?:show|open|edit|change|review|how (?:do|can) i change)(?: me)? (?:the |our )?(?:draft |reply |email )?(?:greeting|sign[ -]?off|closing|request wording|customer availability)(?: settings)?",s)
    lead = re.search(r"\b(?:(?:scheduling|booking|schedule|reply|appointment) (?:lead (?:time|days)|notice)|lead time (?:for|on) (?:scheduling|appointments)|(?:scheduling|appointment|booking) (?:reply|window|draft)s?)\b",s)
    mornings = re.search(r"\b(?:prefer(?:ring)? (?:the )?mornings?|morning preference|morning (?:slots|windows|preference)|mornings? first)\b",s)
    style = re.search(r"\b(?:(?:learned|office|saved|our) (?:reply |writing |email )?style|reply examples for drafts)\b",s)
    search = re.fullmatch(r"(?:please )?(?:open|show|find|search|review|edit)(?: me)? (?:the )?(?:draft|reply|scheduling reply|assistant draft|email draft) (?:settings|preferences|defaults)",s)
    if not (search or availability or wording) and re.search(r"\b(?:customer|client|job|technician|invoice|order|tomorrow|today|cancel|instead of)\b",s):
        return
    if not (lead or mornings or style or search or follow or picks or availability or wording):
        return
    if not follow and not search and mornings and not lead and not re.search(r"\b(?:prefer mornings|settings|replies|drafts|preference|default|disable|enable|turn)\b",s):
        return
    if not (follow or search or availability or wording) and not (re.search(r"\b(?:set|change|show|open|find|prefer|use|enable|disable|turn|make|stop|start|what|allow)\b",s) and len(s)<200):
        return
    current = read(req)
    old = current["values"]
    values = old.copy()
    values.update(picks)
    if availability:
        values["ask_availability"] = not bool(re.search(r"\b(?:stop|disable|off)\b", s))
    if follow and "lead time" in previous.lower():
        values["lead_days"] = int(follow[1])
    elif lead and re.search(r"\b(?:set|change|make|use|allow)\b",s):
        numbers = re.findall(r"(?<![.\w-])\d{1,3}(?![.\w])",s)
        if len(numbers)==1 and not re.search(r"\b(?:hours?|weeks?|months?|minutes?|don't|not)\b",s):
            values["lead_days"] = int(numbers[0])
    for key,match in [("prefers_mornings",mornings),("adapt_style",style)]:
        if match:
            segment = next((piece for piece in re.split(r"\s+(?:and|but)\s+|,\s*",s) if match[0] in piece),s)
            if re.search(r"\b(?:disable|off|stop|don't|do not)\b",segment):
                values[key] = False
            elif re.search(r"\b(?:enable|on|prefer|use|start)\b",segment):
                values[key] = True
    invalid = not 1 <= values["lead_days"] <= 14
    if invalid:
        values = old.copy()
    lines = [label+" · "+display(k,old[k])+(" → "+display(k,values[k]) if values[k]!=old[k] else "") for k,label in LABELS.items()]
    if invalid:
        title += "Choose a scheduling lead time from 1 to 14 days."
    elif len(picks) > 1:
        title += "Review your wording choices together before saving."
    elif picks:
        key = next(iter(picks))
        title += LABELS[key]+" is "+display(key,values[key])+" in this preview. Save to apply to future drafts."
    elif availability:
        title += ("Ask for preferred times before suggesting a window." if values["ask_availability"]
                  else "Suggest a window using your lead time and morning preference.")+" No visits will be booked."
    elif lead or follow:
        title += "Scheduling lead time is "+display("lead_days",values["lead_days"])+" in this preview."
    else:
        title += "Save any changes in the editor."
    # Keep older editors compatible. Only include new options when they carry
    # a non-default value or the administrator explicitly reset one.
    changes = {k:v for k,v in values.items() if k in ("lead_days","adapt_style","prefers_mornings")
               or v != DEFAULTS[k] or v != old[k]}
    return preference_action(platform, title, lines, {"revision":current["revision"], "values":changes})
