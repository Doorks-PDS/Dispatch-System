"""Workspace-specific policy for editable drafts. Never authorizes sending or booking."""
from pydantic import BaseModel, ConfigDict, Field
from app.services import workspace_revisions as revisions

SECTION = "draft-preferences"


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    lead_days: int = Field(default=3, ge=1, le=14)
    prefers_mornings: bool = True
    adapt_style: bool = True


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


def propose(req, platform, message, history):
    """An edit is an editable preview only. The last turn can refine that preview."""
    import re
    words = "one two three four five six seven eight nine ten eleven twelve thirteen fourteen".split()
    labels = {"lead_days": "Scheduling lead time", "prefers_mornings": "Prefer mornings", "adapt_style": "Use office reply style"}
    s = " ".join(message.casefold().split()).strip(" .!?")
    s = re.sub(r"\b(" + "|".join(words) + r")\b", lambda m:str(words.index(m[0])+1), s)
    s = re.sub(r"\b(?:a|1) week\b", "7 days", s)
    s = re.sub(r"\b2 weeks\b", "14 days", s)
    last = history[-1] if history and history[-1].get("role") == "assistant" else {}
    previous = last.get("content","")
    follow = previous.startswith("Review the draft preferences for "+platform.upper()+". ") and re.fullmatch(
        r"(?:actually[, ]+)?(?:(?:make (?:that|it)|use|change (?:that|it) to) )?(\d{1,2})(?: days?)?(?: instead)?",s)
    lead = re.search(r"\b(?:(?:scheduling|booking|schedule|reply|appointment) (?:lead (?:time|days)|notice)|lead time (?:for|on) (?:scheduling|appointments)|(?:scheduling|appointment|booking) (?:reply|window|draft)s?)\b",s)
    mornings = re.search(r"\b(?:prefer(?:ring)? (?:the )?mornings?|morning preference|morning (?:slots|windows|preference)|mornings? first)\b",s)
    style = re.search(r"\b(?:(?:learned|office|saved|our) (?:reply |writing |email )?style|reply examples for drafts)\b",s)
    search = re.fullmatch(r"(?:please )?(?:open|show|find|search|review|edit)(?: me)? (?:the )?(?:draft|reply|scheduling reply|assistant draft|email draft) (?:settings|preferences|defaults)",s)
    if not search and re.search(r"\b(?:customer|client|job|technician|invoice|order|tomorrow|today|cancel|instead of)\b",s):
        return
    if not (lead or mornings or style or search or follow):
        return
    if not follow and not search and mornings and not lead and not re.search(r"\b(?:prefer mornings|settings|replies|drafts|preference|default|disable|enable|turn)\b",s):
        return
    if not follow and not search and not (re.search(r"\b(?:set|change|show|open|find|prefer|use|enable|disable|turn|make|stop|start|what|allow)\b",s) and len(s)<200):
        return
    current = read(req)
    old = current["values"]
    values = old.copy()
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
    def display(k,v):
        if k == "lead_days":
            return str(v)+(" day" if v==1 else " days")
        return "On" if v else "Off"
    lines = [label+" · "+display(k,old[k])+(" → "+display(k,values[k]) if values[k]!=old[k] else "") for k,label in labels.items()]
    title = "Review the draft preferences for "+platform.upper()+". "
    if invalid:
        title += "Choose a scheduling lead time from 1 to 14 days."
    elif lead or follow:
        title += "Scheduling lead time is "+display("lead_days",values["lead_days"])+" in this preview."
    else:
        title += "Save any changes in the editor."
    return dict(workspace=platform, read_only=True, answer=title,
                editor_preview=lines, navigation=[dict(target="office_preferences", label="Review draft preferences",
                proposal={"revision":current["revision"],"values":values})])
