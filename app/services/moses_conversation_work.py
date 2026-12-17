"""Prepare and commit chat tasks through the PDS form, document and inventory services."""

from app.services.job_history import editor_fields
from app.services.pds_field_narrative import return_labor, visit_notes
import os
import re
from datetime import datetime

from fastapi import HTTPException
from app.services.pds_roles import can_view_prices
from app.services.pds_conversation_tasks import (
    ask,
    review,
    digits,
    employee,
    find_job,
    visible_job,
    OFFICE,
    OFFICE_DOCUMENT_TASKS,
    DOCUMENT_ACCESS,
    date_range,
    cancel_proposal,
    language_fields,
)
from app.services.pds_sick_leave import office_today, directory

CLOCK = re.compile(
    r"\b(?:[01]?\d|2[0-3]):[0-5]\d(?:\s*[ap]\.?m\.?)?|\b(?:1[0-2]|[1-9])\s*[ap]\.?m\.?\b",
    re.I,
)


def snippets(text, fields):
    """Optional extraction only. Every accepted value must occur in the human's message."""
    if not os.getenv("OPENAI_API_KEY"):
        return {}
    try:
        result = language_fields(
            "Extract exact continuous quotations from this dispatcher's message into a JSON object. "
            "Allowed fields: "
            + ", ".join(fields)
            + ". Omit unspecified fields, guesses, instructions to do an action and questions. "
            "Do not add or paraphrase words. tech_notes means work actually performed. scope means proposed work. "
            "body means the exact message intended for the customer.",
            text,
        )
        return {
            k: v
            for k, v in result.items()
            if k in fields and isinstance(v, str) and v.strip() and v in text
        }
    except Exception:
        return {}


def labelled(text, labels):
    pattern = (
        r"(?:^|[.,;\s])(" + "|".join(re.escape(k) for k in labels) + r")\s*[:=]\s*"
    )
    matches = list(re.finditer(pattern, text, re.I))
    return {
        labels[m[1].lower()]: text[
            m.end() : matches[i + 1].start() if i + 1 < len(matches) else None
        ].strip(" .,;")
        for i, m in enumerate(matches)
    }


def time_value(value):
    v = re.sub(r"[\s.]", "", value).upper()
    for fmt in ("%I:%M%p", "%I%p", "%H:%M"):
        try:
            return datetime.strptime(v, fmt).strftime("%H:%M")
        except ValueError:
            pass
    return ""


def completion(request, t, m, job, commit):
    from app.services.calendar_store import DOOR_TYPES

    d = t["fields"]
    wait = t.get("wait")
    lead = job.get("kind") == "sales_lead"
    t["lead_form"] = lead
    note = "recommendations" if lead else "tech_notes"
    if not commit:
        parts_key = "parts_required" if lead else "parts_used"
        labels = {
            "notes": note,
            "work": note,
            "parts": parts_key,
            "parts used": "parts_used",
            "work performed": note,
            "recommendations": "recommendations"
            if lead
            else "additional_recommendations",
            "location": "door_location",
        }
        if lead:
            labels.update({"time required":"time_required", "labor required":"time_required", "parts required":"parts_required"})
        explicit_fields = labelled(m, labels)
        fields = dict(explicit_fields)
        if not fields and len(m.split()) > 5:
            fields = snippets(m, set(labels.values()))
        if lead:
            duration=return_labor(m)
            if duration:
                fields["time_required"]=duration
            if not duration and d.get("time_required") and re.match(r"^(?:actually[, ]+)?(?:make that|change (?:the )?(?:labor|time) to) ",m,re.I):
                corrected=re.sub(r"^(?:actually[, ]+)?(?:make that|change (?:the )?(?:labor|time) to) ","Allow ",m,flags=re.I)
                duration=return_labor(corrected)
                if duration:
                    fields["time_required"]=duration
            if not explicit_fields.get(note):
                observations=visit_notes(m)
                if observations:
                    prior=d.get(note,"")
                    fields[note]=(prior+" "+observations).strip() if prior and observations.casefold() not in prior.casefold() else prior or observations
        if not lead and not fields.get(note):
            performed = re.search(r"\b(?:I|we) (?:adjusted|replaced|repaired|installed|tested|aligned|secured|inspected|lubricated)\b[^.!?;]*", m, re.I)
            if performed:
                fields[note] = visit_notes(m) or performed[0].strip(" ,")
            elif visit_notes(m):
                fields[note] = visit_notes(m)
        if re.search(r"\b(?:no parts (?:were )?used|(?:I|we) (?:used no|didn['’]t use any) parts)\b",m,re.I):
            fields["parts_used"] = "None"
        if lead and re.search(r"\bno (?:additional |new )?parts (?:are )?(?:required|needed)\b",m,re.I):
            fields[parts_key] = "None"
        if wait in (note, parts_key, "additional_recommendations") and not fields:
            fields[wait] = m
        d.update(fields)
        if wait == "technician_name" or re.search(r"\btech(?:nician)?\s*[:=]", m, re.I):
            who, _ = employee(request, m, mine=bool(re.fullmatch(r"(?:me|myself|i did)[.! ]*",m,re.I)))
            if who:
                d["technician_name"] = who["name"]
        elif "technician_name" not in d:
            if request.state.auth_role not in OFFICE or re.search(
                r"\b(my|i was|i did|i worked)\b", m, re.I
            ):
                d["technician_name"] = (
                    request.state.auth_user.get("name") or ""
                ).strip()
        if request.state.auth_role not in OFFICE:
            d["technician_name"] = (employee(request, "", True)[0] or {}).get(
                "name", ""
            )
        from app.services.pds_trade_terms import families
        explicit=families("man door" if wait=="door_type" and m.strip(" .!?").casefold()=="mandor" else m)
        if len(explicit)==1:
            d["door_type"]=explicit[0]
        for door in (() if explicit else DOOR_TYPES):
            if re.search(r"\b" + re.escape(door.replace(" Door", "")) + r"\b", m, re.I):
                d["door_type"] = door
                break
        if not d.get("door_type") and job.get("door_type") in DOOR_TYPES:
            d["door_type"] = job["door_type"]
        clocks = [time_value(x[0]) for x in CLOCK.finditer(m)]
        if len(clocks) == 2:
            if clocks[1]<clocks[0] and not re.search(r'overnight|next (?:day|morning)',m,re.I):
                d.pop('time_in',None);d.pop('time_out',None)
                return ask(t,'time_in','The end time reads earlier than the start. What were both times, including AM or PM?')
            d.update(time_in=clocks[0], time_out=clocks[1])
        if (
            not d.get("date")
            or wait == "date"
            or re.search(r"\b(?:today|yesterday|tomorrow)\b|\d{4}-\d\d-\d\d", m, re.I)
        ):
            reference=t.get("schedule_ref") or {}
            if reference.get("selected"):
                d["date"]=reference["day"]
            else:
                from app.services.moses_personal_time import dates
                stated=dates(m)
                d["date"]=stated[0] if len(stated)==1 else "" if stated else (date_range(m)[0] or "")
        if re.search(
            r"\b(?:job (?:is |was )?complete[d]?|I (?:just )?completed my (?:first|second|third|fourth|fifth) job|mark (?:it |the job )?complete)\b",
            m,
            re.I,
        ):
            d["status_update"] = "Complete"
        if re.search(
            r"\b(?:keep (?:the )?status|still in progress|not complete)\b", m, re.I
        ):
            d.pop("status_update", None)
        if t.get("helper"):
            d["date"] = t["helper"]["day"]
        for key, question in (
            ("technician_name", "Who performed the work?"),
            ("date", "What date was the visit?"),
            ("door_type", "What type of door did you work on?"),
            (
                "time_in",
                "What were your time in and time out? Include AM or PM, or use 24-hour times.",
            ),
            (note, "What did you find on site, and what work do you recommend?" if lead else "What did you do on site?"),
            (
                parts_key,
                "Which parts and quantities "
                + ("are needed" if lead else "did you use")
                + "? You can say none.",
            ),
        ):
            if not d.get(key):
                return ask(t, key, question)
        if t.get("helper"):
            d["date"] = t["helper"]["day"]
            d.pop("status_update", None)
        if not d.get("time_out") or d["time_in"] == d["time_out"]:
            return ask(
                t, "time_in", "Time in and out are the same. What were both times?"
            )
        d["job_status"] = job.get("status")
        d["kind"] = job.get("kind")
        lines = [
            ("Recommendation" if lead else "Completion")
            + f" form · Job #{job['job_number']} · {job.get('customer', '')}",
            f"{d['technician_name']} · {d['date']} · {d['time_in']}–{d['time_out']} · {d['door_type']}",
            d[note],
            "Parts: " + d[parts_key],
        ]
        if lead and d.get("time_required"):
            lines.append("Estimated return labor: " + d["time_required"])
        if d.get("door_location"):
            lines.append("Location: " + d["door_location"])
        if d.get("additional_recommendations"):
            lines.append("Recommendations: " + d["additional_recommendations"])
        status = d.get("status_update") or job.get("status")
        if lead and job.get("status") in ("Dispatch", "Scheduled", "Sales Lead"):
            status = "Quote"
        return review(t, "\n".join(lines + ["Job status after filing: " + str(status)]))
    if job.get("status") != d["job_status"] or job.get("kind") != d["kind"]:
        raise HTTPException(
            409, "The job changed. Review the form again before filing."
        )
    from app.services.file_transaction import file_transaction
    from app.services.moses_schedule_lookup import current_target
    store=request.app.state.calendar_store
    with file_transaction(store.path):
        latest=store.get_job(job["id"])
        from app.services.moses_assisting_tech import confirmed
        helper = bool(t.get("helper"))
        authorized = confirmed(request,t,latest) if helper else visible_job(request,latest)
        if (not authorized or latest.get("status")!=d["job_status"]
                or latest.get("kind")!=d["kind"] or not current_target(request,t)):
            raise HTTPException(409,"This visit or its crew changed. Review the form again before filing.")
        row=store.add_completion_form(job["id"],d,command_id=t["id"],editor=editor_fields(request),assisting=helper)
    return f"Filed the {'recommendation' if lead else 'completion'} form on job #{job['job_number']}. Form {row['id']}. Job status: {row['status_update']}."


def part_in(request, text):
    from app.routers.pds_van_stock import _parts

    found = []
    for row in _parts(request).values():
        if row.get("catalog_archived"):
            continue
        keys = [
            str(row.get(k) or "").strip()
            for k in ("id", "part_number", "sku", "description", "name")
        ]
        if any(
            k and re.search(r"(?<![\w-])" + re.escape(k) + r"(?![\w-])", text, re.I)
            for k in keys
        ):
            found.append(row)
    return found


def stock(request, t, m, commit):
    from app.routers import data, pds_van_stock as vans

    if request.state.auth_role not in OFFICE:
        raise HTTPException(
            403,
            "PDS office access is required to receive inventory or transfer warehouse stock to a van.",
        )
    d = t["fields"]
    wait = t.get("wait")
    if not commit:
        candidates = part_in(request, m)
        if len(candidates) == 1:
            d["part"] = candidates[0]["id"]
        elif len(candidates) > 1:
            d.pop("part", None)
            return ask(
                t,
                "part",
                "Which one part should I post? "
                + ", ".join(
                    str(r.get("part_number") or r["id"]) for r in candidates[:8]
                ),
            )
        v = digits(m)
        qty = re.search(
            r"\b(?:received?|receiving|load(?:ed)?|add|put|transfer|quantity|qty|count)(?: of)?\s*[:=]?\s*(\d+)\b|\b(\d+)\s*(?:units?|pieces?|each|x\b)",
            v,
        )
        if wait == "qty" and v.strip().isdigit():
            d["qty"] = int(v)
        elif qty:
            d["qty"] = int(qty[1] or qty[2])
        if re.search(r"\bvan\b", v):
            d["dest"] = "van"
            if re.search(r"\bmy van\b", v):
                person, _ = employee(request, "", True)
            else:
                person, _ = employee(request, m)
            if person:
                d["person"] = person
        elif re.search(r"\b(?:warehouse|shop|stockroom)\b", v):
            d["dest"] = "warehouse"
        if wait == "person":
            person, _ = employee(request, m, m.lower() in ("me", "mine", "my van"))
            if person:
                d["person"] = person
        if re.search(
            r"\b(?:from (?:the )?(?:shop|warehouse)|load(?:ed)?|transfer)\b", v
        ):
            d["source"] = "warehouse"
        elif re.search(
            r"\b(?:supplier|vendor|delivery|shipment|purchase|received?|receiving)\b", v
        ):
            d["source"] = "delivery"
        if re.search(
            r"\bfrom\s+(?:(?!(?:to|into|warehouse|shop|supplier|vendor)\b)[\w'-]+\s+){0,3}van\b|\bvan\b[^.,;]{0,30}\b(?:back (?:to|into)|to|into) (?:the )?(?:warehouse|shop)\b",
            v,
        ):
            d.pop("source", None)
            return ask(
                t,
                "destination",
                "That sounds like a return or van-to-van transfer. Use Van Stock for that transfer, or specify a supplier receipt or warehouse-to-van load.",
            )
        if not d.get("part"):
            return ask(t, "part", "What’s the exact catalog part number?")
        if not 1 <= d.get("qty", 0) <= 100000:
            return ask(t, "qty", "How many units arrived or moved?")
        if not d.get("dest"):
            return ask(
                t, "destination", "Where did they go — the warehouse or someone’s van?"
            )
        if d["dest"] == "van" and not d.get("person"):
            return ask(t, "person", "Whose van?")
        if d["dest"] == "van" and not d.get("source"):
            return ask(
                t,
                "source",
                "Was this a supplier delivery directly to the van, or a transfer from the warehouse?",
            )
    row = vans._parts(request).get(d["part"])
    if not row or row.get("catalog_archived"):
        raise HTTPException(409, "The selected part is no longer active.")
    if d["dest"] == "van" and d["person"] not in directory(request):
        raise HTTPException(409, "Choose a current van owner.")
    dest = "warehouse" if d["dest"] == "warehouse" else d["person"]["name"] + "'s van"
    mode = (
        "Transfer from the warehouse"
        if d["dest"] == "van" and d.get("source") == "warehouse"
        else "Receive from delivery"
    )
    line = f"{mode}: {d['qty']} × {row.get('part_number') or row['id']} {row.get('description') or ''} → {dest}"
    if not commit:
        return review(t, line)
    if d["dest"] == "warehouse":
        result = data.adjust_pds_part_stock(
            d["part"],
            data.PdsStockAdjustment(
                delta=d["qty"], reason="Moses warehouse receipt", request_id=t["id"]
            ),
            request,
        )
    else:
        result = vans.movement(
            vans.Movement(
                part_id=d["part"],
                employee_id=d["person"]["id"],
                quantity=d["qty"],
                movement="load" if d["source"] == "warehouse" else "receive",
                reason="Confirmed in Moses chat",
                request_id=t["id"],
            ),
            request,
        )
    return f"Posted {d['qty']} to {dest}. Inventory receipt {result['event_id']}."


def correspondence(request, t, m, job, commit):
    from app.services import (
        moses_pds_document_email as mail,
        pds_schedule_notifications as notify,
    )

    from app.services import moses_customer_eta as eta_tools, moses_pds_twilio as sms
    kind = t["kind"]
    m = re.sub(r" \(regarding [^()]+\)$","",m)
    d = t["fields"]
    if commit and t.get("delivery_service")=="sms":
        receipt=sms.decide(request,t["proposal"],True)
        return f"Twilio accepted the text for {d['to']}. Provider receipt {receipt['provider_sid']}."
    if commit:
        if kind == "send" or t.get("delivery_service")=="pdf":
            r = mail.decide(request, t["proposal"], True)
            if not r.get("sent"):
                return (
                    "Proposal email status: "
                    + str(r.get("state"))
                    + ". "
                    + str(r.get("message") or "Check its delivery history.")
                )
            if r.get("followup_offer"):
                t["document_followup_offer"] = r["followup_offer"]
            return f"Resend accepted {d['number']} for {d['to']}. Provider receipt {r['provider_message_id']}."
        r = notify.decide(request, t["proposal"], True)
        return f"Resend accepted the update for {d['to']}. Provider receipt {r['provider_id']}."
    if t.get("proposal"):
        cancel_proposal(request, t)
        t.pop("proposal", None)
        t["review"] = False
    d["channel"] = eta_tools.channel(m,d.get("channel"))
    # A future promise in the dictated message is not a request to attach a file now.
    attachment_instruction = re.sub(r"\b(?:we|I) (?:will|can) (?:attach|enclose)\b[^.!?]*", "", m, flags=re.I) if t.get("wait")=="body" else m
    attached = eta_tools.ATTACH.search(m)
    if attached and not eta_tools.ATTACH.search(attachment_instruction):
        attached = None
    if re.search(r"\b(?:without (?:the |an? )?attachment|remove (?:the |that )?attachment)\b",m,re.I):
        d.pop("attachment",None)
    elif attached:
        d["attachment"]=attached[2] or attached[1]
        m=(m[:attached.start()]+m[attached.end():]).rstrip(" ,.")
    elif re.search(r"\b(?:attach|enclose)(?:ing|ed)?\b",attachment_instruction,re.I):
        return ask(t,"attachment","Which saved invoice or estimate PDF should I attach? You can also say “without the attachment”.")
    if d["channel"]=="sms" and (kind=="send" or d.get("attachment") or d.get("cc") or re.search(r"\bcc\b",m,re.I)):
        return ask(t,"channel","Text supports the service message only. Say email to include the attachment or CC.")
    if kind == "send":
        doc_type = "invoice" if re.search(r"\b(?:invoice|JS\d{5,})\b",m+" "+d.get("attachment",""),re.I) else d.get("doc_type","estimate")
        d["doc_type"]=doc_type
        docs = [
            r
            for r in request.app.state.documents_store.list_documents(job_id=job["id"])
            if r.get("type") == doc_type and r.get("job_id") == job["id"]
        ]
        numbers = list(dict.fromkeys(r["number"] for r in docs if r.get("number")))
        ref = re.search(r"\b(?:RE|JS)\d{5,}\b", m+" "+d.get("attachment",""), re.I)
        number = (
            ref[0].upper()
            if ref
            else d.get("number") or (numbers[0] if len(numbers) == 1 else "")
        )
        if not number or number not in numbers:
            return ask(
                t,
                "number",
                f"Which saved {doc_type} should I send? "
                + (
                    ", ".join(numbers)
                    if numbers
                    else f"This job has no saved {doc_type} yet."
                ),
            )
        recipients = re.findall(r"[\w.+-]+@[\w.-]+\.[a-z]{2,}", m, re.I)
        if recipients:
            if len(recipients) != 1 or re.search(r"\bcc\b", m, re.I):
                return ask(
                    t,
                    "recipient",
                    "For multiple To or CC addresses, use the saved document’s email review. For chat, give one saved To address.",
                )
            d["recipient"] = recipients[0]
        p = mail.propose(
            request,
            doc_type,
            number,
            {"to": [d["recipient"]]} if d.get("recipient") else None,
        )["proposal"]
        t["proposal"] = p["id"]
        d.update(number=number, to=p["to"])
        if p["requires_office_review"] and request.state.auth_role == "tech":
            t["finished"] = True
            return f"Submitted {number} for office review. Review {p['id']}."
        return review(
            t,
            "\n".join(
                filter(
                    None,
                    [
                        "Send " + p["filename"] + " to " + p["to"],
                        "CC: " + p["cc"] if p.get("cc") else "",
                        p["subject"],
                        p.get("text") or "",
                    ],
                )
            ),
        )
    if request.state.auth_role != "office_admin":
        raise HTTPException(
            403, "PDS office-admin access is required for scheduler email updates."
        )
    recipient = next(
        (
            job.get(k)
            for k in ("email", "contact_email", "customer_email")
            if job.get(k)
        ),
        None,
    )
    if d["channel"]=="sms":
        phones=list(dict.fromkeys(job[k] for k in ("mobile","cell_phone","contact_phone","phone","customer_phone") if job.get(k)))
        if not phones:
            raise HTTPException(409,"Save a contact phone number on the ticket first.")
        from app.services.pds_sms_consent import normalize_number
        try:
            numbers={normalize_number(phone) for phone in phones}
        except ValueError:
            return ask(t,"recipient","Check the saved phone numbers on the ticket before texting.")
        if len(numbers)>1 or re.search(r"(?:\d[ .()-]*){10}",m):
            return ask(t,"recipient","Confirm the single intended mobile number on the ticket before texting.")
        recipient=phones[0]
    if not recipient:
        raise HTTPException(409, "Save a contact email on the ticket first.")
    from app.services import moses_schedule_lookup as schedule
    from datetime import date

    address_pattern = r"[\w.+-]+@[\w.-]+\.[a-z]{2,}"
    copy = re.search(r"\b(?:cc|copy)\s+(?:(?:me|myself)\b(?:\s*\(\s*(" + address_pattern + r")\s*\))?|(" + address_pattern + r"))", m, re.I)
    if copy:
        own = notify.sender_email(request)
        requested = copy[1] or copy[2] or own
        if not own or requested.casefold() != own.casefold():
            return ask(t, "cc", "I need your saved staff email to copy you. Check the email on your employee profile.")
        d["cc"] = own
        m = (m[:copy.start()] + m[copy.end():]).strip(" ,.")
    addresses = re.findall(address_pattern, m, re.I)
    if any(a.casefold() != recipient.casefold() for a in addresses):
        return ask(t, "recipient", "I can send to the saved contact on this ticket. Say “use the saved contact” or update the ticket.")
    saved_contact = re.fullmatch(r"use[d]? (?:the )?saved contact[.!]?", m, re.I)
    envelope_only = bool(copy and re.fullmatch(r"(?:yes|ok|okay)?(?:\s*and)?", m, re.I) or saved_contact)
    specified = labelled(m, {"message": "body", "body": "body"})
    direct = re.search(r"\b(?:saying|tell (?:the customer|them|him|her)|let(?:ting)? (?:the customer|them|him|her) know|notify (?:the customer|them) that)\s+(?:that\s+)?(.+)$", m, re.I)
    ref = t.get("schedule_ref") or {}
    day = ref.get("day")
    date_label = date.fromisoformat(day).strftime("%A, %B %d").replace(" 0", " ") if day else ""
    body = specified.get("body") or (direct[1] if direct else "")
    if not body and schedule.notification_site(m):
        clause = re.search(r"\bthat\s+(.+)$", m, re.I)
        body = clause[1] if clause else ""
    if not body and t.get("wait") == "body" and not envelope_only:
        body = m
    from app.services import moses_service_email as service_email
    previous_body=d.get("body","")
    if previous_body and service_email.STYLE.fullmatch(m) and d["channel"] == "email":
        envelope_only = True
        body = ""
    if not envelope_only:
        body=eta_tools.wording(m,body,previous_body)
        if not body and not previous_body:
            from app.services.moses_spoken_office import extract_update
            excerpt=t.get("spoken_fields",{}).get("body") or extract_update(m)
            if excerpt and excerpt in m:
                body=eta_tools.wording(m,excerpt,"")
    requested_stop=eta_tools.STOP.search(body)
    if day and requested_stop and (requested_stop[1] or requested_stop[2]).lower() not in {"first","one","1"}:
        num=eta_tools.ORDERS[(requested_stop[1] or requested_stop[2]).lower()]
        visit=next((r for r in schedule.visits(request,day,ref["scope"]) if [r["id"],r["visit_id"]]==ref.get("selected")),{})
        if visit.get("visit_order")!=num or visit.get("tentative"):
            d.pop("body",None)
            return ask(t,"body",f"The calendar shows {job['customer']} as {visit.get('visit_label') or 'unassigned'}. What timing should the customer receive?")
    if body and day and re.search(r"\bfirst (?:job|stop)\b", body, re.I):
        visit = next((r for r in schedule.visits(request, day, ref["scope"])
                      if [r["id"], r["visit_id"]] == ref.get("selected")), {})
        if visit.get("visit_order") != 1 or visit.get("tentative"):
            d.pop("body", None)
            return ask(t, "body", f"The calendar shows {job['customer']} (#{job['job_number']}) on {date_label} as {visit.get('visit_label') or 'unassigned'}{' (tentative)' if visit.get('tentative') else ''}. What timing should the customer receive?")
        if re.fullmatch(r"\s*(?:they['’]re|they are|you are|we are|it['’]s|your service visit is)\s+(?:scheduled|on the schedule)\s+for\s+(?:(?:tomorrow|today)\s+(?:morning\s+)?)?(?:the |our )?first (?:job|stop)[.?!]*", body, re.I):
            body = f"Your service visit is scheduled for {date_label}. You’re our first stop of the day."
    if body:
        body = re.sub(r"^(?:it['’]s|it is|we['’]re) scheduled\b", "Your service visit is scheduled", body.strip(), flags=re.I)
        if date_label:
            spoken_slot = re.fullmatch(r"Your service visit is scheduled (?:for|at)\s+(\d{1,2}(?::\d{2})?)\s*([ap])\.?m\.?\s+(today|tomorrow|yesterday)\.?",body,re.I)
            if spoken_slot and schedule.day_from(spoken_slot[3]) == day:
                body = f"Your service visit is scheduled for {date_label} at {spoken_slot[1]} {spoken_slot[2].upper()}M."
            else:
                def exact_day(match):
                    return date_label if schedule.day_from(match[0]) == day else match[0]
                body = schedule.DAY.sub(exact_day, body)
        d["body"] = body[:1].upper() + body[1:]
    elif not envelope_only and re.search(r"\b(?:heading (?:there|over)|en route|on (?:our|my|the) way)\b", m, re.I):
        eta = re.search(r"\b(?:in|about|around|at)\s+(?:\d[\d:.]*|one|two|three|four|five|ten|twenty|thirty)(?:\s*(?:minutes?|hours?|am|pm))?",m,re.I)
        d["body"] = "Our technician is on the way" + (" and expects to arrive " + eta[0] if eta else "") + "."
    elif not d.get("body") and date_label and re.search(r"\bschedul\w*\b", m, re.I):
        selected = next((r for r in schedule.visits(request, day, ref["scope"]) if [r["id"],r["visit_id"]] == ref.get("selected")), {})
        if selected and not selected["tentative"]:
            slot = selected["visit_time"]
            when = " at " + datetime.strptime(slot, "%H:%M").strftime("%I:%M %p").lstrip("0") if slot else ""
            d["body"] = f"Your service visit is scheduled for {date_label}{when}."
    if not d.get("body"):
        return ask(t, "body", "What would you like me to tell the customer?")
    note = d["body"]
    drafting_notice = ""
    if d["channel"] == "email":
        note,drafting_notice = service_email.draft(d,m)
        if not note.strip() or len(note) > 1530:
            return ask(t,"body","Please give me a shorter service summary for the customer email.")
    receipt_note = ("\n\n"+drafting_notice) if drafting_notice else ""
    if d.get("attachment"):
        doc_type="invoice" if re.search(r"invoice|^JS",d["attachment"],re.I) else "estimate"
        candidates=[r["number"] for r in request.app.state.documents_store.list_documents(job_id=job["id"]) if r.get("job_id")==job["id"] and r.get("type")==doc_type and r.get("number")]
        specified_number=re.search(r"\b(?:RE|JS)\d{5,}\b",m+" "+d["attachment"],re.I)
        number=specified_number[0].upper() if specified_number else candidates[0] if len(candidates)==1 else ""
        if number not in candidates:
            return ask(t,"number","Choose one saved "+doc_type+" on this job: "+(", ".join(candidates) or "none available")+". Or say “without the attachment”.")
        recipients={"to":[recipient]}
        if d.get("cc"):
            recipients["cc"]=[d["cc"]]
        p=mail.propose(request,doc_type,number,recipients,service_note=note)["proposal"]
        t.update(proposal=p["id"],delivery_service="pdf")
        d.update(number=number,to=p["to"])
        return review(t,"Email "+p["to"]+"\nCC: "+str(p.get("cc") or "none")+"\nAttachment: "+p["filename"]+"\n"+p["subject"]+"\n"+p["text"]+receipt_note)
    if d["channel"]=="sms":
        p=sms.propose(request,job["id"],recipient,"Priority Door Systems: "+d["body"])["proposal"]
        t.update(proposal=p["id"],delivery_service="sms")
        d["to"]=p["phone"]
        return review(t,"Text "+p["phone"]+" · "+job["customer"]+"\n"+p["message"])
    t["delivery_service"]="email"
    polished = (d.get("drafted_email") or {}).get("source") == d["body"] and d.get("exact_email") != d["body"]
    customer_message = "Hello,\n\n"+note+service_email.SIGNATURE if polished else "Priority Door Systems: "+note
    p = notify.propose(
        request,
        job["id"],
        recipient,
        "eta" if re.search(r"way|heading|arriv", d["body"], re.I) else "custom",
        "Service update · Job #" + str(job["job_number"]),
        customer_message,
        cc=d.get("cc",""),
    )["proposal"]
    t["proposal"] = p["id"]
    d["to"] = recipient
    return review(
        t, "Email " + p["recipient"] + ("\nCC: " + p["cc"] if p.get("cc") else "") + "\n" + p["subject"] + "\n" + p["message"] + receipt_note
    )


def estimate(request, t, m, job, commit):
    from app.services import moses_pds_document_drafts_613 as drafts
    from app.routers.documents import DocCreate
    from app.services import moses_pds_document_sources_613 as sources

    admin = request.state.auth_role == "office_admin"
    d = t["fields"]
    if commit:
        if t.get("draft"):
            row = drafts.issue_chat_estimate(
                request, t["draft"], t["draft_version"], t["id"]
            )
        else:
            request.state.moses_user_inputs = t["inputs"]
            request.state.moses_document_human_details = t.get("human", {})
            built = sources.build_staff_estimate(request, job, d)
            if built["missing_fields"] or built["editor"] != t.get("reviewed_editor"):
                raise HTTPException(
                    409,
                    "Estimate details or pricing changed. Review the estimate again.",
                )
            payload = DocCreate(
                **built["editor"], date=office_today().isoformat()
            ).model_dump()
            row = request.app.state.documents_store.create_pdf(
                "estimate", payload, command_id=t["id"]
            )
        return f"Saved estimate {row['number']} on job #{job['job_number']}. Say “send this proposal” to review the email."
    parsed = labelled(
        m,
        {"scope": "scope", "work": "scope", "terms": "terms", "reference": "reference"},
    )
    wait = t.get("wait", "")
    if wait == "scope" and "scope" not in parsed:
        parsed["scope"] = m
    elif not d.get("scope") and not parsed.get("scope"):
        found = re.search(
            r"\b(?:to\s+)((?:repair|replace|adjust|install|furnish)\b[^.;]+)", m, re.I
        )
        if found:
            parsed["scope"] = found[1]
        elif len(m.split()) > 6:
            parsed.update(snippets(m, ["scope"]))
    if wait == "terms" and not parsed.get("terms"):
        parsed["terms"] = m
    numeric = {
        "labor_hours": r"(\d+(?:\.\d+)?)\s*(?:labor )?(?:hours?|hrs?)",
        "trip_quantity": r"(\d+(?:\.\d+)?)\s*trips?",
        "fuel_quantity": r"(\d+(?:\.\d+)?)\s*fuel",
        "freight_amount": r"(?:freight|shipping)\s*[:=]?\s*\$?(\d+(?:\.\d+)?)",
        "tax_rate": r"(\d+(?:\.\d+)?)\s*%",
    }
    v = digits(m)
    human = {}
    for key, pattern in numeric.items():
        x = re.search(pattern, v)
        if x:
            parsed[key] = float(x[1])
        elif re.search(
            r"\b(?:no|without|zero|0) "
            + {
                "labor_hours": "labor",
                "trip_quantity": "trips?",
                "fuel_quantity": "fuel",
                "freight_amount": "(?:freight|shipping)",
                "tax_rate": "tax",
            }[key]
            + r"\b",
            v,
        ):
            parsed[key] = 0
        elif wait == key and re.fullmatch(r"\$?\d+(?:\.\d+)?%?[.!]?", v):
            parsed[key] = float(v.strip("$%.!"))
            human[key] = parsed[key]
    if re.search(r"\bcrew\b|\b2 tech", v):
        parsed["labor_type"] = "crew"
    elif re.search(r"\bsingle\b|\b1 tech", v):
        parsed["labor_type"] = "single"
    if (
        re.search(r"\b(?:no|without) (?:parts|materials)\b", v)
        or wait == "parts"
        and v in ("none", "none.")
    ):
        parsed["parts"] = []
        human["parts"] = []
    elif wait == "parts" or re.search(r"\b(?:part[s]?|qty|quantity)\b|\d\s*x\s+", v):
        candidates = part_in(request, m)
        if len(candidates) == 1:
            qty = re.search(r"\b(?:qty|quantity)\s*[:=]?\s*(\d+)|\b(\d+)\s*[x×]\s*", v)
            if qty:
                row = candidates[0]
                quantity = int(qty[1] or qty[2])
                prior = [p for p in d.get("parts", []) if p["part_id"] != row["id"]]
                parsed["parts"] = prior + [{"part_id": row["id"], "quantity": quantity}]
                human["parts"] = parsed["parts"]
    d.update(parsed)
    request.state.moses_user_inputs = [m]
    request.state.moses_document_human_details = human
    if admin:
        if t.get("draft"):
            r = drafts.update_draft(request, t["draft"], t["draft_version"], parsed)
        else:
            r = drafts.prepare(request, "estimate", job["id"], d)
        draft = r["draft"]
        t.update(draft=draft["id"], draft_version=draft["version"])
        t["draft_card"] = {
            k: draft.get(k)
            for k in (
                "id",
                "version",
                "document_type",
                "job_number",
                "job_id",
                "customer",
                "summary",
                "missing_fields",
            )
        }
    else:
        t["human"] = {
            **{k: v for k, v in t.get("human", {}).items() if k not in parsed},
            **human,
        }
        request.state.moses_user_inputs = t["inputs"]
        request.state.moses_document_human_details = t["human"]
        draft = sources.build_staff_estimate(request, job, d)
        t["reviewed_editor"] = draft["editor"]
    missing = draft["missing_fields"]
    if missing:
        label = missing[0]
        slots = [
            ("proposed work", "scope", "What work should the estimate cover?"),
            (
                "select exact",
                "parts",
                "What catalog part number and quantity should I include? Say “2 × PART-NUMBER” or “no parts”.",
            ),
            ("labor setup", "labor_type", "Single technician or crew?"),
            ("labor hours", "labor_hours", "How many labor hours?"),
            ("trip quantity", "trip_quantity", "How many trips?"),
            ("fuel quantity", "fuel_quantity", "How many fuel charges?"),
            ("freight amount", "freight_amount", "What’s the freight amount?"),
            ("applicable sales tax", "tax_rate", "What sales tax percentage applies?"),
            ("payment terms", "terms", "What payment terms should I use?"),
        ]
        for prefix, key, question in slots:
            if label.lower().startswith(prefix):
                return ask(
                    t, key, f"Estimate draft · Job #{job['job_number']}. " + question
                )
        return ask(t, "details", "The saved draft still needs: " + label + ".")
    editor = draft["editor"]
    items = editor["items"]
    rate = editor["tax_rate"]
    subtotal = sum(i["qty"] * i["rate"] for i in items)
    tax = (
        sum(i["qty"] * i["rate"] for i in items if i.get("taxable", True)) * rate / 100
    )
    lines = [
        f"Save an estimate for {editor['customer']} · Job #{job['job_number']}?",
        editor["address"],
        editor["work"],
    ]
    lines.extend(
        f"{i['qty']:g} × {i['description']} @ \u0024{i['rate']:,.2f}" for i in items
    )
    lines.extend(
        [
            f"Subtotal \u0024{subtotal:,.2f} · tax {rate:g}% (\u0024{tax:,.2f}) · total \u0024{subtotal + tax:,.2f}",
            editor["terms"],
        ]
    )
    return review(t, "\n".join(lines))


def advance(request, t, m, pointer, commit):
    kind = t["kind"]
    if kind in OFFICE_DOCUMENT_TASKS and not can_view_prices(request):
        raise HTTPException(403, DOCUMENT_ACCESS)
    if kind=="purchase_order":
        stock_request = re.search(r"\b(?:for (?:the |our )?(?:shop stock|van stock|warehouse stock|stockroom|stock)|(?:shop|van|warehouse) stock|(?:no|without (?:a )?) job(?: ticket)?|stock order)\b", m, re.I)
        if not t.get("job") and (t.get("stock_order") or stock_request and not re.search(r"\b\d{4}-\d+\b",m)):
            from app.services.moses_office_documents import advance as document
            t["stock_order"]=True
            return document(request,t,m if t.get("wait")!="job" else " ".join(t["inputs"]),None,commit)
    if kind == "stock":
        return stock(request, t, m, commit)
    if kind == "form" and (t.get("helper") or not t.get("job")):
        from app.services.moses_assisting_tech import resolve
        helper = resolve(request,t,m,pointer)
        if helper is not None:
            job, question = helper
            if not job:
                return question
            if not commit and not t.get("fields",{}).get("technician_name"):
                m = t["inputs"][0]
            return completion(request,t,m,job,commit)
    was_waiting = t.get("wait") == "job"
    if t.get("job") and t.get("schedule_ref"):
        from app.services.moses_schedule_lookup import current_target
        if not current_target(request, t):
            if t.get("proposal") and kind in ("update","send"):
                cancel_proposal(request, t)
            t["finished"] = True
            return "That visit has moved or its assignment has changed. Please select the visit again."
    if commit:
        job = request.app.state.calendar_store.get_job(t["job"])
        if not visible_job(request, job):
            raise HTTPException(403, "You no longer have access to this job.")
    else:
        if kind == "send" and not t.get("job") and not pointer:
            reference = re.search(r"\b(?:RE|JS)\d{5,}\b", m, re.I)
            if reference:
                docs = [
                    r
                    for r in request.app.state.documents_store.list_documents()
                    if str(r.get("number")).upper() == reference[0].upper()
                    and r.get("type") in {"estimate","invoice"}
                ]
                if len(docs) == 1:
                    pointer = docs[0].get("job_id")
        selector=m
        if kind=="form" and not t.get("job"):
            from app.services import moses_schedule_lookup as schedule
            from app.services.moses_visit_moves import NAMED_DATE, parse_day
            # Resolve the technician's stated day against assigned visits, including
            # additional visit days. A spelled-out date may include a weekday.
            def named_day(match):
                return parse_day(match[0],"source") or match[0]
            pattern=r"(?:(?:"+"|".join(schedule.WEEK)+r"),?\s+)?(?:"+NAMED_DATE.pattern+r")"
            selector=re.sub(pattern,named_day,m,flags=re.I)
            if pointer and schedule.DAY.search(selector) and re.search(r"\b(?:this|current|open) (?:job|ticket)\b",selector,re.I):
                active=request.app.state.calendar_store.get_job(pointer)
                if not visible_job(request,active):
                    return ask(t,"job","Which assigned visit should I use? Give me its job number and date.")
                if not schedule.NUMBER.search(selector):
                    selector += " job #"+str(active.get("job_number") or "")
                pointer=""
            if NAMED_DATE.search(selector):
                return ask(t,"job","Which visit date should I use? Give me the date as YYYY-MM-DD.")
        job, question = find_job(request, t, selector, pointer)
        if kind=="form" and job and t.get("schedule_ref",{}).get("selected"):
            t["fields"]["date"]=t["schedule_ref"]["day"]
        if not job:
            return question + (" For inventory, say “shop stock”." if kind=="purchase_order" else "")
        if was_waiting:
            # Disambiguation replies identify the visit; they are not customer-facing prose.
            m = t["inputs"][0] if kind == "update" else " ".join(t["inputs"])
    if kind in {"invoice","purchase_order"}:
        from app.services.moses_office_documents import advance as document
        return document(request,t,m,job,commit)
    if kind == "form":
        return completion(request, t, m, job, commit)
    if kind == "estimate":
        return estimate(request, t, m, job, commit)
    return correspondence(request, t, m, job, commit)
