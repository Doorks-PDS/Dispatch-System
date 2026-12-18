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


def workflow_help(message, role):
    """Answer questions about using a form before interpreting its nouns as a work order."""
    text = " ".join(message.lower().replace("’", "'").split()).strip(" .?!")
    text = re.sub(r"^(?:(?:hey moses|moses|um|uh|hey|so|okay|quick question|please)[, ]+)+", "", text)
    text = re.sub(r"^(?:(?:can|could) you (?:please )?(?:tell me|explain|remind me)|do you know|i was wondering) ", "", text)
    reminder_help = text.startswith("why ") and "reminder" in text and re.search(r"\b(?:invoice|payment|past.due|overdue)\b", text)
    if not reminder_help and not re.match(r"^(?:how|where|when|who|what|can i|can we|could i|could we|do i|do we|does|is there|walk me through|explain)\b", text):
        return None
    # A question about a particular document or customer needs its actual record.
    if re.search(r"\b(?:JS\d+|RE\d+|PO-?\d+|\d{4}-\d+|did|was|were|has been|this customer's)\b", text, re.I):
        return None
    office = role in {"office", "office_admin"}
    target, label = "", ""
    if re.search(r"\b(?:invoice|payment|past.due|overdue)\b", text) and "reminder" in text:
        if re.search(r"\b(?:who|copied|copies|cc|cc'd|recipient)\b", text):
            from app.services.pds_mail_routing import REMINDER_COPIES
            answer = "Automatic reminders go to the invoice recipients. Doorks copies " + " and ".join(REMINDER_COPIES) + "."
        elif re.search(r"\b(?:fail(?:ed|ing|ure)?|weren't|isn't|aren't|not|missing|hold|stuck|haven't)\b", text):
            answer = ("In Accounts Receivable, check the reminder status on the invoice. Confirm both the office "
                      "and customer switches are on, then check the last Web Connector sync. If delivery is uncertain, "
                      "review Details & history before trying again.")
        elif re.search(r"\b(?:disable|stop|pause|enable|turn|off|opt out)\b", text):
            answer = ("In Accounts Receivable, find the invoice ticket. "
                      "You can pause that invoice or change reminders for the whole customer.")
        elif re.search(r"\b(?:when|time|often|automatic|automatically|work|schedule|sent)\b", text):
            answer = ("Automatic invoice reminders start at 7:00 AM Pacific and recheck every 15 minutes until 5 PM. "
                      "The customer must be opted in and QuickBooks must show an unpaid balance verified within 24 hours. See Accounts Receivable for holds.")
        else:
            return None
        if office:
            target, label = "accounts_receivable", "Open Accounts Receivable"
    elif re.search(r"\breceipts?\b", text) and re.search(r"\b(?:split|charges?|items?|categor\w*|break down|breakdown|allocate)\b", text):
        answer = ("In Receipt Upload, choose the overall expense category. Tap Moses to read the receipt, "
                  "then review each charge and change its category if needed. Any remaining amount stays "
                  "in the overall category. The office authorizes the receipt before it counts as spending.")
        target, label = "receipt_upload", "Open Receipt Upload"
    elif re.search(r"\b(?:invoice|estimate|proposal|purchase order|po)\b", text) and re.search(
        r"\b(?:without (?:a |an |any )?(?:job|ticket)|need (?:a |an )?(?:job|ticket)|standalone|no job ticket)\b", text
    ):
        purchase = bool(re.search(r"\b(?:purchase order|po)\b", text))
        answer = ("A job ticket is optional. To start a purchase order, give Moses the supplier and items."
                  if purchase else "A job ticket is optional. To start a draft, give Moses the customer and the work to include.")
    elif re.search(r"\b(?:job|ticket|visit)s?\b", text) and re.search(r"\b(?:move|reschedule)\b", text) and re.match(
        r"^(?:how (?:can|do|would|should) (?:i|we)|how to|walk me through|explain how)", text
    ):
        answer = ("Give Moses the customer or job number, the current visit date and its new date. "
                  "Moses shows the proposed move for confirmation. You can also open the visit on the calendar.")
        target, label = "calendar", "Open Calendar"
    elif re.match(r"^where (?:do|can|should) (?:i|we) ", text) and re.search(r"\b(?:unpaid|outstanding|overdue) invoices?\b", text):
        answer = "The Accounts Receivable page in Accounting Hub shows unpaid linked invoices, balances and due dates."
        if office:
            target, label = "accounts_receivable", "Open Accounts Receivable"
    elif re.search(r"\b(?:time ?cards?|completion forms?|recommendation forms?|takeoffs?)\b", text) and (
        re.search(r"\bmoses\b", text) or re.match(r"(?:how (?:can|do|should) i|where (?:can|do) i) (?:fill|dictate|record)", text)
    ):
        if re.search(r"\btime ?cards?\b", text):
            target, label = "time_card", "Open Time Card"
            answer = "Open Time Card and tap Moses. Say your start, finish and lunch times, tap Fill times, then check the entries and save."
        elif "takeoff" in text:
            answer = "Open Takeoffs and tap Moses. Enter the measurements or attach the drawing, then review the proposed fields and save."
        else:
            answer = ("Open the form for the visit in your To-Do List. Tap Moses and describe the door, "
                      "time on site, work, parts and recommendations. Review the entries before saving.")
    else:
        return None
    return dict(answer=answer, navigation=[dict(target=target, label=label)] if target else [])


def answer(request, message, upload):
    help_reply = workflow_help(message, request.state.auth_role) if not upload else None
    if help_reply:
        return help_reply
    if re.search(r"\b(?:door records?|opening records?|door history|service history (?:of|for) (?:the |this )?(?:door|opening))\b",message,re.I):
        return door_answer(request,message,upload)
    if upload:
        return None
    team_tasks = (re.search(r"\b(?:to[ -]?dos?(?: list)?|tasks?)\b",message,re.I) and
                  re.search(r"\b(?:all (?:the )?(?:employees|staff|techs)|every(?:one|body)|the team|team members)\b",message,re.I)
                  and re.search(r"^(?:what|which|show|list|who|can you (?:show|list))\b",message,re.I))
    if team_tasks or re.search(r"\b(?:team to.?dos|pending team|who.{0,36}(?:missing|owes|still needs|behind on)|(?:missing|overdue) (?:time ?cards?|completion forms?|recommendation forms?))\b",message,re.I):
        from app.routers.pds_personal_paperwork import team
        data=team(request)
        kinds=[k for k in ("timecard","completion","recommendation","estimate","invoice") if k in message.lower().replace("time card","timecard")]
        result=[]
        for g in data["groups"]:
            counts=Counter(t.get("form_kind") or t["kind"] for t in g["tasks"])
            labels=[f"{n} {k}" for k,n in counts.items() if not kinds or k in kinds]
            if labels:
                result.append(g["name"]+" · "+", ".join(labels))
        groups = [*data["groups"], {"name":"Needs an owner","tasks":data["shared"]}]
        sections = []
        for group in groups:
            items = []
            for task in group["tasks"]:
                kind = task.get("form_kind") or task.get("kind") or "task"
                if kinds and kind not in kinds:
                    continue
                parts = [kind.replace("_"," ").capitalize(), task.get("customer") or task.get("title"),
                         ("#"+str(task["number"])) if task.get("number") else "",task.get("date")]
                items.append(" · ".join(str(value) for value in parts if value))
            if items:
                sections.append({"title":group["name"],"items":items})
        count=sum(len(section["items"]) for section in sections)
        return dict(answer="Pending team paperwork and office work as of "+data["date"]+".\n"+("\n".join(result) or "No assigned items match.")+
                    (f"\nShared office queue: {len(data['shared'])}." if data["shared"] and not kinds else ""),
                    display_answer=f"{count} pending team to-do{'s' if count!=1 else ''} as of {data['date']}.",
                    board_groups=sections, navigation=[dict(target="employee_activity",label="Open Employee Activity")])
    if re.search(r"\bstatement (?:transactions?|charges?|receipts?)\b",message,re.I) and re.search(r"\b(?:missing|unmatched|unlinked|need|without|linked|matched)\b",message,re.I):
        from app.routers.accounting import paths, read, require_office
        require_office(request)
        missing=bool(re.search(r"\b(?:missing|unmatched|unlinked|need|without)\b",message,re.I))
        rows=[t for s in read(paths(request),"statements") if not s.get("deleted_at") for t in s.get("transactions",[])
              if not t.get("exclude_from_expenses") and t.get("expense_scope") != "personal" and t.get("category") not in {"Card Payment / Transfer","Refund / Credit","Personal / Nonbusiness"}
              and t.get("amount",0)>0 and bool(t.get("matched_receipt_id")) != missing]
        lines=[f"{r.get('date','')} · {r.get('vendor') or 'Vendor unknown'} · \u0024{r['amount']:.2f}" for r in rows[:8]]
        return dict(answer=f"{len(rows)} saved statement charges "+("without a linked receipt." if missing else "with a linked receipt.")+
                    ("\n"+"\n".join(lines) if lines else ""),navigation=[dict(target="statements",label="Review statements")])
    return None
