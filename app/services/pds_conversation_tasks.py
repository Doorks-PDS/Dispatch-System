"""PDS conversational actions. Only a human reply to the current review can commit it."""

import hashlib
import json
import os
import re
import uuid
from datetime import date, timedelta
from pathlib import Path

from fastapi import HTTPException
from app.services.pds_roles import can_view_prices
from app.services import moses_dispatch_request as dispatch_request, moses_visit_moves as moves
from app.services import moses_schedule_lookup as schedule
from app.services.file_transaction import file_transaction, atomic_write_text
from app.services import moses_office_dialogue as dialogue
from app.services.pds_sick_leave import directory, office_today

OFFICE = {"office", "office_admin"}
ROLES = OFFICE | {"tech", "lead", "hybrid"}
OFFICE_DOCUMENT_TASKS = {"estimate", "invoice", "purchase_order", "send", "job_documents",
                         "qb_reference", "sales_tax", "tax_calculation", "supplier_quotes"}
DOCUMENT_ACCESS = "Office access is required for these documents. Submit a completion or recommendation form for the office to review."
YES = re.compile(
    r"(?:yes|yeah|yep|yup|sure|ok(?:ay)?|confirm(?:ed)?|approve(?:d)?|go ahead|do it|looks good|please (?:do|send|save)|save(?: it)?|send(?: it)?|file(?: it)?|record(?: it)?|submit(?: it)?)(?:[, ]+(?:confirm|please|go ahead|do it|send it|save it|record it|submit it|file it|that's right))*[.! ]*",
    re.I,
)
NUMBERS = dict(
    zip("zero one two three four five six seven eight nine ten".split(), range(11))
)
WEEK = "monday tuesday wednesday thursday friday saturday sunday".split()


def clean(message):
    return " ".join(message.strip().replace("’", "'").split())


def digits(message):
    return re.sub(
        r"\b(" + "|".join(NUMBERS) + r")\b",
        lambda m: str(NUMBERS[m[0]]),
        message.lower(),
    )


def language_fields(instructions, message):
    from app.services.moses_agent import enabled

    if not os.getenv("OPENAI_API_KEY") or not enabled("pds"):
        return {}
    try:
        from openai import OpenAI

        client = OpenAI(timeout=6.0, max_retries=0)
        result = client.chat.completions.create(
            model=os.getenv("DOORKS_MOSES_MODEL", "gpt-4.1-mini"),
            messages=[
                {"role": "system", "content": instructions},
                {"role": "user", "content": message},
            ],
            response_format={"type": "json_object"},
        )
        values = json.loads(result.choices[0].message.content)
        return values if isinstance(values, dict) else {}
    except Exception:
        return {}


def suggested_intent(message):
    # The language interpreter has no write tools. General inquiries use the existing agent.
    if len(message.split()) < 4:
        return "", {}
    question = bool(re.match(r"^(who|what|how|why|when|list|show|check|is|are|did|does)\b",message,re.I))
    proposed = language_fields(
        "Return JSON with kind. Identify a direct request to perform exactly one PDS task. "
        "sick means reporting an actual sick absence, form means filing field completion paperwork, "
        "schedule means assigning named staff to a visit. estimate means creating an estimate, send means sending an existing proposal, update means sending a customer update, "
        "catalog means appending requested wording or search terms to the description of an existing master catalog part, not editing an estimate line. stock means receiving parts or loading a van. crew means an instruction to tell the whole team of assigned staff their daily itinerary or reminding the team of their schedule. Distinguish internal crew from a customer ETA. Use none for questions, negations, hypothetical, informational or unrelated requests. "
        "invoice means drafting a job invoice for completed work, purchase_order means preparing a supplier order, move means moving an existing visit. business_email means drafting standalone correspondence or asking a supplier for pricing. Use send for issuing an existing customer document and update for a scheduled customer ETA. research is a question about a public product or manufacturer manual. accounting covers the general accounting hub. sales_tax summarizes saved jobsite tax or reviews missing jobsite information. tax_calculation calculates tax on a stated taxable amount. employee_activity shows monthly document and field activity by employee. supplier_quotes is a question about tickets needing supplier pricing. Recognize these from meaning, including indirect conversational requests. Use none when more than one independent action is requested. For a move provide site, source_day and destination_day as exact excerpts only when the caller identifies each unambiguously. For a customer update provide body as the exact message clause including any conditions, exclusions or uncertainty. ticket_detail edits a specific job status, job description, office notes, jobsite address or an existing estimate/invoice reference on a ticket. A request to prepare a new document uses its own task. ticket_po sets an incoming customer PO reference on a dispatch, ticket_contact replaces its saved site contact. Use update for messaging a contact. personal_timecard records a field employee shift, including office staff entering hours for a named technician, lead or hybrid employee, and personal_leave requests my own days off. reception_intake means turning a reported service call or incoming email into an unassigned dispatch ticket. reminder_notes means preparing per-person instructions for scheduled visits, optionally reviewing the resulting crew reminders. supplier_bill means filing an incoming supplier bill or invoice in accounts payable. Never choose an identity, date or recipient or infer approval.",
        message,
    )
    kind=proposed.get("kind")
    allowed={"sick","form","estimate","send","update","stock","crew","catalog","schedule","move","invoice","purchase_order","research","accounting","sales_tax","tax_calculation","employee_activity","supplier_quotes","business_email"}
    allowed.update({"reception_intake","reminder_notes","supplier_bill","ticket_detail","ticket_po","ticket_contact","personal_timecard","personal_leave"})
    if kind not in allowed or (question and kind not in {"research","accounting","sales_tax","tax_calculation","employee_activity","supplier_quotes"}):
        return "", {}
    fields={key:value.strip() for key in ("site","source_day","destination_day","body") if
            isinstance(value:=proposed.get(key),str) and 0<len(value.strip())<=500 and value in message}
    return kind,fields


from app.services import moses_document_request as document_request


def intent(message):
    creation = document_request.explicit_kind(message)
    if creation:
        return creation
    from app.routers.timeoff import holiday_command
    if holiday_command(message):
        return "holiday"
    from app.services import pds_service_history, moses_ticket_pair, moses_pds_accounts
    from app.services.moses_reception_intake import COMMAND, is_call_relay
    if is_call_relay(message):
        return "reception_intake"
    if COMMAND.match(message) and not re.match(r"^(?:please )?open (?:the |this |that )?(?:job|ticket|dispatch)\b", message, re.I):
        return "reception_intake"
    from app.services import moses_calendar_queue, moses_ticket_selection, moses_crew_change
    if moses_crew_change.instruction(message):
        return 'schedule'
    if moses_ticket_selection.query(message) is not None:
        return "dispatch_board"
    calendar_intent = moses_calendar_queue.intent(message)
    if calendar_intent:
        return calendar_intent
    if moves.is_move(message):
        return "move"
    from app.services import catalog_requests
    if catalog_requests.create(message):
        return 'new_part'
    if catalog_requests.replacement(message):
        return 'catalog'
    if re.match(r"^(?:(?:please|could you|can you|I (?:want|need) to|need to)\s+)*(?:add|edit|update|change|append)\b",message,re.I) and re.search(
            r"\b(?:parts? list|catalog (?:part|item)|[\w.-]*\d[\w.-]* (?:[a-z]+ ){0,3}part)\b",message,re.I
    ) and not re.search(r"\b(?:job|invoice|estimate|purchase order|new part|stock|price|quantity)\b",message,re.I):
        return "catalog"
    read = dialogue.intent(message)
    if read:
        return read
    affirmative = not re.search(r"\b(?:what if|unless|don't|do not|how do|if we|if i)\b",message,re.I)
    if affirmative:
        doc=re.search(r"\b(?:draft|create|make|prepare|generate)\s+(?:me\s+)?(?:a |an |the )?(invoice|estimate|quote)\b",message,re.I)
        if doc and re.search(r"\b(?:job|completion form|recommendation form)\b",message,re.I):
            return "invoice" if doc[1].lower()=="invoice" else "estimate"
        if re.search(r"\b(?:upload|attach|scan)\s+(?:a |the |this |my )?(receipt|packing slip)\b",message,re.I):
            return "delivery" if "packing slip" in message.lower() else "receipt_intake"
        if not catalog_requests.OTHER.search(message) and re.search(r"\b(?:add|create|make|register)\s+(?:a |the )?new (?:catalog )?part\b",message,re.I):
            return "new_part"
    history_kind = pds_service_history.kind(message)
    if history_kind:
        return history_kind
    from app.services import moses_reminder_notes
    from app.services import moses_dispatch_board
    if moses_dispatch_board.matches(message):
        return 'dispatch_board'
    if moses_reminder_notes.matches(message):
        return 'reminder_notes'
    if moses_ticket_pair.commands(message):
        return "ticket_pair"
    if moses_pds_accounts.export_kind(message):
        return "report_csv"
    if moses_pds_accounts.BILL.search(message):
        return "supplier_bill"
    from app.services.moses_spoken_office import office_intent
    from app.services.moses_pds_intake import detect
    from app.services.moses_business_mail import matches as business_email_request, history_request
    from app.services import moses_ticket_fields, moses_personal_time
    edit = moses_ticket_fields.intent(message) or moses_personal_time.intent(message)
    if edit:
        return edit
    if history_request(message):
        return "mail_history"
    if business_email_request(message):
        # Use the saved job contact when the caller explicitly identifies the ticket.
        if (re.search(r"\b(?:contact|customer)\b", message, re.I)
                and re.search(r"\b(?:this|that|the current|the open)\s+(?:job|ticket|visit)\b", message, re.I)
                and not re.search(r"\b(?:vendor|supplier|invoice|estimate|purchase order|quote)\b|@", message, re.I)):
            return "update"
        return "business_email"
    from app.services.moses_data_center import intent as report_intent
    direct = report_intent(message) or detect(message) or office_intent(message)
    if direct:
        return direct
    s = re.sub(r"^(?:hey[, ]+)?moses[, ]+", "", message.lower())
    if moves.is_move(s):
        return "move"
    if dispatch_request.is_assignment(s) or dispatch_request.NOTE_COMMAND.match(s):
        return "schedule"
    if re.search(
        r"\b(?:what if|don't|do not|who is|who's|what is|did we|already|if someone|maybe|how do|can i|balance|history|policy|list|show me)\b",
        s,
    ):
        return ""
    if (re.search(r"\b(?:add|include|append|put|update|edit|change|mention|tag)\b",s)
            and re.search(r"\b(?:description|search terms?|keywords?)\b",s)
            and not re.search(r"\b(?:line item|scope of work|job description|estimate description|invoice description)\b",s)
            and (re.search(r"\b(?:catalog|part|model|sku|manufacturer)\b",s)
                 or re.search(r"\b[a-z]+[- ]?\d+",s))):
        return "catalog"
    if re.search(r"\b(?:sick|ill|called out|calling out|(?:is|are) out (?:today|tomorrow|yesterday))\b", s) and not re.search(
        r"\b(?:isn't|not|wasn't|if|were|who|why)\b", s
    ):
        if not re.match(r"^(?:was|is|are|did|has)\b", s):
            return "sick"
    if (re.search(r"\b(?:remind|notify|send|text|email|update|tell|share)\b",s)
        and re.search(r"\b(?:schedules?|itinerar(?:y|ies)|assignments?|routes?)\b",s)
        and re.search(r"\b(?:everyone|everybody|crew|team|staff|guys|techs|technicians|leads|employees)\b",s)
        and not re.search(r"\b(?:customers?|clients?|except|only|excluding|besides)\b",s)):
        return "crew"
    if re.search(r"\b(?:send|email)\b.*\b(?:proposal|estimate|quote|re\d{3,})\b", s):
        return "send"
    if schedule.DAY.search(s) and schedule.notification_site(s) and re.search(r"\b(?:send|notify|email|update|prepare|draft)\b", s):
        return "update"
    if re.search(r"\b(?:update|tell|notify|let|email|text|message)\b", s) and re.search(
        r"\b(?:customer|client|heading|on (?:our|my|the) way|en route|eta)\b", s
    ):
        return "update"
    if re.search(
        r"\b(?:help me(?: with)?|complete|do|create|fill|file|write|finish|start|prepare|submit|record|need|make)\b",
        s,
    ) and re.search(r"\b(?:completion|recommendation) (?:form|report|paperwork)\b", s):
        return "form"
    if re.search(
        r"\b(?:prepare|draft|make|build|put together|create|write|generate|need|help me with|work up)\b",
        s,
    ) and re.search(r"\b(?:estimate|quote|proposal)\b", s):
        return "estimate"
    if re.search(
        r"\b(?:receive[d]?|receiving|load(?:ed)?|restock(?:ed)?|put|add|transfer(?:red)?)\b",
        s,
    ) and re.search(
        r"\b(?:van|warehouse|inventory|stock|delivery|shipment|parts?)\b", s
    ):
        return "stock"
    return ""


def ask(task, field, question):
    task.update(wait=field, review=False)
    return question


def review(task, description):
    task.update(wait="", review=True)
    return (
        description + "\nReply yes to confirm, tell me what to change, or say cancel."
    )


def employee(request, message, mine=False):
    from app.routers.pds_scheduling import _current_employee_id

    staff = directory(request)
    if mine:
        emp_id = _current_employee_id(request, request.state.auth_user)
        return next((e for e in staff if e["id"] == emp_id), None), []

    def found(name):
        return re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", message, re.I)

    rows = [e for e in staff if found(e["name"])] or [
        e for e in staff if found(e["name"].split()[0])
    ]
    return (rows[0] if len(rows) == 1 else None), [e["name"] for e in rows]


def visible_job(request, job, person=None):
    if not job or request.state.auth_role not in ROLES:
        return False
    if can_view_prices(request):
        return True
    emp = person if person is not None else employee(request, "", True)[0]
    ids = [job.get("assigned_lead_id")]
    for field in ("assigned_employee_ids", "assigned_technician_ids"):
        ids.extend(job.get(field) or [])
    return bool(emp and (emp["id"] in ids or any(emp["id"] in visit.get("employee_ids", []) for visit in job.get("schedule_visits", []))))


def find_job(request, task, message, pointer):
    store = request.app.state.calendar_store
    # A ticket pointer can select a new task, but cannot silently retarget a pending task.
    from app.services.pds_spoken_reference import job_number, street_key
    message = job_number(message) or message
    number = schedule.NUMBER.search(message)
    explicit_open = pointer and re.search(r"\b(?:this|current|open) (?:job|ticket)\b",message,re.I)
    if not explicit_open and not task.get("job") and (
        schedule.DAY.search(message) or (not number and task.get("schedule_ref"))
    ):
        row, prompt = schedule.task_reference(request, task, message)
        if not row:
            return None, ask(task, "job", prompt)
        pointer = row["id"]
        job = store.get_job(pointer)
        if not visible_job(request, job):
            return None, ask(task, "job", "That visit is no longer available. Which visit should I use?")
        task["job"] = job["id"]
        return job, ""
    if number:
        job = store.get_by_job_number(number[1])
    elif task.get("job") or pointer:
        job = store.get_job(task.get("job") or pointer)
        # An explicitly different customer takes precedence over the open ticket.
        if (
            not task.get("job")
            and job
            and (street_key(message) or re.search(
                r"\b(?:job|ticket|estimate|quote|proposal|form|update) (?:at|for) (?!this\b|the current\b|me\b)",
                message,
                re.I,
            ))
        ):
            job = None
    else:
        job = None
    if not job and not number and not task.get("job"):
        street = street_key(message)
        person = {} if request.state.auth_role in OFFICE else (employee(request, "", True)[0] or {})
        visible = [row for row in store.list_jobs() if visible_job(request, row, person)]
        named = [row for row in visible if row.get("customer") and re.search(
            r"(?<!\w)" + re.escape(row["customer"]) + r"(?!\w)", message, re.I)]
        options = named
        if street:
            options = [row for row in (named or visible) if street_key(row.get("address") or "") == street]
            if not options:
                return None, ask(task, "job", f"I couldn’t match {street} to a ticket. What’s the job number?")
        if len(options) == 1:
            job = options[0]
        elif len(options) > 1:
            return None, ask(
                task,
                "job",
                "Which ticket?\n" + "\n".join(
                    f"- #{j.get('job_number')} · {j.get('address') or 'Address unavailable'} · {j.get('date') or 'Undated'}"
                    for j in sorted(options, key=lambda row: row.get("date") or "", reverse=True)[:6]),
            )
    if not visible_job(request, job):
        if pointer or number:
            prompt = "Which visit on your schedule? Give me a day, customer, or job number you can access."
        else:
            prompt = "Which visit is this for? You can give me the customer, day, or job number."
            if task["kind"] == "estimate":
                prompt += " For a new estimate, say “no job ticket”."
        return None, ask(task, "job", prompt)
    if task.get("job") and task["job"] != job["id"]:
        return None, ask(
            task,
            "job",
            "This task is for a different ticket. Say cancel to start a new task.",
        )
    task["job"] = job["id"]
    return job, ""


def date_range(text, initial=True):
    today = office_today()
    iso = re.findall(r"\b\d{4}-\d\d-\d\d\b", text)
    rel = re.findall(
        r"\b(today|tomorrow|yesterday|" + "|".join(WEEK) + r")\b", text.lower()
    )
    if re.search(
        r"\b(next|last|half|hours?|weeks?|months?|mornings?|afternoons?|throughout|multiple|several)\b|(?<!\d)\d{1,2}/\d",
        text,
        re.I,
    ):
        return None, None
    try:
        if iso and rel:
            return None, None
        if iso:
            dates = [date.fromisoformat(v) for v in iso]
        else:
            offsets = {"today": 0, "tomorrow": 1, "yesterday": -1}
            dates = [
                today
                + timedelta(
                    days=offsets[v]
                    if v in offsets
                    else (WEEK.index(v) - today.weekday()) % 7
                )
                for v in rel
            ]
        if len(dates) > 2:
            return None, None
        if not dates and not (initial or re.search(r"\b\d+ days?\b", digits(text))):
            return None, None
        if not dates and re.search(
            r"\b(jan\w*|feb\w*|mar(?:ch)?|apr\w*|may|jun\w*|jul\w*|aug\w*|sep\w*|oct\w*|nov\w*|dec\w*)\b",
            text,
            re.I,
        ):
            return None, None
        start = dates[0] if dates else today
        end = dates[-1] if dates else start
        count = re.search(r"\b(\d{1,3}) days?\b", digits(text))
        if count and len(dates) < 2:
            end = start + timedelta(days=int(count[1]) - 1)
        if end < start or (end - start).days > 365:
            return None, None
        return start.isoformat(), end.isoformat()
    except ValueError:
        return None, None


def callout_people(request, task, message, commit):
    """Resolve all named staff before offering one batch confirmation."""
    state=task["fields"]
    if request.state.auth_role not in OFFICE:
        if state.get("callout"):raise HTTPException(403,"Office access required for crew absences.")
        return None
    subjects=re.match(r"^(?:(?:hey )?moses[, ]+)?(?P<names>.+?)\s+(?:(?:are|is|were|was) (?:out(?: sick)?|sick|ill)|called out|are calling out)\b",message,re.I)
    if subjects and subjects["names"].casefold() in {"i","we","they","you","who"}:subjects=None
    if not state.get("callout") and (not subjects or (not re.search(r",|\band\b|&",subjects["names"],re.I) and subjects["names"].casefold() not in {"steve","steven","stephen"})):
        return None
    roster=directory(request)
    if not commit:
        if subjects:
            names=re.split(r"\s*(?:,\s*(?:and\s+)?|\band\b|&)\s*",subjects["names"],flags=re.I)
            state["callout"]={"people":[],"missing":[]}
        elif task.get("wait")=="who" and state["callout"]["missing"]:
            names=[message.strip()]
            state["callout"]["missing"].pop(0)
        else:
            names=[]
        group=state["callout"]
        for raw in filter(None,names):
            words=re.findall(r"[\w'-]+",raw.casefold())
            if not words:continue
            def matches(person):
                parts=re.findall(r"[\w'-]+",person["name"].casefold())
                aliases={"steve","steven","stephen"}
                if len(words)>1 and words[1:]!=parts[1:]:return False
                if words[0]==parts[0] or words[0] in aliases and parts[0] in aliases:return True
                # A missing letter in a dictated first name requires an exact surname.
                if len(words)==1 or min(len(words[0]),len(parts[0]))<4:return False
                long,short=sorted((words[0],parts[0]),key=len,reverse=True)
                return len(long)==len(short)+1 and any(long[:i]+long[i+1:]==short for i in range(len(long)))
            hits=[person for person in roster if matches(person)]
            if len(hits)==1:
                if hits[0] not in group["people"]:group["people"].append(hits[0])
            else:
                group["missing"].append({"name":raw,"choices":[person["name"] for person in hits]})
        if subjects or task.get("wait")=="dates" or not state.get("dates") or re.search(r"\b(today|tomorrow|yesterday)\b|\d{4}-\d{2}-\d{2}",message,re.I):
            a,b=date_range(message, bool(subjects))
            state["dates"]=[a,b] if a else None
        if group["missing"]:
            issue=group["missing"][0]
            return ask(task,"who",f'Which employee did you mean by “{issue["name"]}”? '+(", ".join(issue["choices"]) or "Please give their full name."))
        if not state["dates"]:
            return ask(task,"dates","Which date or range should I record for this crew?")
    group=state["callout"]
    if group["missing"] or not group["people"] or not all(p in roster for p in group["people"]):
        raise HTTPException(409,"The employee list changed. Review the crew before recording sick time.")
    a,b=state["dates"]
    label=", ".join(p["name"] for p in group["people"])+" · "+a+(" through "+b if b!=a else "")
    if not commit:return review(task,"Record sick time for "+label+"?")
    results=request.app.state.timeoff_store.record_sick_batch(group["people"],a,b,request.state.auth_user["id"],approved=True)
    return f'Sick time recorded for {label}. {sum(1 for _,created in results if created)} new or updated.'


def sick(request, t, m, commit):
    batch=callout_people(request,t,m,commit)
    if batch is not None:return batch
    d = t["fields"]
    office = request.state.auth_role in OFFICE
    if not commit:
        self_ref = (
            bool(
                re.search(
                    r"\b(?:i'm|im|i am|i was|i feel|i called|i need|myself|my sick)\b",
                    m,
                    re.I,
                )
            )
            or m.lower() in ("i", "my", "mine", "me", "myself", "for me", "yes, me")
            or bool(
                re.search(
                    r"\b(?:mark|record|put) me (?:down |as )?(?:out|sick)\b", m, re.I
                )
            )
        )
        person, names = (
            employee(request, m, self_ref) if office or self_ref else (None, [])
        )
        if not office and not self_ref and not d.get("person"):
            return ask(
                t,
                "who",
                "You can request your own sick time. Is this for you? Reply “me” or cancel.",
            )
        if person:
            d.update(person=person, self_selected=self_ref)
            d.pop("choices", None)
        if names and not person:
            d.pop("person", None)
            d["choices"] = names
        if (
            not d.get("dates")
            or re.search(
                r"\b(today|tomorrow|yesterday|days?|through|until|"
                + "|".join(WEEK)
                + r")\b|\d{4}-|\d/\d",
                m,
                re.I,
            )
            or t.get("wait") == "dates"
        ):
            a, b = date_range(
                m, not t.get("wait") and not re.search(r"\bwas\b", m, re.I)
            )
            d["dates"] = [a, b] if a else None
        if not d.get("person"):
            if t.get("wait") == "who" and not names:
                options = (
                    sorted(e["name"] for e in directory(request)) if office else []
                )
                return ask(
                    t,
                    "who",
                    "I couldn’t match that name to an active PDS employee. "
                    + (
                        "You can say “me” or choose " + ", ".join(options[:12]) + "."
                        if options
                        else "Say “me” to use your login."
                    ),
                )
            return ask(
                t,
                "who",
                "Which employee is out sick? "
                + (
                    "Please use the full name: " + ", ".join(d["choices"])
                    if d.get("choices")
                    else ""
                ),
            )
        if not d.get("dates"):
            return ask(
                t,
                "dates",
                "Which date or range? You can say tomorrow or give start and end dates as YYYY-MM-DD.",
            )
    person = d["person"]
    a, b = d["dates"]
    eligible = (
        employee(request, "", True)[0] == person
        if d.get("self_selected") or not office
        else person in directory(request)
    )
    if not eligible:
        raise HTTPException(403, "Your access to this employee has changed.")
    status = "approved" if office else "pending"
    if commit and d["status"] != status:
        raise HTTPException(409, "Your role changed. Start a fresh sick request.")
    d["status"] = status
    label = person["name"] + " · " + a + (" through " + b if a != b else "")
    if not commit:
        return review(
            t,
            (
                "Record approved sick time on the schedule"
                if office
                else "Request sick time for office approval"
            )
            + " — "
            + label
            + "?",
        )
    row, created = request.app.state.timeoff_store.record_sick(
        person["id"],
        person["name"],
        a,
        b,
        request.state.auth_user["id"],
        approved=office,
    )
    return (
        "Recorded" if created else "Already recorded"
    ) + f" {label}. {row['status'].capitalize()} sick leave · request {row['id']}."


def conversation_file(request, thread):
    actor = request.state.auth_user.get("id")
    if not actor:
        raise HTTPException(403, "Sign in with your PDS staff account")
    key = hashlib.sha256((str(actor) + "\0" + thread).encode()).hexdigest()
    return Path(request.app.state.data_dir) / "moses_conversations" / (key + ".json")


def has_handoff(request, thread):
    path = conversation_file(request,thread)
    return path.exists() and bool(json.loads(path.read_text()).get("handoff"))


def handle(request, payload):
    ctx = payload.task_context
    m = clean(payload.message)
    if (
        request.session.get("active_platform") != "pds"
        or request.state.auth_role not in ROLES
        or not ctx
    ):
        return None
    path = conversation_file(request,ctx.thread)
    from app.services import moses_spoken_office as spoken
    upload = getattr(ctx,"attachment_id","")
    original = m
    fingerprint = original + ("\0"+upload if upload else "")
    edits = getattr(ctx,"draft_edits",{})
    if edits:
        if original != "Review my changes" or not ctx.version or upload:
            raise HTTPException(422,"Submit field changes for review.")
        fingerprint += "\0"+json.dumps(edits,sort_keys=True)
    m = re.sub(r"(?:[\s,.;!?]+(?:mo(?:ses|sesson|seson)|nosy|mosey|mozza)\s*[,،]?\s+send (?:the |my |this )?message(?:[, .!?]+send message)*[ .!?]*)$", "", m, flags=re.I).strip()
    schedule_tail = schedule.NEXT_VISITS.search(m)
    compound = bool(schedule_tail and schedule_tail.start() and re.search(
        r"\b(?:completion|recommendation) (?:paperwork|form|report)\b", m[:schedule_tail.start()], re.I))
    if compound:
        m = re.sub(r"(?:[\s,.!?;]+(?:and|also|then))*[\s,.!?;]*$", "", m[:schedule_tail.start()], flags=re.I)
    voice_command = original if compound else m  # Keep confirmation tied to the complete spoken instruction.
    m = spoken.own_words(m)
    m = spoken.leading_hesitations(m)
    if not m or spoken.quoted_only(m):
        return {"answer":"What would you like me to do with that message? For example, ask me to draft an estimate or update the contact.", "workspace":"pds"}
    if upload:
        from app.services.moses_chat_files import read
        read(request,upload,ctx.thread)
    from app.services import pds_office_review, moses_work_list as work_list
    steps=work_list.split(m,intent) if not upload else []
    next_step=bool(work_list.NEXT.fullmatch(m))
    clear_queue=bool(work_list.CLEAR.fullmatch(m))
    if steps:
        m=steps[0][1]
    office_reply = pds_office_review.answer(request, m, upload)
    from app.services import pds_service_history as service_history
    detail = service_history.detail_question(m) if not steps and not upload else ""
    kind = "ticket_evidence" if detail else ("office_lookup" if office_reply else intent(m) or ("attachment" if upload else ""))
    from app.services import moses_office_handoff as handoff
    handoff_start = not upload and not steps and not edits and handoff.opening(m)
    if kind == "form" and not schedule.DAY.search(m) and re.search(r"\bmy (first|second|third|fourth|fifth) (?:job|stop|visit)\b",m,re.I):
        m = "Today, " + m
    if handoff_start:
        kind = "office_handoff"
    semantic_fields = {}
    interpreted = False
    dated_lookup = not kind and schedule.lookup_intent(m)
    possible_change = dated_lookup and re.search(r"\b(?:let's|can we|could we|would you|instead|isn't going to work)\b",m,re.I)
    if not path.exists() and dialogue.CANCEL.fullmatch(m) and not payload.action_context:
        return {"answer":"There’s no active chat task to cancel.","task_version":0}
    if not path.exists() and not kind and not (next_step or clear_queue) and (not dated_lookup or possible_change):
        kind,semantic_fields = suggested_intent(m)
        interpreted = True
    if not path.exists() and not kind and not dated_lookup:
        if next_step or clear_queue:
            return {"answer":"There are no queued requests in this chat.","task_version":0}
        if not ctx.version and YES.fullmatch(original) and not payload.action_context:
            return {"answer":"There’s no chat task waiting for approval.","task_version":0}
        if ctx.version:
            return {
                "answer": "This task is unavailable for the signed-in account. Start a new chat.",
                "task_version": 0,
            }
        return None
    with file_transaction(path):
        state = (
            json.loads(path.read_text())
            if path.exists()
            else {"version": 0, "receipts": {}}
        )
        schedule_changed = False
        priced = can_view_prices(request)
        def replay(saved):
            # Legacy receipts can contain amounts in plain text, even without a document card.
            if not priced and state.get("office_access") is not False:
                raise HTTPException(403, "Start a new chat to refresh your access.")
            if saved.get("private_accounting"):
                from app.routers.accounting_ledger import guard
                guard(request, "pds")
            if saved.get("crew_previews") or saved.get("dispatch_office"):
                from app.services.pds_crew_reminders import guard
                guard(request)
            return saved

        previous = state["receipts"].get(ctx.turn)
        if previous:
            if previous["input"] != fingerprint:
                raise HTTPException(409, "This message ID was already used")
            return replay(
                previous["response"]
                if previous["response"]["task_version"] == state["version"]
                else state["last"]
            )
        if ctx.version != state["version"]:
            return replay(state["last"]) if state.get("last") else {
                "answer": "Start a fresh conversation.",
                "task_version": 0,
            }
        state["office_access"] = priced
        t = state.get("task")
        if not priced and t and (t["kind"] in OFFICE_DOCUMENT_TASKS or t.get("delivery_service") == "pdf"):
            raise HTTPException(403, "Start a new chat to refresh your access.")
        if edits:
            from app.services import moses_draft_card
            moses_draft_card.apply(t,edits,request)
            kind = t["kind"]
            m = ""
        # While composing a customer email, factual jobsite observations can mention
        # deliveries, dates, addresses or estimates without requesting a second task.
        email_observation = bool(not steps and t and t["kind"]=="update" and t.get("wait")=="body" and
            re.match(r"^(?:the |our |your |both |we (?:found|checked|could|did|didn.t|have|will|are|were|need|can|measured|confirmed|documented|installed)|there (?:is|are|was)|a |an |one |water |rain )", m, re.I))
        if email_observation:
            kind="update"
        queue=state.setdefault("work_list",[])
        def queue_reply(text, details=None):
            state["version"]+=1
            response={"answer":text,"task_version":state["version"],"workspace":"pds"}
            if t:
                response["active_task"]=True
                if spoken.decision(t):
                    response["task_decision"]=spoken.decision(t)
            elif queue:
                response["task_choices"]=[{"label":"Start "+work_list.label(queue[0]["kind"]), "text":"next task"}]
            response.update(details or {})
            state["last"]=response
            state["receipts"][ctx.turn]={"input":fingerprint,"response":response}
            state["receipts"]=dict(list(state["receipts"].items())[-12:])
            atomic_write_text(path,json.dumps(state,ensure_ascii=False))
            return response
        if not upload and not edits and not steps and (handoff_start or not t and state.get("handoff")):
            result = handoff.handle(request,m,state.get("handoff") or {})
            if result:
                reply, memo = result
                state["handoff"] = memo
                if t:
                    state.setdefault("paused", {})[t["kind"]] = t
                    choices = reply.setdefault("task_choices", [])
                    choices.append({"label":"Resume "+t["kind"].replace("_"," "), "text":"resume "+t["kind"]})
                    t = state["task"] = None
                if memo.get("selected"):
                    state["last_job"] = memo["selected"]
                    state.pop("service_history",None)
                # Never replay office data after a role change.
                reply["dispatch_office"] = True
                return queue_reply(reply["answer"],reply)
            state.pop("handoff",None)
        if t and t["kind"] == "invoice" and not upload and not edits and not t.get("review"):
            from app.services import moses_invoice_selection
            selection = moses_invoice_selection.followup(request, t, m)
            if isinstance(selection, dict):
                return queue_reply(selection["answer"], selection)
            if selection:
                m, kind = selection, "invoice"
                t.pop("standalone", None)
        if clear_queue:
            count=len(queue)
            queue.clear()
            return queue_reply(f"Cleared {count} queued request(s).")
        if next_step:
            if t:
                return queue_reply("Finish or cancel the current request first. Your other requests are still queued.")
            if not queue:
                return queue_reply("There are no queued requests in this chat.")
            step=queue.pop(0)
            if step["day"]!=office_today().isoformat() and re.search(r"\b(?:today|tomorrow|yesterday|next|this week)\b",step["text"],re.I):
                return queue_reply("The dispatch day changed. Please restate this request with its intended date: "+step["text"])
            kind,m=step["kind"],step["text"]
            ctx=ctx.model_copy(update=step["context"])
        if steps:
            if len(queue)+len(steps)-1>12:
                return queue_reply("Finish or clear the queued requests before adding this group.")
            pointer={key:getattr(ctx,key,"") for key in ("job_id","visit_id","part_id")}
            queue.extend({"kind":k,"text":text,"day":office_today().isoformat(),"context":pointer} for k,text in steps[1:])
        if not t and state.get("last_read") == "qb_reference" and dialogue.FOLLOWUP_DOC.fullmatch(m):
            kind = "qb_reference"
        if t and t["kind"]=="dispatch_board":
            from app.services.moses_dispatch_board import COVERAGE, NEXT_ROW
            if t["fields"].get("ticket_search") or t["fields"].get("reviewed_ticket"):
                if kind in {"","move","schedule","calendar_placement","crew"}:
                    kind="dispatch_board"
            if COVERAGE.search(m) or NEXT_ROW.fullmatch(m.strip()):
                kind="dispatch_board"
        if t and t["kind"] == "reception_intake":
            from app.services.moses_reception_intake import REVISIT, correction
            if correction(m) or REVISIT.fullmatch(m):
                kind = "reception_intake"
        if not t and not kind and state.get("document_lookup") and re.match(r"^(?:actually[, ]+)?(?:I meant|use|try|no[, ]+use)\s+",m,re.I):
            day = schedule.day_from(m)
            previous_doc = state["document_lookup"]
            if day and re.fullmatch(r"(?:actually[, ]+)?(?:I meant|use|try|no[, ]+use)\s+(?:"+schedule.DAY.pattern+r")(?:[, ]+(?:the )?(?:earlier|later|previous) visit)?[.!? ]*",m,re.I):
                kind = previous_doc["kind"]
                m = "Draft an "+kind+" for the "+previous_doc["customer"]+" job on "+day
        # Explicit conversation controls take precedence over canned schedule/date interpretations.
        if not t and state.get("paused") and re.fullmatch(r"(?:(?:please|okay|yeah)[, ]+)*(?:resume|continue|pick up|go back to|return to) (?:what we were doing|where we left off|(?:the|my) (?:other|previous|last) (?:task|request|draft))[.!?]*",m,re.I):
            pending = state["paused"]
            if len(pending) != 1:
                names = [dialogue.TASK_NAMES.get(k,k.replace("_"," ")) for k in pending]
                return queue_reply("Which request should I resume? "+", ".join(names)+".")
            m = "resume "+next(iter(pending))
            kind = ""
        prior_history = state.get("service_history") or {}
        if prior_history and not kind and re.search(r"\b(?:how many|what|when|how much)\b",m,re.I) and (
                service_history.FOLLOW.search(m) or re.fullmatch(r"(?:and )?(?:(?:what|how much) was the (?:estimate|quote|price)(?: for that)?|how many (?:doors|openings)(?: did we (?:test|service))?)[?.! ]*",m,re.I)):
            kind = "service_history"
            if not service_history.FOLLOW.search(m):
                m += " for that job"
        if kind in {"office_lookup","service_history","ticket_evidence","holiday"}:
            if kind=="holiday":
                from app.routers.timeoff import holiday_review
                answer=holiday_review(request,m)
            elif kind=="ticket_evidence":
                pointer=ctx.job_id or ("" if prior_history else state.get("last_job",""))
                answer,memo=service_history.read_ticket_details(request,m,prior_history,pointer,detail)
                state["service_history"]=memo
            elif kind=="service_history":
                answer, memo=service_history.lookup(request,m,prior_history,ctx.job_id)
                state["service_history"]=memo
            else:
                answer=office_reply
            if t:
                state.setdefault("paused",{})[t["kind"]]=t
                state["task"]=None
                answer["task_choices"]=[{"label":"Resume "+t["kind"].replace("_"," "),"text":"resume "+t["kind"]},
                                        {"label":"Cancel previous task","text":"dismiss paused "+t["kind"]}]
            state["version"]+=1
            answer.update(task_version=state["version"],workspace="pds",read_only=True)
            # Subsequent retries must recheck access before displaying current business records.
            saved={"answer":"Repeat the lookup to refresh the records.","workspace":"pds","task_version":state["version"]}
            state["last"]=saved
            state["receipts"][ctx.turn]={"input":fingerprint,"response":saved}
            state["receipts"]=dict(list(state["receipts"].items())[-12:])
            atomic_write_text(path,json.dumps(state,ensure_ascii=False))
            return answer
        # A technician can describe moving hardware while dictating completed work.
        if (t and t["kind"] == "form" and t.get("wait") in {"tech_notes", "recommendations"}
                and kind == "move" and re.match(r"^(?:(?:we|i) )?(?:moved|shifted|relocated) (?:the |a |an |both )?(?:overhead stop|door|closer|strike|hinge|pivot|header|frame|bracket|lock|rail|arm|sensor|stop)\b", m, re.I)):
            kind = "form"
        if t and t["kind"]=="dispatch_board" and (not kind or kind in {"schedule","reminder_notes","crew"}):
            kind="dispatch_board"
        if t and t["kind"] in {"crew","reminder_notes"}:
            from app.services import moses_reminder_notes as notes
            if t["kind"]=="crew" and (kind=="reminder_notes" or (not kind or kind in {"stock","schedule"}) and
                    notes.clauses(m, notes._people(request))[0]):
                t["kind"]="reminder_notes"
                t.update(review=False,wait="")
                kind="reminder_notes"
            elif t["kind"]=="reminder_notes" and (not kind or kind in {"crew","schedule","stock"} or
                    t.get("wait")=="board_names" and (not kind or re.search(r"\btech(?:nician)?s?\s+(?:\d|one|two|three|four|five|six|seven|eight)\b",m,re.I)) or
                    t.get("wait") in {"visit","name"} and re.fullmatch(r"[\w #.-]{1,64}",m)):
                kind="reminder_notes"
        if t and t["kind"] == kind and kind in {"ticket_detail","ticket_po","ticket_contact"}:
            t = None
        if t and t["kind"]==kind=="form" and re.search(r"\b(?:completion|recommendation) (?:form|report)\b",m,re.I) and schedule.NUMBER.search(m):
            t=None
        if t and t["kind"] == "business_email":
            from app.services.moses_business_mail import draft_correction
            if draft_correction(m):
                kind = "business_email"
            elif kind == "business_email":
                t = None
        if t and t["kind"] in {"ticket_pair","supplier_bill"} and upload and kind in {"attachment","ticket_detail","ticket_po","ticket_contact"}:
            kind=t["kind"]
        if t and t["kind"]=="supplier_bill" and t.get("wait")=="details" and re.search(r"(?:supplier\s*[:=]|bill\s*#|total\s*\$)", m, re.I):
            kind=t["kind"]
        if t and t["kind"]==kind=="delivery" and not upload and re.match(
                r"^(?:hey[, ]+)?(?:i |we |a new |another |the new )",m,re.I):
            from app.services.moses_pds_intake import DELIVERY
            if DELIVERY.search(m) and not re.search(r"\b(?:actually|correction|same|this slip)\b",m,re.I):
                t=None
        if t and t["kind"]=="business_email" and upload and kind=="attachment":
            kind="business_email"
        if t and t["kind"]=="delivery" and upload and kind=="attachment":
            kind="delivery"
        from app.services import pds_spoken_estimate as field_estimate
        previous_answer=state.get("last", {}) if priced else {}
        if priced and not t and not upload and re.fullmatch(r"(?:reopen|open|show)(?: me)? (?:the |my )?field estimate", m, re.I):
            previous_answer=state.get("field_estimate",{})
            if previous_answer:
                m="open estimate"
        card_kind="invoice" if previous_answer.get("standalone_invoice") else "estimate"
        last_card=previous_answer.get("standalone_"+card_kind)
        names="invoice" if card_kind=="invoice" else "(?:estimate|quote)"
        reopen=re.fullmatch(r"(?:please )?(?:open|show|review)(?: me)? (?:the |that |my )?"+names+r"(?: draft)?[.!?]?",m,re.I)
        revision = re.fullmatch(r"(?:please )?(?:change|set|update|correct) (?:the )?(customer(?: name)?|(?:site )?address|terms|scope)(?: (?:to|is)|:)\s+(.+)", m, re.I)
        revision = revision or re.fullmatch(r"(?:the |jobsite |site )?(address|terms)(?: is| are|:)\s+(.+)",m,re.I)
        augmented = spoken.refine_scope(m,last_card["scope"]) if last_card and not kind else None
        edit = None
        if not t and last_card and card_kind=="estimate" and not upload and request.state.auth_role in OFFICE:
            edit = field_estimate.followup(m, previous_answer)
        if not t and last_card and (reopen or revision or augmented or edit) and request.state.auth_role in OFFICE:
            card = edit or dict(last_card)
            if edit:
                augmented = None
            if augmented:
                card["scope"]=augmented
            if revision:
                field = revision[1].lower()
                key = "customer" if field.startswith("customer") else "address" if "address" in field else "terms" if field == "terms" else "scope"
                card[key] = revision[2].strip()
                if key == "customer":
                    card.pop("email",None)
                if key == "scope":
                    card.pop("check_work",None)
            if card.get("scope") != last_card.get("scope"):
                card.pop("selected_part",None)
                card.pop("skip_parts",None)
            answer = {"answer": "\n".join(filter(None, [f"{card_kind.title()} draft for {card['customer']}", card.get("address"), card["scope"]])),
                      "standalone_"+card_kind: card, "reopen_"+card_kind: bool(reopen),
                      "workspace": "pds", "task_version": state["version"]+1, "navigation": [], "matches": []}
            if card_kind=="estimate":
                from app.services import pds_estimate_intake as intake
                details = previous_answer.get("estimate_review") if reopen and not card.get("field_draft") else None
                answer["estimate_review"] = details or intake.review_details(request, card)
                answer["answer"] = intake.summary(card, answer["estimate_review"])
                if card.get("field_draft"):
                    field_estimate.offer(answer)
                    state["field_estimate"] = answer
            state.update(last=answer, version=answer["task_version"])
            state["receipts"][ctx.turn] = {"input": fingerprint, "response": answer}
            state["receipts"] = dict(list(state["receipts"].items())[-12:])
            atomic_write_text(path, json.dumps(state, ensure_ascii=False))
            return answer
        recent = previous_answer.get("document_drafts") or []
        if not t and recent and recent[0].get("document_type") in {"invoice","purchase_order"} and re.match(
            r"^(?:actually[, ]+|(?:please )?(?:change|set|make that|make it|use|add|correct)\b)", m, re.I
        ) and (not kind or kind == recent[0]["document_type"]):
            from app.services import moses_pds_document_drafts_613 as drafts
            saved=drafts.get_draft(request,recent[0]["id"])["draft"]
            if saved["version"] != recent[0]["version"] or saved["state"]!="draft":
                return {"answer":"This draft changed. Open its latest version before editing it.", "workspace":"pds"}
            t={"kind":saved["document_type"],"id":uuid.uuid4().hex,"inputs":[],
               "fields":dict(saved["details"]),"job":saved["job_id"],"existing":recent[0],
               "stock_order":saved["document_type"]=="purchase_order" and not saved["job_id"]}
            kind=t["kind"]
        if t and t["kind"] == kind == "update" and not email_observation and schedule.notification_site(m):
            # A newly addressed message starts a fresh envelope, even in the same thread.
            if t.get("proposal"):
                cancel_proposal(request, t)
            t = None
            state.pop("schedule", None)
        move_correction = (t and t["kind"] == "move" and re.fullmatch(
            r"(?:please )?(?:schedule|move|reschedule) (?:it|that visit) (?:for|to) (.+)", m, re.I))
        if move_correction:
            kind = ""
        from app.services import moses_crew_change
        if t and t["kind"] == kind == "schedule" and (moses_crew_change.instruction(m) or dispatch_request.is_assignment(m) or dispatch_request.NOTE_COMMAND.match(m)):
            # A complete new command supersedes the prior crew, order and shortlist.
            t = None
        if not t and not kind and not interpreted and possible_change:
            kind,semantic_fields=suggested_intent(m)
            interpreted=True
        lookup = not kind and schedule.lookup_intent(m, state.get("schedule"))
        answering_email = t and t["kind"] == "update" and re.match(r"^(?:tell|let|say|message|body)\b",m,re.I)
        schedule_answer = t and t["kind"] in {"calendar_placement", "warranty_callback", "schedule", "move", "return_visit", "skills", "personal_leave", "personal_timecard", "ticket_po", "ticket_contact", "ticket_account", "ticket_detail", "employee_activity"} and not re.match(r"^(?:who|what|where|show|list|is|does)\b", m, re.I)
        if t and t["kind"]=="dispatch_board" and (kind=="dispatch_board" or t["fields"].get("ticket_search")):
            schedule_answer=True
        if t and t.get("standalone") and t.get("wait") and not re.match(r"^(?:what|who|show|when|list)\b",m,re.I):
            schedule_answer=True
        if t and t.get("wait")=="job" and (schedule.DAY.search(m) or not re.match(r"^(?:who|what|where|show|list)\b",m,re.I)):
            schedule_answer=True
        if lookup and not dialogue.WHY.fullmatch(m) and not dialogue.RECAP.fullmatch(m) and not dialogue.CANCEL.fullmatch(m) and not answering_email and not schedule_answer and (not t or t.get("wait") != "job" or not schedule.DAY.search(m) and not state.get("schedule")):
            answer, memo = schedule.lookup(request, m, state.get("schedule"))
            state["schedule"] = memo
            state["last_job"] = (memo.get("selected") or [""])[0]
            if t:
                state.setdefault("paused",{})[t["kind"]]=t
                state["task"]=None
                answer["answer"] += "\nYour pending task is still open."
                answer["task_choices"]=[{"text":"resume "+t["kind"],"label":"Resume "+t["kind"].replace("_"," ")},{"text":"dismiss paused "+t["kind"],"label":"Cancel paused task"}]
            state["version"] += 1
            answer.update(task_version=state["version"], workspace="pds", navigation=[], read_only=True)
            state["last"] = answer
            state["receipts"][ctx.turn] = {"input": fingerprint, "response": answer}
            state["receipts"] = dict(list(state["receipts"].items())[-12:])
            atomic_write_text(path, json.dumps(state, ensure_ascii=False))
            return answer
        if not t and not kind and not interpreted and path.exists() and not dialogue.CANCEL.fullmatch(m):
            kind,semantic_fields = suggested_intent(m)
        resume = dialogue.resume_kind(m, state.get("paused", {}))
        dismiss=re.fullmatch(r"dismiss paused ([a-z_]+)[.!]?",m,re.I)
        if dismiss and dismiss[1] in state.get("paused",{}):
            old=state["paused"].pop(dismiss[1])
            if old.get("proposal") and old["kind"] in {"send","update"}:
                cancel_proposal(request,old)
            answer={"answer":"Canceled the paused "+dismiss[1].replace("_"," ")+" task.","workspace":"pds","task_version":state["version"]+1}
            if t:
                answer.update(active_task=True)
                if spoken.decision(t):
                    answer["task_decision"]=spoken.decision(t)
            state.update(last=answer,version=answer["task_version"])
            state["receipts"][ctx.turn]={"input":fingerprint,"response":answer}
            state["receipts"]=dict(list(state["receipts"].items())[-12:])
            atomic_write_text(path,json.dumps(state,ensure_ascii=False))
            return answer
        resuming = bool(resume)
        repeat = bool(t and re.fullmatch(r"(?:(?:answer|repeat|show)(?: me)? (?:the |your )?last question|(?:wait[, ]+)?what (?:did you (?:ask|need)|were you asking)(?: me)?(?: again)?|(?:can you )?ask (?:me )?that again)[.!? ]*",m,re.I))
        why = bool(t and dialogue.WHY.fullmatch(m))
        recap = bool(t and (why or dialogue.RECAP.fullmatch(m)))
        if resuming or repeat or recap:
            target=state["paused"][resume] if resuming else t
            if not priced and target and (target["kind"] in OFFICE_DOCUMENT_TASKS or target.get("delivery_service") == "pdf"):
                raise HTTPException(403, DOCUMENT_ACCESS)
            if target and target["kind"]=="supplier_bill":
                from app.routers.accounting_ledger import guard
                guard(request,"pds")
            if target and target.get("owner_role",request.state.auth_role)!=request.state.auth_role:
                return queue_reply("Your office access changed. Cancel this request and open it again.")
            if target and target["kind"] in {"dispatch_board","calendar_placement","calendar_queue_list"}:
                from app.routers.pds_scheduling import _dispatcher
                _dispatcher(request)
            if resuming:
                if t and t.get("proposal") and t["kind"] in {"update","send"}:
                    cancel_proposal(request,t)
                    t.pop("proposal",None)
                    t.update(review=False,last_question="What would you like the email to say?")
                if t:
                    state["paused"][t["kind"]]=t
                t=state["paused"].pop(resume)
                state["task"]=t
            answer={"answer":t.get("last_question") or "What would you like to change?", "workspace":"pds","task_version":state["version"]+1,"matches":[],"navigation":[]}
            if t["kind"] in {"calendar_placement","calendar_queue_list"}:
                answer["dispatch_office"]=True
            if why and t.get("wait"):
                answer["answer"]=dialogue.reason(t)+"\n"+answer["answer"]
            elif recap and t["kind"]=="reception_intake" and t.get("wait"):
                supplied = [str(t["fields"][key]) for key in ("customer","address","contact","job_notes") if t["fields"].get(key)]
                if supplied:
                    answer["answer"]="So far: "+" · ".join(supplied)+".\n"+answer["answer"]
            elif recap and t.get("review"):
                answer["answer"]="Here’s what you’re reviewing. I’ll wait for your confirmation.\n"+answer["answer"]
            answer["active_task"]=True
            if spoken.decision(t):
                answer["task_decision"]=spoken.decision(t)
            state.update(last=answer,version=answer["task_version"])
            state["receipts"][ctx.turn]={"input":fingerprint,"response":answer}
            state["receipts"]=dict(list(state["receipts"].items())[-12:])
            atomic_write_text(path,json.dumps(state,ensure_ascii=False))
            return answer
        # "No email yet" and customer details can look like a ticket update.
        if (t and t.get("standalone") and t["kind"] == "estimate" and not upload
                and t.get("wait") in {"standalone_customer","standalone_scope"}
                and kind in {"update","ticket_detail","ticket_contact","ticket_account"}
                and (field_estimate.NAME.search(m) or field_estimate.SITE.search(m) or field_estimate.WORK.search(m))
                and not re.match(r"^(?:please )?(?:update|send|email|change|edit|notify)\b",m,re.I)):
            kind = "estimate"
        switched = bool(t and kind and kind != t["kind"] and not re.match(r"^(?:scope|work|message|notes)\s*:",m,re.I))
        if switched:
            previous_kind=t["kind"]
            if t.get("proposal") and t["kind"] in ("update","send"):
                cancel_proposal(request,t)
                t.pop("proposal",None)
                t.update(review=False, last_question="Review the message and recipients again before sending.")
            state.setdefault("paused",{})[t["kind"]]=t
            t=None
        cancel = bool(dialogue.CANCEL.fullmatch(m))
        mail_draft_id = None
        mail_matches = []
        invoice_editor = None
        followup_offer = None
        standalone_card = None
        office_card = None
        sources = []
        navigation = []
        report_only = False
        updated_job = None
        show_filed_schedule = False
        paperwork_changed = False
        changed_part = None
        calendar_office=False
        bill_private=False
        ticket_view=None
        preview_rows=[]
        csv_download=""
        choices=[]
        evidence=""
        update_yes = t and t["kind"] in {"ticket_detail","ticket_contact","ticket_po"} and re.fullmatch(
            r"yes[, ]+(?:please )?update (?:it|the ticket|the job)[.! ]*",original,re.I)
        confirm = bool(YES.fullmatch(spoken.leading_hesitations(voice_command)) or update_yes) and t and t.get("review") and not upload
        if cancel:
            state.pop("last_read",None)
            state.pop("document_lookup",None)
        if cancel and not t and not payload.action_context:
            text="There’s no active chat task to cancel."
            if state.get("paused"):
                text+=" Paused: "+", ".join(dialogue.TASK_NAMES.get(k,k.replace("_"," ")) for k in state["paused"])+"."
            return queue_reply(text)
        if t and cancel:
            if t.get("proposal") and t["kind"] in ("update", "send"):
                cancel_proposal(request, t)
            answer = "Canceled the chat task."
            t = None
        else:
            if not t:
                if not kind:
                    if YES.fullmatch(m) and not payload.action_context:
                        return {
                            "answer": "There’s no chat task waiting for approval.",
                            "task_version": state["version"],
                        }
                    return None
                t = {"kind": kind, "id": uuid.uuid4().hex, "fields": {}, "inputs": [], "owner_role":request.state.auth_role}
                if semantic_fields:
                    t["spoken_fields"]=semantic_fields
                if kind in {"form","estimate","send","update","purchase_order","invoice"} and state.get("schedule") and (
                    not schedule.DAY.search(m) and not schedule.NUMBER.search(m) and re.search(r"\b(?:this|that|it|first|second|third|those|the (?:job|visit|stop))\b", m, re.I)
                    and not ctx.job_id
                ):
                    t["schedule_ref"] = dict(state["schedule"])
            elif not confirm and not kind and not repeat and re.match(
                r"^(?:what (?:is|are|time)|what.s|who is|show me|list |how (?:do|many|is)|what jobs|can you (?:tell|show) me|where is)\b",
                m,re.I
            ):
                state.setdefault("paused",{})[t["kind"]]=t
                answer={"side_question":original,"answer":"Your previous task is paused.","task_version":state["version"]+1,
                        "task_choices":[{"text":"resume "+t["kind"],"label":"Resume "+t["kind"].replace("_"," ")},{"text":"dismiss paused "+t["kind"],"label":"Cancel paused task"}]}
                state.update(task=None,last=answer,version=answer["task_version"])
                state["receipts"][ctx.turn]={"input":fingerprint,"response":answer}
                state["receipts"]=dict(list(state["receipts"].items())[-12:])
                atomic_write_text(path,json.dumps(state,ensure_ascii=False))
                return answer
            if compound and t["kind"]=="form":
                t["show_schedule"]=True
            t["thread"]=ctx.thread
            if upload:
                t["file"]=upload
            if not confirm:
                t["inputs"] = (t["inputs"] + [m])[-12:]
            try:
                if not priced and t["kind"] in OFFICE_DOCUMENT_TASKS:
                    if t["kind"] in {"qb_reference", "job_documents"}:
                        raise HTTPException(403, "Office access is required to look up billing documents.")
                    if t["kind"] in {"sales_tax", "tax_calculation"}:
                        raise HTTPException(403, "Office access is required for tax information.")
                    raise HTTPException(403, DOCUMENT_ACCESS)
                from app.services import moses_pds_intake as intake_tasks
                if t["kind"] in {"calendar_placement","calendar_queue_list"}:
                    from app.services import moses_calendar_queue
                    calendar_office=True
                    answer=moses_calendar_queue.advance(request,t,m,confirm)
                    schedule_changed=t.pop("schedule_changed",False)
                elif t["kind"] == "dispatch_board":
                    from app.services.moses_dispatch_board import advance as build_board
                    answer=build_board(request,t,m,confirm)
                    schedule_changed=t.pop("board_saved",False)
                elif t["kind"] == "receipt_intake":
                    answer="Open Receipt Upload to select the photo or PDF."
                    navigation=[{"target":"receipt_upload","label":"Open Receipt Upload"}]
                    t["finished"]=True
                elif t["kind"] == "new_part":
                    if request.state.auth_role not in OFFICE:
                        raise HTTPException(403,"Office access is required to add a catalog part.")
                    from app.services import catalog_requests, pds_part_chat
                    if pds_part_chat.URL.search(m):
                        result=pds_part_chat.handle(request,payload) or pds_part_chat.reply(pds_part_chat.PROMPT)
                    else:
                        seed=catalog_requests.create(m) or pds_part_chat.spoken_fields(m)
                        result=pds_part_chat.review(request,seed)
                    answer,navigation=result['answer'],result['navigation']
                    t["finished"]=True
                elif t["kind"] in {"office_help","explain_move","qb_reference","job_documents"}:
                    if t["kind"]=="job_documents" and t.get("wait")=="document_job":
                        number=schedule.NUMBER.search(m)
                        original_lookup=t["fields"]["lookup"]
                        m=(schedule.NUMBER.sub("",original_lookup)+" job #"+number[1]) if number else original_lookup
                    answer,navigation=dialogue.reply(request,t["kind"],m,ctx.job_id or state.get("last_job",""))
                    if t["kind"]=="job_documents" and not navigation:
                        t["fields"].setdefault("lookup",m)
                        answer=ask(t,"document_job",answer)
                    else:
                        t["finished"]=True
                    if t["kind"] in {"qb_reference","job_documents"}:
                        report_only=True
                    state["last_read"]=t["kind"]
                elif t["kind"] == "warranty_callback":
                    answer=service_history.callback(request,t,m,confirm,ctx.job_id,state.get("service_history"))
                    updated_job=t.pop("updated_job",None)
                    schedule_changed=bool(updated_job)
                elif t["kind"] == "reception_intake":
                    from app.services.moses_reception_intake import advance as reception
                    answer=reception(request,t,m,confirm)
                    if confirm and t.get("finished"):
                        schedule_changed=True
                        navigation=[{"target":"job","job_id":t["job"],"label":"Open ticket"}] if t.get("job") else [{"target":"calendar","label":"Open calendar"}]
                elif t["kind"] == "reminder_notes":
                    from app.services.moses_reminder_notes import advance as prepare_reminders
                    answer=prepare_reminders(request,t,m,confirm)
                    schedule_changed=t.pop("notes_saved",False)
                elif t["kind"] == "ticket_pair":
                    from app.services.moses_ticket_pair import advance as paired_ticket
                    answer=paired_ticket(request,t,m,ctx.job_id,confirm,upload)
                    updated_job=t.pop("updated_job",None)
                elif t["kind"] == "supplier_bill":
                    from app.services.moses_pds_accounts import bill
                    answer=bill(request,t,m,confirm)
                    bill_private=True
                    if t.get("finished"):
                        navigation=[{"target":"supplier_bills","label":"Open Supplier Bills"}]
                elif t["kind"] == "report_csv":
                    from app.services.moses_pds_accounts import download
                    answer=download(request,t,m)
                    csv_download=t.pop("download","")
                elif t["kind"] in {"ticket_detail","ticket_po","ticket_contact","ticket_account"}:
                    from app.services.moses_ticket_fields import advance as edit_ticket
                    answer=edit_ticket(request,t,m,confirm,ctx.job_id)
                    updated_job=t.pop("updated_job",None)
                elif t["kind"] in {"personal_timecard","personal_leave"}:
                    from app.services.moses_personal_time import advance as file_time
                    answer=file_time(request,t,m,confirm)
                    if confirm or t.get("finished"):
                        leave=t["kind"]=="personal_leave"
                        navigation=[{"label":"Open Time Off" if leave else "Open Time Card",
                                     "target":"time_off" if leave else "time_card"}]
                elif t["kind"] == "mail_history":
                    from app.services.moses_business_mail import lookup as mail_lookup
                    answer, mail_matches = mail_lookup(request, m)
                    t["finished"] = True
                elif t["kind"] == "business_email":
                    from app.services.moses_business_mail import advance as business_email
                    answer = business_email(request, t, m, confirm)
                    mail_draft_id = t["id"]
                elif t["kind"] in {"delivery","deliveries"}:
                    from app.services.moses_delivery_intake import advance as receive_delivery
                    answer=receive_delivery(request,t,m,confirm)
                elif t["kind"]=="return_visit":
                    answer=intake_tasks.return_visit(request,t,m,confirm)
                elif t["kind"]=="directory":
                    answer=intake_tasks.directory(request,t,m,confirm)
                elif t["kind"]=="skills":
                    answer=intake_tasks.skills(request,t,m,ctx.job_id)
                elif t["kind"]=="terminology":
                    answer=intake_tasks.terms.glossary_question(m)
                    t["finished"]=True
                elif t["kind"]=="attachment":
                    answer=intake_tasks.attachment(request,t,m,ctx.job_id,confirm)
                elif t["kind"] == "move":
                    if not confirm and not kind and re.match(r"^(?:can you (?:tell|show)|how|what|show|list|who|where)\b", m, re.I):
                        return None
                    words=("Move it to "+move_correction[1]) if move_correction else m
                    slots=t.pop("spoken_fields",{})
                    if slots and not moves.is_move(words):
                        site = slots.get("site","")
                        number = schedule.NUMBER.search(moves.normalize_move_text(words))
                        source = moves.parse_day(moves.normalize_move_text(slots.get("source_day","")), "source")
                        destination = moves.parse_day(moves.normalize_move_text(slots.get("destination_day","")), "destination")
                        if number or site or source or destination:
                            identity = ("#"+number[1]) if number else site
                            words = "Move "+identity+" job"+(" from "+source if source else "")+(" to "+destination if destination else "")
                    answer=moves.advance(request,t,words,confirm,ctx.job_id,getattr(ctx,"visit_id",""))
                    schedule_changed = t.pop("schedule_changed",False)
                elif t["kind"] == "schedule":
                    from app.services.moses_visit_tasks import schedule_crew
                    if command:=moses_crew_change.instruction(m):
                        t["fields"]["crew_edit"]=command
                    if t["fields"].get("crew_edit"):
                        answer=moses_crew_change.revise(request,t,m,confirm)
                        schedule_changed=t.pop("schedule_changed",False)
                    else:
                        answer=schedule_crew(request,t,m,confirm)
                elif t["kind"] in {"estimate","invoice","purchase_order"} and document_request.use_editor(t,m,ctx.job_id):
                    from app.services.moses_visit_tasks import standalone
                    t["standalone"]=True
                    t.pop("job",None)
                    if t["kind"]=="estimate":
                        answer=standalone(request,t,m)
                    elif t["kind"]=="invoice":
                        answer=document_request.standalone_invoice(request,t,m)
                        invoice_editor=t.pop("standalone_invoice",None)
                    else:
                        answer=document_request.standalone_po(request,t,m)
                elif t["kind"] in {"sales_tax", "tax_calculation", "employee_activity"}:
                    from app.services.moses_data_center import answer as data_center_answer
                    answer, navigation = data_center_answer(request,t["kind"],m,t)
                    report_only=True
                    t["finished"]=not t.get("wait")
                elif t["kind"] == "accounting":
                    from app.services.moses_office_lookup import accounting
                    answer=accounting(request,m)
                    report_only=True
                    navigation=[{"target":"accounting","label":"Open Accounting Hub"}]
                    t["finished"]=True
                elif t["kind"] == "supplier_quotes":
                    from app.services.pds_supplier_quote_needs import queue as supplier_queue
                    data=supplier_queue(request)
                    rows=[j for j in data["items"] if any(n["status"]=="needed" for n in j["needs"])]
                    answer=f"{len(rows)} job(s) need supplier pricing." + "".join(
                        "\n"+j["customer"]+" · #"+j["job_number"]+" · "+", ".join(n["assembly"] for n in j["needs"] if n["status"]=="needed") for j in rows[:12])
                    navigation=[{"target":"supplier_quotes","label":"Open supplier quote list"}]
                    report_only=True
                    t["finished"]=True
                elif t["kind"] == "research":
                    from app.services.moses_office_lookup import research
                    answer=research(request,t,m)
                elif t["kind"] == "catalog":
                    from app.services.pds_catalog_wording import conversation
                    answer = conversation(request,t,m,confirm,getattr(ctx,'part_id',''))
                elif t["kind"] == "crew":
                    from app.services.pds_crew_reminders import conversation
                    answer = conversation(request,t,m,confirm)
                elif t["kind"] == "sick":
                    answer = sick(request, t, m, confirm)
                else:
                    from app.services.moses_conversation_work import advance

                    answer = advance(
                        request,
                        t,
                        m,
                        ctx.job_id
                        or (
                            state.get("last_job", "")
                            if re.search(r"\b(this|it|that)\b", m, re.I)
                            else ""
                        ),
                        confirm,
                    )
                show_filed_schedule = bool(confirm and t.get("show_schedule") and t["kind"]=="form")
                paperwork_changed=bool(confirm and t["kind"] in {"form","personal_timecard","personal_leave"})
                if t["kind"] not in {"qb_reference","job_documents"}:
                    state.pop("last_read",None)
                state.pop("document_lookup",None)
                if t.get("job"):
                    state["last_job"] = t["job"]
                    if t["kind"] in {"invoice","estimate"} and t.get("finished") and not t.get("office_card") and not t.get("draft_card") and not t.get("invoice_editor"):
                        doc_job=request.app.state.calendar_store.get_job(t["job"])
                        if doc_job:
                            state["document_lookup"]={"kind":t["kind"],"customer":doc_job["customer"]}
                followup_offer = t.pop("document_followup_offer",None)
                standalone_card = t.pop("standalone_card",None)
                office_card=t.pop("office_card",None)
                purchase_editor = t.pop("purchase_editor", None)
                if t.get("invoice_editor"):
                    navigation=[{"target":"job_invoice","label":"Review job invoice","job_id":t.pop("invoice_editor"),
                                 "fields":{key:t["fields"][key] for key in ("labor_hours","labor_type","terms","completed_work") if key in t["fields"]}}]
                if purchase_editor:
                    navigation = [{"target": "purchase_editor", "label": "Review purchase order", "editor": purchase_editor}]
                sources=t.pop("sources",[])
                t["last_question"]=answer
                changed_part = t.pop("catalog_changed", None)
                ticket_view=t.pop("ticket_view",None)
                choices=t.pop("choices",[])
                if t.get("schedule_number"):
                    choices.append({"label":"Schedule visit","text":"Plan return visit for job #"+t["schedule_number"]})
                evidence=t.pop("evidence","")
                preview_rows=t.pop("crew_previews",[])
                if (confirm and t["kind"] not in {"ticket_pair","reminder_notes","dispatch_board"}) or t.pop("finished", False):
                    t = None
            except (HTTPException, ValueError) as exc:
                answer = str(exc.detail if isinstance(exc, HTTPException) else exc)
                if isinstance(exc, HTTPException) and exc.status_code == 403:
                    t = None
                else:
                    t["review"] = False
                    answer += " You can correct the details or cancel."
        state["version"] += 1
        response = {
            "answer": answer,
            "task_version": state["version"],
            "workspace": "pds",
            "matches": [],
            "navigation": [],
        }
        if followup_offer:
            response["followup_offer"] = followup_offer
        if bill_private:
            response["private_accounting"]=True
        if t and t.get("board_groups"):
            response["board_groups"] = t.pop("board_groups")
            full, short = t.pop("board_summary")
            response["display_answer"] = response["answer"].replace(full, short)
        if ticket_view:
            response["ticket_view"]=ticket_view
        if preview_rows:
            response["crew_previews"]=preview_rows
        if csv_download:
            response["csv_download"]=csv_download
        if t and not t.get("file") and (t.get("wait")=="file" or t["kind"]=="ticket_pair"):
            response["upload_prompt"]=True
        if mail_matches:
            response["business_email_matches"] = mail_matches
        if mail_draft_id:
            response["business_email_id"] = mail_draft_id
        if paperwork_changed:
            response["paperwork_changed"]=True
        if calendar_office or kind=="dispatch_board" or t and t.get("kind")=="dispatch_board":
            response["dispatch_office"]=True
        if schedule_changed:
            response["schedule_changed"]=True
        from app.services.moses_draft_card import card
        draft = card(t)
        if draft:
            response["field_draft"] = draft
        if t:
            response["active_task"]=True
        if choices:
            response["task_choices"]=choices
        if evidence:
            response["chat_evidence"]=evidence
        if office_card:
            response["document_drafts"]=[office_card]
        if sources:
            response["research_sources"]=sources
        if navigation:
            response["navigation"]=navigation
        if spoken.decision(t):
            response["task_decision"]=spoken.decision(t)
        if switched:
            response["answer"] += f"\nSay “resume {dialogue.TASK_NAMES.get(previous_kind, previous_kind)}” to return to your previous task."
        if invoice_editor:
            response["standalone_invoice"]=invoice_editor
        if standalone_card:
            from app.services import pds_estimate_intake as intake
            response["standalone_estimate"]=standalone_card
            response["estimate_review"]=intake.review_details(request,standalone_card)
            state.pop("field_estimate", None)
            if standalone_card.get("field_draft"):
                field_estimate.offer(response)
                state["field_estimate"] = response
            response["answer"]=intake.summary(standalone_card,response["estimate_review"]) + (f"\nSay “resume {dialogue.TASK_NAMES.get(previous_kind, previous_kind)}” to return to your previous task." if switched else "")
        if updated_job:
            response["updated_dispatch"]=updated_job
        if navigation and navigation[0].get("target")=="new_part":
            response["catalog_review"]=True
        if changed_part:
            response["catalog_part_updated"] = changed_part
        if t and t.get("draft_card"):
            response["document_drafts"] = [t["draft_card"]]
        if queue and (steps or not t):
            response["answer"]+="\nStill queued: "+" · ".join(work_list.label(step["kind"]) for step in queue)+"."
            if not t:
                response["answer"]+=" Say “next task” when ready."
                response.setdefault("task_choices",[]).extend([
                    {"label":"Start "+work_list.label(queue[0]["kind"]),"text":"next task"},
                    {"label":"Clear remaining requests","text":"clear queued tasks"}])
        if compound or show_filed_schedule:
            view, _ = schedule.lookup(request, "my schedule today")
            if view.get("schedule_card"):
                response["schedule_card"] = view["schedule_card"]
                response["paperwork_with_schedule"] = True
        stored = response if not report_only else {**response,"answer":"Open the office report for current figures."}
        state.update(task=t, last=stored)
        state["receipts"][ctx.turn] = {"input": fingerprint, "response": stored}
        state["receipts"] = dict(list(state["receipts"].items())[-12:])
        atomic_write_text(path, json.dumps(state, ensure_ascii=False))
        return response


def cancel_proposal(request, t):
    if t.get("delivery_service")=="sms":
        from app.services.moses_pds_twilio import decide
    elif t["kind"] == "send" or t.get("delivery_service")=="pdf":
        from app.services.moses_pds_document_email import decide
    else:
        from app.services.pds_schedule_notifications import decide
    try:
        decide(request, t["proposal"], False)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
