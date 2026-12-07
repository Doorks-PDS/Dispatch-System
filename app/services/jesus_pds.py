"""Handle old PDS handoff messages without opening or changing a PDS session."""
import re
from fastapi import HTTPException


def relay(request, payload):
    text=payload.message.strip()
    if not re.match(r"^(?:(?:ask Moses|PDS)\s*:|(?:approve|cancel) PDS [a-f0-9]{12}$)",text,re.I):
        return None
    if request.session.get("active_platform")!="sdc":
        raise HTTPException(403,"Use the current workspace assistant.")
    return {"workspace":"sdc","answer":"Open PDS and ask Moses there. This conversation stays in SDC.",
            "read_only":True,"matches":[],"navigation":[]}

def legacy_handoff(row):
    question=str(row.get("question") or "").strip()
    answer=str(row.get("answer") or "")
    return bool(re.match(r"^(?:(?:ask Moses|PDS)\s*:|(?:approve|cancel) PDS [a-f0-9]{12}$)",question,re.I)
                or answer.startswith(("PDS Open Work ·","PDS register:")))
