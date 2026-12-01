"""Employee-only daily itineraries from the published PDS schedule."""
import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

from fastapi import HTTPException

from app.routers.pds_scheduling import _people
from app.services import moses_email_transport, pds_sms_consent
from app.services.moses_delivery import _email
from app.services.pds_visit_slot import scheduled_visits, visit_slot


def guard(request):
    if not getattr(request.state, "auth_user", None) or request.session.get("active_platform") != "pds" or request.state.auth_role not in {"office_admin", "office"}:
        raise HTTPException(403, "PDS office access required")


def database(request):
    folder = Path(request.app.state.data_dir) / "pds_schedule_notifications"
    folder.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(folder / "crew.sqlite3", timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS reminders (
        id INTEGER PRIMARY KEY, day TEXT, person TEXT, channel TEXT, signature TEXT,
        status TEXT, provider_id TEXT, actor TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    db.execute("CREATE INDEX IF NOT EXISTS crew_recipient ON reminders(day, person, channel, id)")
    return db


def contacts(request):
    employees = {str(r["id"]): r for r in request.app.state.employees_store.list() if r.get("id")}
    users = {str(r["id"]): r for r in request.app.state.users_store.list_users() if r.get("id")}
    out = {}
    for person in _people(request):
        emp = employees.get(person["id"], {})
        user = users.get(person["login_user_id"], {})
        try:
            phone = pds_sms_consent.normalize_number(emp.get("phone") or user.get("phone") or "")
        except ValueError:
            phone = ""
        out[person["id"]] = {"name": person["name"], "email": _email(emp.get("email") or user.get("email") or "").casefold(), "sms": phone}
    return out


def itineraries(request, day):
    people = {}
    for j in scheduled_visits(request.app.state.calendar_store.list_jobs()):
        if str(j.get("date") or "") != day or j.get("assignment_tentative") is True or str(j.get("source") or "").upper().startswith("LEGACY"):
            continue
        if str(j.get("status") or "").strip().lower() in {"cancelled","canceled"}:
            continue
        ids = set((j.get("assigned_employee_ids") or []) + (j.get("assigned_technician_ids") or []) + [j.get("assigned_lead_id")])
        slot=visit_slot(j)
        clock,label=slot["visit_sort"],slot["visit_label"]
        line = " · ".join(str(x) for x in (label, j.get("customer"), j.get("address"), "#"+str(j["job_number"]) if j.get("job_number") else "") if x)
        for ident in ids - {None, ""}:
            people.setdefault(str(ident), []).append((clock, line))
    return {ident:[line for _,line in sorted(rows)] for ident,rows in people.items()}


def channel_ready(request, channel, destination):
    if not destination: return "Missing staff contact"
    if channel == "sms":
        if os.getenv("PDS_SMS_SEND_ENABLED","").lower() != "true": return "Text sending disabled"
        if not pds_sms_consent.can_send(request.app.state.data_dir,destination): return "Text opt-in required"
        if not (os.getenv("TWILIO_AUTH_TOKEN") and re.fullmatch(r"AC[0-9a-fA-F]{32}",os.getenv("TWILIO_ACCOUNT_SID","")) and os.getenv("PDS_TWILIO_NUMBER")): return "Twilio unavailable"
    else:
        if os.getenv("PDS_SCHEDULE_EMAIL_SEND_ENABLED","").lower() != "true": return "Schedule email disabled"
        try: moses_email_transport.ready(os.getenv("MOSES_DOCUMENTS_FROM",""))
        except HTTPException: return "Email sender unavailable"
    return ""


def submit(channel, destination, day, body):
    if channel == "email":
        return moses_email_transport.send_resend({"to":destination, "from":os.environ["MOSES_DOCUMENTS_FROM"],"reply_to":os.getenv("PDS_GENERAL_REPLY_TO","reception@prioritydoors.com"),"subject":f"PDS schedule · {day}","text":body})
    from twilio.rest import Client
    from twilio.http.http_client import TwilioHttpClient
    client = Client(os.environ["TWILIO_ACCOUNT_SID"], os.environ["TWILIO_AUTH_TOKEN"], http_client=TwilioHttpClient(timeout=15))
    sid = client.messages.create(to=destination,from_=os.environ["PDS_TWILIO_NUMBER"],body=body).sid
    if not sid: raise ValueError("Missing Twilio receipt")
    return sid


def run(request, day, channels, *, send=False, expected=""):
    guard(request)
    day = date.fromisoformat(day).isoformat()
    if not channels or set(channels)-{"email","sms"}: raise HTTPException(422,"Choose email, text, or both")
    roster, visits = contacts(request), itineraries(request, day)
    results, plan = [], []
    with closing(database(request)) as db:
        prior = {r[0] for r in db.execute("SELECT DISTINCT person FROM reminders WHERE day=?", (day,))}
        for ident in sorted(visits.keys() | prior):
            person=roster.get(ident, {})
            for channel in sorted(set(channels)):
                last=db.execute("SELECT * FROM reminders WHERE day=? AND person=? AND channel=? ORDER BY id DESC LIMIT 1",(day,ident,channel)).fetchone()
                lines=visits.get(ident, [])
                if not lines and not last: continue
                destination=person.get(channel) or ""
                body="Priority Door Systems · "+day+"\n"+("\n".join(lines) if lines else "No assigned stops. Your previous schedule has changed.")
                if channel=="sms" and len(body)>1480:
                    body="Priority Door Systems · "+day+f"\n{len(lines)} scheduled stops. Open your PDS To-Do List for your full itinerary.\n"+lines[0][:350]
                signature=hashlib.sha256(json.dumps([ident,destination,lines,body],ensure_ascii=False).encode()).hexdigest()
                reason=channel_ready(request,channel,destination)
                if destination and sum(p.get(channel)==destination for p in roster.values())>1: reason="Shared staff contact — review"
                plan.append((ident,person.get("name") or "Unmatched staff "+ident,channel,destination,signature,body,reason))
        token=hashlib.sha256(json.dumps(plan,sort_keys=True).encode()).hexdigest()
        if expected and token!=expected: raise HTTPException(409,"Schedule or contacts changed. Review the current reminders again.")
        for ident,name,channel,destination,signature,body,reason in plan:
            with db:
                db.execute("BEGIN IMMEDIATE")
                last=db.execute("SELECT * FROM reminders WHERE day=? AND person=? AND channel=? ORDER BY id DESC LIMIT 1",(day,ident,channel)).fetchone()
                state=reason or "Ready"
                if last and last["status"]=="review": state="Check provider before resending"
                elif last and last["signature"]==signature: state="Already submitted"
                if send and state=="Ready":
                    receipt=db.execute("INSERT INTO reminders(day,person,channel,signature,status,actor) VALUES(?,?,?,?,'review',?)",(day,ident,channel,signature,str(request.state.auth_user["id"]))).lastrowid
            if send and state=="Ready":
                try:
                    provider_id=submit(channel,destination,day,body)
                except Exception:
                    state="Check provider before resending"
                else:
                    with db: db.execute("UPDATE reminders SET provider_id=?,status='submitted' WHERE id=?",(provider_id,receipt))
                    state="Submitted"
            results.append({"employee":name,"channel":channel,"status":state})
    return {"day":day,"results":results,"fingerprint":token}


def conversation(request, task, message, commit):
    from app.services.pds_conversation_tasks import ask, date_range, review
    guard(request)
    fields=task["fields"]
    if not commit:
        if re.search(r"\b(?:except|excluding|besides|only)\b",message,re.I):
            return ask(task,"audience","This reminder goes to everyone assigned that day. Send to the whole scheduled team, or cancel?")
        chosen,end=date_range(message,False)
        if chosen and end!=chosen: return ask(task,"day","Which single day should I send?")
        if chosen: fields["day"]=chosen
        if re.search(r"\b(both|email and text|text and email)\b",message,re.I): fields["channels"]=["email","sms"]
        elif re.search(r"\b(text|sms|texting)\b",message,re.I): fields["channels"]=["sms"]
        elif re.search(r"\b(e-?mail|emailing)\b",message,re.I): fields["channels"]=["email"]
        if not fields.get("day"): return ask(task,"day","Which day’s schedule should I send?")
    result=run(request,fields["day"],fields.get("channels",["email","sms"]),send=commit,expected=fields.get("fingerprint","") if commit else "")
    rows=result["results"]
    if not rows:
        task["finished"]=True
        return "There are no assigned stops or schedule changes to send for "+fields["day"]+"."
    summary="\n".join(f"{r['employee']} · {r['channel']} · {r['status']}" for r in rows)
    if commit: return "Schedule reminders for "+fields["day"]+"\n"+summary
    fields["fingerprint"]=result["fingerprint"]
    return review(task,"Send the "+fields["day"]+" staff schedule?\n"+summary)
