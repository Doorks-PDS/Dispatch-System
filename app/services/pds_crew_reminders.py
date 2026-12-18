"""Employee-only daily itineraries from the published PDS schedule."""
import hashlib
import json
import os
import re
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import date
from html import escape
from typing import NamedTuple
from pathlib import Path

from fastapi import HTTPException

from app.services import pds_mail_routing as routing
from app.routers import pds_calendar_tasks as errands
from app.routers.pds_scheduling import _people
from app.services import moses_email_transport, pds_sms_consent
from app.services.moses_delivery import _email
from app.services.pds_visit_slot import instruction_lines, scheduled_visits, visit_slot


RECEPTION_EMAIL = "reception@prioritydoors.com"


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
        email = _email(emp.get("email")) or _email(user.get("email"))
        if email.casefold() == RECEPTION_EMAIL and user.get("active") is not False:
            # Only an explicit employee/login link or the same ID can override a
            # saved reception address. A shared mailbox is not proof of identity.
            if user.get("id") in {emp.get("id"), emp.get("login_user_id")}:
                email = _email(user.get("email")) or email
        out[person["id"]] = {"name": person["name"], "email": email.casefold(), "sms": phone}
    return out


class Stop(NamedTuple):
    slot: str
    customer: str
    address: str
    number: str
    instructions: tuple[str, ...] = ()
    job_id: str = ""
    visit_id: str = ""
    coworkers: tuple[str, ...] = ()

    def text_line(self):
        line = " · ".join(x for x in (self.slot, self.customer, self.address, self.number) if x)
        return "\n".join((line, *self.instructions))


def _crew_labels(directory):
    """Use first names unless that would identify more than one active staff member."""
    names = {p["id"]: " ".join(p["name"].split()) for p in directory
             if p["name"].strip() and "@" not in p["name"]}
    first_names = Counter(name.split()[0] for name in {n.casefold() for n in names.values()})
    return {ident: name if first_names[name.split()[0].casefold()] > 1 else name.split()[0]
            for ident, name in names.items()}


def daily_stops(request, day):
    people = {}
    directory = _people(request)
    labels = _crew_labels(directory)
    by_login = {}
    for person in directory:
        if person.get("login_user_id"):
            by_login.setdefault(person["login_user_id"], []).append(person["id"])
    aliases = {key: ids[0] for key, ids in by_login.items() if len(ids) == 1}

    for j in scheduled_visits(request.app.state.calendar_store.list_jobs(), calendar_only=True):
        if str(j.get("date") or "") != day or j.get("assignment_tentative") is True or str(j.get("source") or "").upper().startswith("LEGACY"):
            continue
        if str(j.get("status") or "").strip().lower() in {"cancelled","canceled"}:
            continue
        ids = set((j.get("assigned_employee_ids") or []) + (j.get("assigned_technician_ids") or []) + [j.get("assigned_lead_id")])
        slot=visit_slot(j)
        clock,label=slot["visit_sort"],slot["visit_label"]
        stop = Stop(label, str(j.get("customer") or ""), str(j.get("address") or ""),
                    "#" + str(j["job_number"]) if j.get("job_number") else "")
        recipients = {}
        for original in sorted(ids - {None, ""}):
            ident = aliases.get(original, original)
            notes = recipients.setdefault(ident, [])
            for line in instruction_lines(j, original):
                if line not in notes:
                    notes.append(line)
        # Use the published crew of this visit, independent of which recipients
        # the office selects. Unknown IDs and private instructions stay out.
        names = {labels[i].casefold(): labels[i] for i in recipients if i in labels}
        for ident, notes in recipients.items():
            others = tuple(names[key] for key in sorted(names) if key != labels.get(ident, "").casefold())
            personal = stop._replace(instructions=tuple(notes),
                                     job_id=str(j.get("id") or ""), visit_id=j["visit_id"], coworkers=others)
            people.setdefault(str(ident), []).append((clock, personal.text_line(), personal))
    when = date.fromisoformat(day)
    for task in errands.read(errands.path_for(request)).values():
        ident = aliases.get(task.get("employee_id"), task.get("employee_id"))
        if not ident or task.get("done") or day not in errands.open_dates(task, when, when):
            continue
        order = task.get("stop_order")
        slot = visit_slot({"stop_order": order})
        stop = Stop("Task", task["title"], "", "#" + task["job_number"] if task.get("job_number") else "",
                    (task["notes"],) if task.get("notes") else (), "", task["id"])
        people.setdefault(str(ident), []).append((slot["visit_sort"], stop.text_line(), stop))

    routes = {ident: sorted(rows) for ident, rows in people.items()}
    positions = {}
    for rows in routes.values():
        for index, (sort, _, stop) in enumerate(rows, 1):
            if sort.startswith("0-") and stop.job_id:
                positions.setdefault((stop.job_id, stop.visit_id), set()).add(index)
    result = {}
    for ident, rows in routes.items():
        stops = []
        personal_order = False
        for index, (sort, _, stop) in enumerate(rows, 1):
            # After crews join at different positions, subsequent ordered visits
            # must also follow this technician's itinerary.
            if len(positions.get((stop.job_id, stop.visit_id), ())) > 1 and int(sort.split("-")[1]) != index:
                personal_order = True
            if personal_order and stop.job_id and sort.startswith("0-"):
                label = visit_slot({"stop_order": index})["visit_label"]
                _, separator, time = stop.slot.partition(" · ")
                stop = stop._replace(slot=label + separator + time)
            elif not stop.job_id and sort.startswith("0-"):
                stop = stop._replace(slot=f"Stop {index} · Task")
            stops.append(stop)
        result[ident] = stops
    return result


def visit_groups(visits, day, job_id, visit_id):
    """One note per scheduled stop. A changed crew needs a fresh note review."""
    groups = {}
    for ident, stops in visits.items():
        for position, stop in enumerate(stops):
            key = (stop.job_id, stop.visit_id)
            if job_id and key != (job_id, visit_id):
                continue
            group = groups.setdefault(key, {"customer": stop.customer, "address": stop.address,
                "number": stop.number, "people": [], "position": position})
            group["position"] = min(group["position"], position)
            group["people"].append(ident)
    for key, group in groups.items():
        group["people"] = sorted(set(group["people"]))
        identity = json.dumps([day, *key, group["people"]]).encode()
        group["id"] = hashlib.sha256(identity).hexdigest()
    return groups


def itineraries(request, day):
    return {ident: [stop.text_line() for stop in stops] for ident, stops in daily_stops(request, day).items()}


def notes_html(lines):
    if not lines:
        return ""
    content = "<br>".join(escape(line).replace("\n", "<br>") for line in lines)
    return ('<div style="margin:7px 0 0;padding:7px 10px;background-color:#fff3da;'
            'border-left:3px solid #d98125;color:#402b15">'
            '<strong>Notes</strong><br>' + content + '</div>')


def stop_notes(stop):
    return [line.removeprefix("Crew: ") for line in stop.instructions if line.strip()]


def schedule_sms(day, stops, day_message):
    sections = ["Priority Door Systems · " + day]
    if day_message:
        sections.append("Notes: " + day_message)
    for stop in stops:
        text = " · ".join(x for x in (stop.slot, stop.customer, stop.address, stop.number) if x)
        notes = stop_notes(stop)
        if notes:
            text += "\nNotes: " + "\n".join(notes)
        sections.append(text)
    if not stops:
        sections.append("No assigned stops. Your previous schedule has changed.")
    return "\n\n".join(sections)


def _schedule_heading(stop):
    """Keep each visit's slot and published crew together, including in Outlook."""
    plain = stop.slot
    crew_line = ""
    if stop.coworkers:
        def join_names(names):
            *others, last = names
            return (", ".join(others) + " and " if others else "") + last

        plain += " · Working with " + join_names(stop.coworkers)
        names = [f'<u style="font-weight:bold;text-decoration:underline">{escape(name)}</u>'
                 for name in stop.coworkers]
        crew_line = "<br>Working with " + join_names(names)
    # The table cell's bgcolor preserves the highlight in clients that strip CSS.
    banner = ('<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
              'style="table-layout:fixed;border-collapse:separate">'
              '<tr><td bgcolor="#e5f6ed" style="background-color:#e5f6ed;color:#104c35;'
              'border:1px solid #86c7a7;border-left:5px solid #17804f;border-radius:7px;'
              'padding:9px 12px;font-family:Arial,sans-serif;font-size:16px;line-height:23px;'
              'word-wrap:break-word;overflow-wrap:anywhere">'
              f'<strong style="font-size:17px">{escape(stop.slot)}</strong>{crew_line}'
              '</td></tr></table>')
    return plain, banner


def schedule_email(day, name, stops, quick_message=""):
    when = date.fromisoformat(day)
    heading = f"{when:%A, %B} {when.day}, {when.year}"
    subject = f"PDS schedule · {name} · {when:%a, %b} {when.day}"
    text = [f"{name} — {heading}"]
    sections = []
    if quick_message:
        text.append("Notes: " + quick_message)
        sections.append('<tr><td style="padding-bottom:8px">' + notes_html([quick_message]) + '</td></tr>')
    for stop in stops:
        notes = stop_notes(stop)
        note_text = "Notes: " + "\n".join(notes) if notes else ""
        label, banner = _schedule_heading(stop)
        text.append("\n".join(x for x in (label, stop.customer, stop.address,
                                          f"Job {stop.number}" if stop.number else "", note_text) if x))
        address = f'<div>{escape(stop.address)}</div>' if stop.address else ''
        number = f'<div style="color:#56616a;font-size:13px">Job {escape(stop.number)}</div>' if stop.number else ''
        instructions = notes_html(notes)
        sections.append('<tr><td style="padding:0 2px 18px;word-wrap:break-word;overflow-wrap:anywhere">'
                        f'{banner}'
                        f'<div style="padding-top:6px;font-size:16px;font-weight:bold">{escape(stop.customer)}</div>'
                        f'{address}{number}{instructions}</td></tr>')
    if not stops:
        notice = "No assigned stops. Your previous schedule has changed."
        text.append(notice)
        sections.append(f'<tr><td style="padding:12px 2px">{notice}</td></tr>')
    html = ('<div style="font-family:Arial,sans-serif;color:#25313a;line-height:1.5;max-width:560px">'
            f'<div style="color:#56616a">Priority Door Systems · {escape(name)}</div>'
            f'<h2 style="font-size:20px;margin:4px 0 12px">{heading}</h2>'
            '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="table-layout:fixed">'
            + ''.join(sections) + '</table></div>')
    return {"subject": subject, "text": "\n\n".join(text), "html": html}


def channel_ready(request, channel, destination):
    if not destination: return "Missing staff contact"
    if channel == "email" and destination.casefold() == RECEPTION_EMAIL:
        return "Reception address on staff profile — enter the technician’s email"
    if channel == "sms":
        if os.getenv("PDS_SMS_SEND_ENABLED","").lower() != "true": return "Text sending disabled"
        if not pds_sms_consent.can_send(request.app.state.data_dir,destination): return "Text opt-in required"
        if not (os.getenv("TWILIO_AUTH_TOKEN") and re.fullmatch(r"AC[0-9a-fA-F]{32}",os.getenv("TWILIO_ACCOUNT_SID","")) and os.getenv("PDS_TWILIO_NUMBER")): return "Twilio unavailable"
    else:
        if os.getenv("PDS_SCHEDULE_EMAIL_SEND_ENABLED","").lower() != "true": return "Schedule email disabled"
        try: moses_email_transport.ready(routing.MOSES)
        except HTTPException: return "Email sender unavailable"
    return ""


def sms_messages(body):
    # Leave room for part numbers and supplementary Unicode characters in each text.
    if len(body.encode("utf-16-le")) // 2 <= 1500:
        return [body]
    chunks = []
    while len(body) > 700:
        end = max(body.rfind("\n", 0, 700), body.rfind(" ", 0, 700))
        if end < 1:
            end = 700
        chunks.append(body[:end])
        body = body[end:].lstrip()
    if body:
        chunks.append(body)
    return [f"PDS ({i}/{len(chunks)})\n{part}" for i, part in enumerate(chunks, 1)]


def submit(channel, destination, day, body):
    if channel == "email":
        reception = RECEPTION_EMAIL
        message = {**body, "to": destination, "from": routing.MOSES,
                   "reply_to": routing.MOSES}
        if not destination or destination.casefold() == reception:
            raise ValueError("A technician email address is required")
        message["cc"] = body.get("cc") or reception
        return moses_email_transport.send_resend(message)
    from twilio.rest import Client
    from twilio.http.http_client import TwilioHttpClient
    client = Client(os.environ["TWILIO_ACCOUNT_SID"], os.environ["TWILIO_AUTH_TOKEN"], http_client=TwilioHttpClient(timeout=15))
    receipts = []
    for part in sms_messages(body):
        sid = client.messages.create(to=destination, from_=os.environ["PDS_TWILIO_NUMBER"], body=part).sid
        if not sid:
            raise ValueError("Missing Twilio receipt")
        receipts.append(sid)
    return ",".join(receipts)


def run(request, day, channels, *, send=False, expected="", recipient_ids=None,
        quick_message="", personal_notes=None, visit_notes=None, job_id="", visit_id="", preview=False, approved_deliveries=None):
    guard(request)
    day = date.fromisoformat(day).isoformat()
    if not channels or set(channels) - {"email", "sms"}:
        raise HTTPException(422, "Choose email, text, or both")
    quick_message = quick_message.strip()
    if bool(job_id) != bool(visit_id):
        raise HTTPException(422, "Choose a saved visit.")
    if len(quick_message) > 600:
        raise HTTPException(422, "Keep the quick message to 600 characters.")
    personal_notes = {key: value.strip() for key,value in (personal_notes or {}).items() if value.strip()}
    if any(len(note) > 600 for note in personal_notes.values()):
        raise HTTPException(422, "Keep each individual note to 600 characters.")
    visit_notes = {key: value.strip() for key, value in (visit_notes or {}).items() if value.strip()}
    if any(len(note) > 600 for note in visit_notes.values()):
        raise HTTPException(422, "Keep each visit note to 600 characters.")
    if send and (quick_message or personal_notes or visit_notes or job_id) and recipient_ids is None:
        raise HTTPException(422, "Select the technicians who should receive this reminder.")
    roster, visits = contacts(request), daily_stops(request, day)
    groups = visit_groups(visits, day, job_id, visit_id)
    if visit_notes.keys() - {g["id"] for g in groups.values()}:
        raise HTTPException(409, "The visit or crew changed. Refresh and review the visit notes.")
    approved = None if approved_deliveries is None else {tuple(pair) for pair in approved_deliveries}
    results, plan = [], []
    legacy_signatures = {}
    with closing(database(request)) as db:
        if job_id:
            on_visit = {ident: stop for ident, stops in visits.items() for stop in stops
                        if stop.job_id == job_id and stop.visit_id == visit_id}
            eligible = set(on_visit)
        else:
            placeholders = ",".join("?" for _ in channels)
            previous = db.execute(f"SELECT DISTINCT person FROM reminders WHERE day=? AND channel IN ({placeholders})",
                                  (day, *channels))
            eligible = set(visits) | {row[0] for row in previous}
        audience = [{"id": ident, "name": roster.get(ident, {}).get("name") or "Unmatched staff " + ident}
                    for ident in sorted(eligible, key=lambda i: (roster.get(i, {}).get("name", "").casefold(), i))]
        selected = eligible if recipient_ids is None else set(recipient_ids)
        if personal_notes.keys() - selected:
            raise HTTPException(409, "Individual notes must belong to selected crew members.")
        if selected - eligible:
            raise HTTPException(409, "The selected crew changed. Review the recipients again.")
        if send and recipient_ids is not None and not selected:
            raise HTTPException(422, "Select at least one technician.")
        for ident in sorted(selected):
            person = roster.get(ident, {})
            stops = visits.get(ident, [])
            lines = [stop.text_line() for stop in stops]
            display_stops = stops
            note = "\n".join(filter(None, (quick_message, personal_notes.get(ident))))
            day_message = note if not job_id else ""
            if note and job_id:
                stop = on_visit[ident]
                display_stops = [s._replace(instructions=(note, *s.instructions)) if s is stop else s
                                 for s in stops]
                # Keep the original delivery key for messages sent with 6.24.
                note = " · ".join(filter(None, (stop.customer, stop.number))) + "\n" + note
            scoped_notes = []
            if visit_notes:
                updated = []
                for stop in display_stops:
                    group = groups.get((stop.job_id, stop.visit_id), {})
                    extra = visit_notes.get(group.get("id"))
                    if extra:
                        scoped_notes.append((group["id"], extra))
                        stop = stop._replace(instructions=(*stop.instructions, extra))
                    updated.append(stop)
                display_stops = updated
            for channel in sorted(set(channels)):
                last = db.execute("SELECT 1 FROM reminders WHERE day=? AND person=? AND channel=? LIMIT 1",
                                  (day, ident, channel)).fetchone()
                if not lines and not last:
                    continue
                destination = person.get(channel) or ""
                header = "Priority Door Systems · " + day
                itinerary = "\n".join(lines) if lines else "No assigned stops. Your previous schedule has changed."
                body = header + "\n" + itinerary
                if channel == "sms" and len(body) > 1480 and not any(stop.instructions for stop in stops):
                    body = header + f"\n{len(lines)} scheduled stops. Open your PDS To-Do List for your full itinerary.\n" + lines[0][:350]
                # The pre-6.24 signature identifies the underlying itinerary. A quick
                # message is part of this delivery, never a saved instruction for later.
                legacy = signature = hashlib.sha256(json.dumps([ident, destination, lines, body], ensure_ascii=False).encode()).hexdigest()
                if channel == "email":
                    # Include solo stops too, so adding a partner later is a real
                    # change. Existing receipts predate the crew field.
                    signature = hashlib.sha256(json.dumps([legacy, [s.coworkers for s in stops]]).encode()).hexdigest()
                if note or scoped_notes:
                    note_key = json.dumps([note, scoped_notes]) if scoped_notes else note
                    suffix = ":" + hashlib.sha256(note_key.encode()).hexdigest()
                    signature += suffix
                    legacy += suffix
                legacy_signatures[signature] = legacy
                if channel == "email":
                    body = schedule_email(day, person.get("name") or "Crew schedule", display_stops, day_message)
                    body["cc"] = moses_email_transport.merged_cc([destination], [RECEPTION_EMAIL], [routing.staff_email(request)])
                else:
                    body = schedule_sms(day, display_stops, day_message)
                reason = channel_ready(request, channel, destination)
                if destination and not (channel == "email" and destination == RECEPTION_EMAIL) and sum(p.get(channel) == destination for p in roster.values()) > 1:
                    reason = "Shared staff contact — review"
                plan.append((ident, person.get("name") or "Unmatched staff " + ident,
                             channel, destination, signature, body, reason))
        token=hashlib.sha256(json.dumps(plan,sort_keys=True).encode()).hexdigest()
        if expected and token!=expected: raise HTTPException(409,"Schedule or contacts changed. Review the current reminders again.")
        for ident,name,channel,destination,signature,body,reason in plan:
            submitted_at = None
            provider_ref = None
            signatures = (signature, legacy_signatures[signature])
            bases = tuple(value.partition(":")[0] for value in signatures)
            with db:
                db.execute("BEGIN IMMEDIATE")
                last=db.execute("SELECT * FROM reminders WHERE day=? AND person=? AND channel=? ORDER BY id DESC LIMIT 1",(day,ident,channel)).fetchone()
                state=reason or "Ready"
                if last and (last["status"]!="submitted" or not last["provider_id"]): state="Check provider before resending"
                elif last and (last["signature"] in signatures or last["signature"].partition(":")[0] in signatures):
                    state="Already submitted"
                    submitted_at, provider_ref = last["created_at"], last["provider_id"]
                elif last and last["signature"].partition(":")[0] in bases:
                    # A delayed retry of an earlier note must not send it again after
                    # another note on the same itinerary. A changed itinerary starts a new run.
                    found = db.execute("""SELECT created_at,provider_id FROM reminders WHERE day=? AND person=? AND channel=?
                        AND signature IN (?,?) AND status='submitted' AND COALESCE(provider_id,'')<>'' AND id>COALESCE((SELECT MAX(id) FROM reminders
                        WHERE day=? AND person=? AND channel=? AND substr(signature,1,64) NOT IN (?,?)),0) ORDER BY id DESC LIMIT 1""",
                        (day,ident,channel,*signatures,day,ident,channel,*bases)).fetchone()
                    if found:
                        state="Already submitted"
                        submitted_at, provider_ref = found["created_at"], found["provider_id"]
                if send and state=="Ready" and approved is not None and (ident, channel) not in approved:
                    state="Outside reviewed send"
                if send and state=="Ready":
                    receipt=db.execute("INSERT INTO reminders(day,person,channel,signature,status,actor) VALUES(?,?,?,?,'review',?)",(day,ident,channel,signature,str(request.state.auth_user["id"]))).lastrowid
            if send and state=="Ready":
                try:
                    provider_id=submit(channel,destination,day,body)
                    if not isinstance(provider_id, str) or not provider_id.strip():
                        raise ValueError("Missing provider receipt")
                except Exception:
                    state="Check provider before resending"
                else:
                    with db:
                        db.execute("UPDATE reminders SET provider_id=?,status='submitted',created_at=CURRENT_TIMESTAMP WHERE id=?",
                                   (provider_id,receipt))
                        submitted_at=db.execute("SELECT created_at FROM reminders WHERE id=?",(receipt,)).fetchone()[0]
                    state="Submitted"
                    provider_ref=provider_id
            results.append({"person_id":ident,"employee":name,"channel":channel,"status":state})
            if destination:
                results[-1]["contact_label"] = destination if channel=="email" else "••• " + destination[-4:]
            if submitted_at:
                results[-1]["provider_reference"] = provider_ref
                results[-1]["submitted_at"] = submitted_at.replace(" ", "T") + "Z"
            if preview:
                results[-1]["text"] = body["text"] if channel=="email" else body
    result = {"day":day,"results":results,"fingerprint":token}
    number = os.environ.get("PDS_TWILIO_NUMBER", "").strip()
    if re.fullmatch(r"\+[1-9]\d{7,14}", number) and any(r["status"]=="Text opt-in required" for r in results):
        result["opt_in_number"] = number
    if preview:
        result["recipients"] = audience
        result["visit_groups"] = sorted(groups.values(), key=lambda g: (g["position"], g["customer"], g["id"]))
    return result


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
    result=run(request,fields["day"],fields.get("channels",["email"]),send=commit,
               preview=not commit, expected=fields.get("fingerprint","") if commit else "",
               approved_deliveries=fields.get("approved_deliveries") if commit else None)
    rows=result["results"]
    if not commit:
        task["crew_previews"]=[{key:r[key] for key in ("employee","channel","status","text")} for r in rows]
    if not rows:
        task["finished"]=True
        return "There are no assigned stops or schedule changes to send for "+fields["day"]+"."
    summary="\n".join(f"{r['employee']} · {r['channel']} · {r['status']}" for r in rows)
    if commit: return "Schedule reminders for "+fields["day"]+"\n"+summary
    ready = [r for r in rows if r["status"]=="Ready"]
    if not ready:
        task["finished"]=True
        return "Nothing ready to send for "+fields["day"]+".\n"+summary
    fields["approved_deliveries"]=[[r["person_id"],r["channel"]] for r in ready]
    fields["fingerprint"]=result["fingerprint"]
    return review(task,"Send the "+fields["day"]+" staff schedule?\n"+summary)
