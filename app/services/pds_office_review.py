"""Read-only Moses shortcuts to the same live records as the office screens."""
import re
from collections import Counter
from fastapi import HTTPException


def words(value):
    return re.findall(r"[a-z0-9]+", str(value or "").casefold())


def door_answer(request, message, upload):
    from app.routers.pds_scheduling import _identity
    _, role = _identity(request)
    if re.search(r"\b(?:compile|refresh|sync|rebuild)\b", message, re.I):
        if role not in ("office_admin", "office"):
            raise HTTPException(403, "PDS office sign-in required to refresh opening histories.")
        compiler = request.app.state.door_compiler
        compiler.wake.set()
        report = compiler.status()
        summary = (f' The last check linked {report["linked"]} sources and left {report["review_count"]} for review.'
                   if report["updated"] else "")
        return dict(answer="I queued a check of current PDS jobs and field forms."+summary,
                    navigation=[dict(target="door_records",label="Open Door Records")])
    intake = re.search(r"\b(?:create|new|add|draft|record this|document this|upload|fill out|fill in)\b",message,re.I)
    if intake or upload:
        return dict(answer="I can prepare the opening from your notes or a photo. Review the fields and choose Save Door Record when ready.",
                    upload_prompt=not bool(upload), upload_message=message,
                    navigation=[dict(target="door_records",label="Review opening draft",intake=True,source=message)])
    from app.services.pds_door_compilation import LOCATION_WORDS, STREET_WORDS
    def normalize(token):
        return STREET_WORDS.get(token, LOCATION_WORDS.get(token, token))
    stop=set("did done work entrances entrance entry who when what was is has can you please find show me look up the for of at in on do have all our saved door doors opening openings record records history service last serviced tell about with and".split())
    query=[normalize(w) for w in words(message) if w not in stop]
    rows=request.app.state.door_logs_store.load()
    selected=[]
    for r in rows:
        text=" ".join(str(r.get(k) or "") for k in ("customer","address","door_location","door_id","door_type","serial_number","model","manufacturer","job_number","notes","project"))
        text+=" "+" ".join(str(entry.get(k) or "") for entry in r.get("history",[]) for k in ("job_number","date","summary","technician","recommendations"))
        normalized = set(normalize(w) for w in words(text))
        if all(w in normalized for w in query):
            selected.append(r)
    answer=f"{len(selected)} matching opening"+("" if len(selected)==1 else "s")+"."
    for r in selected[:6]:
        history=sorted(r.get("history") or [],key=lambda h:h.get("date") or "",reverse=True)
        line=" · ".join(filter(None,[r.get("customer"),r.get("door_location") or r.get("door_id"),r.get("address")]))
        if history:
            last=history[0]
            line+=" — "+" · ".join(filter(None,[last.get("date"),last.get("technician"),str(last.get("summary") or last.get("recommendations") or "")[:180]]))
        answer+="\n"+line
    return dict(answer=answer,navigation=[dict(target="door_records",label="Open Door Records",query=" ".join(query))])


def answer(request, message, upload):
    if re.search(r"\b(?:door records?|opening records?|door history|service history (?:of|for) (?:the |this )?(?:door|opening))\b",message,re.I):
        return door_answer(request,message,upload)
    if upload:
        return None
    if re.search(r"\b(?:team to.?dos|pending team|who.{0,36}(?:missing|owes|still needs|behind on)|(?:missing|overdue) (?:time ?cards?|completion forms?|recommendation forms?))\b",message,re.I):
        from app.routers.pds_personal_paperwork import team
        data=team(request)
        kinds=[k for k in ("timecard","completion","recommendation","estimate","invoice") if k in message.lower().replace("time card","timecard")]
        result=[]
        for g in data["groups"]:
            counts=Counter(t.get("form_kind") or t["kind"] for t in g["tasks"])
            labels=[f"{n} {k}" for k,n in counts.items() if not kinds or k in kinds]
            if labels:
                result.append(g["name"]+" · "+", ".join(labels))
        return dict(answer="Pending team paperwork and office work as of "+data["date"]+".\n"+("\n".join(result) or "No assigned items match.")+
                    (f"\nShared office queue: {len(data['shared'])}." if data["shared"] and not kinds else ""),
                    navigation=[dict(target="employee_activity",label="Open Employee Activity")])
    if re.search(r"\bstatement (?:transactions?|charges?|receipts?)\b",message,re.I) and re.search(r"\b(?:missing|unmatched|unlinked|need|without|linked|matched)\b",message,re.I):
        from app.routers.accounting import paths, read, require_office
        require_office(request)
        missing=bool(re.search(r"\b(?:missing|unmatched|unlinked|need|without)\b",message,re.I))
        rows=[t for s in read(paths(request),"statements") if not s.get("deleted_at") for t in s.get("transactions",[])
              if not t.get("exclude_from_expenses") and t.get("category") not in {"Card Payment / Transfer","Refund / Credit","Personal / Nonbusiness"}
              and t.get("amount",0)>0 and bool(t.get("matched_receipt_id")) != missing]
        lines=[f"{r.get('date','')} · {r.get('vendor') or 'Vendor unknown'} · \u0024{r['amount']:.2f}" for r in rows[:8]]
        return dict(answer=f"{len(rows)} saved statement charges "+("without a linked receipt." if missing else "with a linked receipt.")+
                    ("\n"+"\n".join(lines) if lines else ""),navigation=[dict(target="statements",label="Review statements")])
    return None
