"""PDS conversational actions. Only a human reply to the current review can commit it."""

import hashlib
import json
import os
import re
import uuid
from datetime import date, timedelta
from pathlib import Path

from fastapi import HTTPException
from app.services.file_transaction import file_transaction, atomic_write_text
from app.services.pds_sick_leave import directory, office_today

OFFICE = {"office", "office_admin"}
ROLES = OFFICE | {"tech", "lead"}
YES = re.compile(
    r"(?:yes|yeah|yep|yup|sure|ok(?:ay)?|confirmed?|approve(?:d)?|go ahead|do it|looks good|please (?:do|send|save)|save(?: it)?|send(?: it)?|file(?: it)?|record(?: it)?|submit(?: it)?)(?:[, ]+(?:please|go ahead|do it|send it|save it|record it|submit it|file it|that's right))*[.! ]*",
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
    if (
        len(message.split()) < 4
        or re.match(
            r"^(who|what|how|why|when|list|show|check|is|are|did|does)\b", message, re.I
        )
    ):
        return ""
    proposed = language_fields(
        "Return JSON with kind. Identify a direct request to perform exactly one PDS task. "
        "sick means reporting an actual sick absence, form means filing field completion paperwork, "
        "estimate means creating an estimate, send means sending an existing proposal, update means sending a customer update, "
        "catalog means appending requested wording or search terms to the description of an existing master catalog part, not editing an estimate line. stock means receiving parts or loading a van. crew means an instruction to tell the whole team of assigned staff their daily itinerary or reminding the team of their schedule. Distinguish internal crew from a customer ETA. Use none for questions, negations, hypothetical, informational or unrelated requests. "
        "Never act, infer approval or choose a person, date, quantity or document.",
        message,
    ).get("kind")
    return (
        proposed
        if proposed in ("sick", "form", "estimate", "send", "update", "stock", "crew", "catalog")
        else ""
    )


def intent(message):
    s = re.sub(r"^(?:hey[, ]+)?moses[, ]+", "", message.lower())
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
    if re.search(r"\b(?:sick|ill|called out|calling out)\b", s) and not re.search(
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
    if re.search(r"\b(?:update|tell|notify|let|email|text|message)\b", s) and re.search(
        r"\b(?:customer|client|heading|on (?:our|my|the) way|en route|eta)\b", s
    ):
        return "update"
    if re.search(
        r"\b(?:complete|do|create|fill|file|write|finish|start|prepare|submit|record|need|make)\b",
        s,
    ) and re.search(r"\b(?:completion|recommendation) (?:form|report)\b", s):
        return "form"
    if re.search(
        r"\b(?:prepare|draft|make|build|put together|create|write|generate|need|work up)\b",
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


def visible_job(request, job):
    if not job or request.state.auth_role not in ROLES:
        return False
    if request.state.auth_role in OFFICE:
        return True
    emp, _ = employee(request, "", True)
    ids = [job.get("assigned_lead_id")]
    for field in ("assigned_employee_ids", "assigned_technician_ids"):
        ids.extend(job.get(field) or [])
    return bool(emp and emp["id"] in ids)


def find_job(request, task, message, pointer):
    store = request.app.state.calendar_store
    # A ticket pointer can select a new task, but cannot silently retarget a pending task.
    number = re.search(r"\b(?:job\s*#?\s*)?(\d{4}-\d{1,5}|\d{6})\b", message, re.I)
    if number:
        job = store.get_by_job_number(number[1])
    elif task.get("job") or pointer:
        job = store.get_job(task.get("job") or pointer)
        # An explicitly different customer takes precedence over the open ticket.
        if (
            not task.get("job")
            and job
            and re.search(
                r"\b(?:job|ticket|estimate|quote|proposal|form|update) (?:at|for) (?!this\b|the current\b|me\b)",
                message,
                re.I,
            )
        ):
            job = None
    else:
        job = None
    if not job and not number and not task.get("job"):
        options = [
            j
            for j in store.list_jobs()
            if j.get("customer")
            and re.search(
                r"(?<!\w)" + re.escape(j["customer"]) + r"(?!\w)", message, re.I
            )
            and visible_job(request, j)
        ]
        if len(options) == 1:
            job = options[0]
        elif len(options) > 1:
            return None, ask(
                task,
                "job",
                "Which ticket? "
                + ", ".join("#" + str(j.get("job_number")) for j in options[:8]),
            )
    if not visible_job(request, job):
        return None, ask(
            task, "job", "Which job is this for? Give me a job number you can access."
        )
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


def sick(request, t, m, commit):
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


def handle(request, payload):
    ctx = payload.task_context
    m = clean(payload.message)
    if (
        request.session.get("active_platform") != "pds"
        or request.state.auth_role not in ROLES
        or not ctx
    ):
        return None
    actor = request.state.auth_user.get("id")
    if not actor:
        raise HTTPException(403, "Sign in with your PDS staff account")
    key = hashlib.sha256((str(actor) + "\0" + ctx.thread).encode()).hexdigest()
    path = Path(request.app.state.data_dir) / "moses_conversations" / (key + ".json")
    kind = intent(m)
    if not path.exists() and not kind:
        kind = suggested_intent(m)
    if not path.exists() and not kind:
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
        previous = state["receipts"].get(ctx.turn)
        if previous:
            if previous["input"] != m:
                raise HTTPException(409, "This message ID was already used")
            return (
                previous["response"]
                if previous["response"]["task_version"] == state["version"]
                else state["last"]
            )
        if ctx.version != state["version"]:
            return state.get("last") or {
                "answer": "Start a fresh conversation.",
                "task_version": 0,
            }
        t = state.get("task")
        if not t and not kind and path.exists():
            kind = suggested_intent(m)
        cancel = m.lower().strip(".!") in (
            "cancel",
            "stop",
            "never mind",
            "nevermind",
            "forget it",
            "cancel that",
            "no",
            "no thanks",
            "don't send it",
            "do not send it",
            "do not save it",
            "stop that",
        )
        changed_part = None
        confirm = bool(YES.fullmatch(m)) and t and t.get("review")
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
                t = {"kind": kind, "id": uuid.uuid4().hex, "fields": {}, "inputs": []}
            elif (
                kind
                and kind != t["kind"]
                and not confirm
                and t.get("wait")
                not in ("tech_notes", "recommendations", "scope", "body")
            ):
                return {
                    "answer": "There’s an unfinished "
                    + t["kind"]
                    + " task. Say cancel to switch, or answer the last question.",
                    "task_version": state["version"],
                }
            elif not confirm and (
                re.match(
                    r"^(?:what is|who is|show me|list |how do|what jobs|how many)",
                    m,
                    re.I,
                )
            ):
                return None
            if not confirm:
                t["inputs"] = (t["inputs"] + [m])[-12:]
            try:
                if t["kind"] == "catalog":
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
                if t.get("job"):
                    state["last_job"] = t["job"]
                changed_part = t.pop("catalog_changed", None)
                if confirm or t.pop("finished", False):
                    t = None
            except (HTTPException, ValueError) as exc:
                answer = str(exc.detail if isinstance(exc, HTTPException) else exc)
                if confirm:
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
        if changed_part:
            response["catalog_part_updated"] = changed_part
        if t and t.get("draft_card"):
            response["document_drafts"] = [t["draft_card"]]
        state.update(task=t, last=response)
        state["receipts"][ctx.turn] = {"input": m, "response": response}
        state["receipts"] = dict(list(state["receipts"].items())[-12:])
        atomic_write_text(path, json.dumps(state, ensure_ascii=False))
        return response


def cancel_proposal(request, t):
    if t["kind"] == "send":
        from app.services.moses_pds_document_email import decide
    else:
        from app.services.pds_schedule_notifications import decide
    try:
        decide(request, t["proposal"], False)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
