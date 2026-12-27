"""Conversational entry points for the existing PDS visit editor and estimate generator."""
import re
from difflib import SequenceMatcher

from fastapi import HTTPException
from app.routers import pds_scheduling as scheduler
from app.services import moses_dispatch_request as dispatch_request
from app.services import moses_schedule_lookup as schedule
from app.services.pds_conversation_tasks import YES, ask, review
from app.services.pds_visit_slot import primary_visit


def crew_member(entry, people):
    words = re.findall(r"[\w'-]+", entry.casefold())
    if not words:
        return []
    roster = [(p, p['name'].casefold().split()) for p in people if p.get('name')]
    exact = [p for p, name in roster if name == words]
    if exact:
        return exact
    variants = {"steve", "steven", "stephen"}
    def first_matches(first):
        return first == words[0] or {first, words[0]} <= variants

    if len(words) == 1:
        return [p for p, name in roster if first_matches(name[0]) or words[0] == name[-1]]
    if len(words) != 2:
        return []
    def consonants(word):
        return re.sub("[aeiou]", "", word)
    same_surname = [p for p, name in roster if name[-1] == words[-1] and
                    (first_matches(name[0]) or SequenceMatcher(None, words[0], name[0]).ratio() >= .76)]
    if same_surname:
        return same_surname
    return [p for p, name in roster if first_matches(name[0]) and
            len(consonants(words[-1])) >= 3 and consonants(words[-1]) == consonants(name[-1])]


def schedule_crew(request, task, message, commit):
    scheduler._dispatcher(request)
    d = task["fields"]
    if commit:
        change = scheduler.VisitChange(**d['change'])
        current_rows = schedule.visits(request, d["day"], {"person": "", "label": "PDS"})
        if not change.intake_identity and not any(r["id"] == task["job"] and r["visit_id"] == d["visit_id"]
                   and r["customer"] == d["customer"] and (not d.get("number") or r["job_number"] == d["number"])
                   for r in current_rows):
            raise HTTPException(409, "That visit moved or was canceled. Check the schedule again.")
        scheduler.save_visit(task['job'], d['visit_id'], change, request)
        if d.get("notes_only"):
            return f"Saved technician instructions for {d['customer']} on {change.date}."
        return f"Scheduled {d['names']} for {d['customer']} on {change.date}. " + d["slot"]
    wait = task.get("wait")
    if wait and YES.fullmatch(message) and task.get("last_question"):
        return task["last_question"]
    if d.get("selector") and "site" not in d and "number" not in d:
        # Conversations begun on 6.22 can still be waiting for a name or date.
        previous_number = schedule.NUMBER.search(d["selector"])
        if previous_number:
            d["number"] = previous_number[1]
        elif dispatch_request.is_assignment(d["selector"]):
            d["site"], _ = dispatch_request.split_fields(d["selector"])
    note_command = dispatch_request.NOTE_COMMAND.match(message)
    if note_command:
        message = note_command["target"]
        d["notes_only"] = True
        target = schedule.DAY.sub("", message)
        target = re.sub(r"['’]s\b|\b(?:job|ticket|visit|the|on|for)\b", " ", target, flags=re.I)
        d["site"] = "" if schedule.NUMBER.search(message) else " ".join(target.strip(" .").split())
        shared, notes = dispatch_request.split_instructions(note_command["note"])
        if shared:
            notes.insert(0, ("", shared))
    else:
        message, notes = dispatch_request.split_instructions(message)
    if wait == "instructions" and not notes and d.get("unresolved_note"):
        if crew_member(message.strip(" ."), scheduler._people(request)):
            notes = [(message.strip(" ."), d["unresolved_note"])]
    if wait == "instructions" and not notes and not note_command:
        return ask(task, "instructions", task.get("last_question") or "Who is the instruction for?")
    if notes:
        d.pop("unresolved_note", None)
        pending = dict(d.get("requested_notes", {}))
        pending.update(notes)
        d["requested_notes"] = pending
    assignment = dispatch_request.is_assignment(message)
    if assignment:
        site, raw_crew = dispatch_request.split_fields(message)
        d["site"] = site
    else:
        raw_crew = message if wait == "names" else ""
    swap = re.fullmatch(r"(?:actually[, ]+)?(?:use|put|assign) (.+?) (?:instead of|in place of) (.+?)[.!?]*",message,re.I)
    reverse = re.fullmatch(r"(?:actually[, ]+)?(?:replace|swap) (.+?) (?:with|for) (.+?)[.!?]*",message,re.I)
    if (swap or reverse) and d.get("crew") and not assignment:
        incoming, outgoing = (swap[1],swap[2]) if swap else (reverse[2],reverse[1])
        roster = scheduler.visit_roster(request)
        old = crew_member(outgoing, [p for p in roster if p["id"] in d["crew"]])
        new = crew_member(incoming, roster)
        if len(new) != 1 or len(old) != 1:
            d.pop("unresolved",None)
            return ask(task,"names","Which technicians should be on the revised crew? Give me the full crew so I keep the right people.")
        if new[0]["id"] in d["crew"] and new[0]["id"] != old[0]["id"]:
            return ask(task,"names","That technician is already on the crew. Who should be on the final crew?")
        by_id = {p["id"]:p["name"] for p in roster}
        if any(i not in by_id for i in d["crew"]):
            return ask(task,"names","The roster changed. Who should be on the revised crew?")
        raw_crew = " and ".join(new[0]["name"] if i == old[0]["id"] else by_id[i] for i in d["crew"])
    if task.get("review") and not (assignment or notes) and not raw_crew:
        correction = re.fullmatch(r"(?:actually[, ]+)?(?:just |only |use |change (?:the )?crew to )(.+?)(?: instead| only)?[.!?]*", message, re.I)
        if correction and not dispatch_request.STOP.search(message):
            raw_crew = correction[1]
    if schedule.DAY.search(message):
        d["day"] = schedule.day_from(message)
    day = d.get("day")
    cardinal_order=re.search(r"\b(?:job|stop)\s+(?:number\s+)?(one|two|three)\b",message,re.I)
    if cardinal_order:
        d["order"]={"one":1,"two":2,"three":3}[cardinal_order[1].lower()]
    order = dispatch_request.STOP.search(message)
    if order:
        d["order"] = dispatch_request.STOP_NUMBERS[order[1].casefold()]
    number = schedule.NUMBER.search(message)
    if number:
        d["number"] = number[1]
    if raw_crew:
        raw_crew = re.sub(r"\s+(?:are|will be)\s+(?:the |our )?(?:two |both )?(?:technicians?|techs?|crew)\b.*$", "", raw_crew, flags=re.I)
        entries = [v.strip(" .?!") for v in re.split(r"\s*(?:,|\band\b|\bin\b|&)\s*", raw_crew, flags=re.I) if v.strip(" .?!")]
        if wait == "names" and len(entries) == 1 and "unresolved" in d:
            previous = list(d["crew_entries"])
            previous[d["unresolved"]] = entries[0]
            entries = previous
        d["crew_entries"] = entries
        people = scheduler.visit_roster(request)
        crew = {}
        for index, entry in enumerate(entries):
            matches = crew_member(entry, people)
            if len(matches) != 1:
                d["unresolved"] = index
                d.pop("crew", None)
                if matches:
                    choices = ", ".join(p["name"] for p in matches)
                    return ask(task, "names", f"Which {entry} did you mean? {choices}.")
                return ask(task, "names", f"I couldn’t match “{entry}” to a technician. What’s their name on the roster?")
            crew[matches[0]["id"]] = matches[0]["name"]
        if crew:
            d.pop("unresolved", None)
            d.update(crew=list(crew), names=" and ".join(crew.values()))
    if not day:
        return ask(task, "date", "Which day should I schedule the visit?")
    rows = schedule.visits(request, day, {"person": "", "label": "PDS"})
    all_ids = [[r["id"], r["visit_id"]] for r in rows]
    if not assignment and wait == "job" and not (number or schedule.DAY.search(message)):
        if d.get("choices"):
            offered = d["choices"]
            current = [[r["id"], r["visit_id"]] for r in rows]
            if current != d.get("offered_day"):
                d.pop("choices", None)
                return ask(task, "job", "The schedule changed. Which customer or job number should I check?")
            subset = [r for r in rows if [r["id"], r["visit_id"]] in offered]
            selection = re.sub(r"^(?:(?:no|nope|actually)[,. ]+)?(?:i (?:meant|said)[,. ]+)?", "", message.strip(), flags=re.I)
            if re.fullmatch(r"(?:the |option |#)?(?:\d+|first|second|third|fourth|fifth)(?: one| listed)?[.!?]?", selection, re.I):
                rows = schedule.choose(subset, selection)
            else:
                rows = dispatch_request.site_candidates(subset, message)
        else:
            d["site"] = message.strip(" .?!")
            d.pop("number", None)
    if d.get("number"):
        rows = [r for r in rows if r["job_number"] == d["number"]]
    if d.get("site"):
        rows = dispatch_request.site_candidates(rows, d["site"])
    intake = None
    if not rows and d.get("number") and not d.get("notes_only") and d.get("crew"):
        from app.services.pds_visit_slot import awaits_crew
        candidates = [job for job in request.app.state.calendar_store.list_jobs()
                      if job.get("job_number") == d["number"]]
        if len(candidates) == 1 and awaits_crew(candidates[0]):
            intake = candidates[0]
            rows = [{**intake,"visit_id":"primary"}]
    if not rows:
        site = d.get("site") or d.get("number") or "that request"
        return ask(task, "job", f"No matching visit for {site} on {day}. Which date or customer did you mean?")
    if len(rows) > 1:
        d["choices"] = [[r["id"],r["visit_id"]] for r in rows]
        d["offered_day"] = all_ids
        return ask(task, "job", "Which visit?\n" + "\n".join(f"{i}. {schedule.line(r)}" for i, r in enumerate(rows, 1)))
    row = rows[0]
    d["number"] = row["job_number"]
    task["job"] = row["id"]
    job=request.app.state.calendar_store.get_job(row['id'])
    visit=next((v for v in [primary_visit(job),*job.get('schedule_visits',[])] if v['id']==row['visit_id']),None) if job else None
    if not visit or (not intake and visit['date']!=day):
        return ask(task,'job','The visit moved. Which visit should I schedule?')
    people = scheduler._people(request)
    if d.get("notes_only"):
        assigned = visit["employee_ids"]
        if not assigned and d.get('crew'):
            d['notes_only'] = False
            assigned = d['crew']
        if not assigned:
            return ask(task, "names", "This visit has no assigned crew. Who should I schedule?")
        d["crew"] = assigned
        labels = {p["id"]: p["name"] for p in people}
        d["names"] = " and ".join(labels.get(i, i) for i in assigned)
    if not d.get("crew"):
        return ask(task, "names", "Who should be on the crew?")
    change = dict(date=day, expected={k:visit[k] for k in ('date','employee_ids','time','order')})
    if intake:
        change["intake_identity"] = [intake["job_number"],intake["customer"]]
    if not d.get("notes_only"):
        change["employee_ids"] = d["crew"]
    note_summary = []
    if d.get("requested_notes"):
        current = {i: v for i, v in visit.get("technician_notes", {}).items() if i in d["crew"]}
        for who, value in d["requested_notes"].items():
            if not value or len(value) > 600:
                d["requested_notes"].pop(who)
                return ask(task, "instructions", "Please give the instruction in 1–600 characters and say who it is for.")
            if not who:
                change["crew_note"] = value
                change["expected"]["crew_note"] = visit.get("crew_note", "")
                note_summary.append("Whole crew: " + value)
                continue
            matches = [p for p in crew_member(who, people) if p["id"] in d["crew"]]
            if len(matches) != 1:
                d["requested_notes"].pop(who)
                d["unresolved_note"] = value
                return ask(task, "instructions", f"Who on this crew should receive “{value}”? Please give their full name.")
            person = matches[0]
            current[person["id"]] = value
            change["technician_notes"] = current
            change["expected"]["technician_notes"] = visit.get("technician_notes", {})
            note_summary.append(person["name"] + ": " + value)
    if d.get('order'):
        change['order']=d['order']
    slot=schedule.visit_slot({'published_stop_order':change.get('order',visit['order']),'published_visit_time':visit['time']})['visit_label']
    d.update(change=change,visit_id=row['visit_id'],customer=row['customer'],slot=slot)
    details = "".join("\n" + line for line in note_summary)
    from app.services.moses_ticket_cards import present
    present(task,"Save this crew assignment?",[{**row,"source":"Proposed visit","date":day,"visit_label":slot,
                 "crew":[d["names"]],"instructions":note_summary}])
    return review(task,f"{row['customer']} · #{row['job_number']} · {day}\nCrew: {d['names']}\n{slot}{details}")


WORK = r"(?:re[- ]?secure|furnish|install|replace|repair|adjust|provide|remove|supply|inspect|service)"


def estimate_request(text):
    text = re.sub(r"\bfurniture (?:and )?install\b", "furnish and install", text, flags=re.I)
    return re.sub(r"[,;.]?\s+(?:with |on |using )?(?:payment terms(?: of)? |terms(?: of)? )?(?:net[- ]?\d{1,3}\s*(?:days)?|100% (?:up ?front|in advance))[.!?]*$", "", text, flags=re.I)


def named_scope_estimate(message, request=None):
    # Only split a trailing "for" when its object explicitly identifies a business.
    # "Install a closer for a fire door" is all scope.
    if schedule.NUMBER.search(message) or re.search(r"\b(?:ticket|job number|this job)\b", message, re.I):
        return None
    message = re.split(r"\s+at\s+(?=\d)|[.;]\s*(?:the )?(?:site )?address\b", estimate_request(message), maxsplit=1, flags=re.I)[0]
    match = re.search(r"\b(?:estimate|quote|proposal) (?:to|for) (?P<scope>" + WORK
                      + r"\b.+) for (?:(?:the )?(?:customer|client) )?(?P<customer>[^,;!?]+?)\s*[.!?]*$", message, re.I)
    if not match:
        return None
    customer = match["customer"]
    if re.search(r"\b(?:company|co|properties|inc|llc|corp|corporation|group|center|centre)\.?$", customer, re.I):
        return match
    if re.search(r"\bfor (?:the )?(?:customer|client)\s+", message[match.end("scope"):], re.I):
        return match
    crm = getattr(request.app.state, "crm_store", None) if request else None
    if crm:
        from app.services.pds_estimate_intake import company_key
        if any(company_key(row.get("company_name")) == company_key(customer) for row in crm.list_customers()):
            return match
    return None


def standalone(request, task, message):
    if request.state.auth_role not in {"office","office_admin"}:
        raise HTTPException(403,"Office access is required to start a standalone estimate.")
    d=task['fields']
    raw = task["inputs"][0]
    original = re.sub(r"\s+for (?:me|us)[?.!]*$", "", estimate_request(raw), flags=re.I)
    terms = re.search(r"\bnet[- ]?(\d{1,3})\b",raw,re.I)
    if terms:
        d.setdefault("terms", "Net " + terms[1])
    elif re.search(r"100% (?:up ?front|in advance)\b", raw, re.I):
        d.setdefault("terms", "100% upfront")
    from app.services import pds_spoken_estimate as field
    wait = task.get("wait")
    if d.get("field_draft") or field.is_field(message):
        if not d.get("field_draft") and wait and not d.get("scope") and field.WORK.search(raw):
            field.collect(d,raw,None)
        if wait in (None,"","standalone_customer","standalone_scope"):
            field.collect(d,message,wait)
    else:
        action = WORK
        scope = re.search(r"\b(?:to|for)\s+(" + action + r"\b.+?)(?=\s+for (?:the )?(?:customer|client)\b|$)", original, re.I)
        customer = re.search(r"\b(?:estimate|quote|proposal)\s+for\s+(?:(?:the\s+)?(?:customer|custer|client)\s+)?(.+?)(?=[,.]?\s+(?:the\s+)?(?:site\s+)?address\b|\s+at\s+\d|[,;]?\s+to\s+"+action+r"\b|[.!?]?$)", original, re.I)
        address = re.search(r"(?:\b(?:site\s+)?address\s*(?:is\b|:)\s*|\bat\s+(?=\d))(.+?)(?=\s*[,;.]?\s+to\s+" + action + r"\b|[.!?]?$)", original, re.I)
        if customer and not re.match(action+r"\b", customer[1], re.I):
            from app.services.moses_document_request import SCOPE_BREAK, party
            parts=SCOPE_BREAK.split(customer[1],maxsplit=1)
            name=party(parts[0])
            if name and not re.fullmatch(r'(?:(?:a |the |this )?(?:new )?(?:job|customer|project|site)|this|that|this one)',name,re.I):d.setdefault("customer",name)
            if len(parts)==2:d.setdefault("scope",parts[1].strip(" ."))
        if address:
            d.setdefault("address", address[1].strip(" .,;:"))
        named = named_scope_estimate(original, request)
        if named:
            d.setdefault("customer", named["customer"].strip())
            d.setdefault("scope", named["scope"].strip(" .,"))
        elif scope:
            d.setdefault("scope", scope[1].strip(" .,"))
        if d.get("address") and d.get("scope"):
            d["scope"] = re.split(r"\s+at\s+(?=\d)|[.;]\s*(?:the )?(?:site )?address\b", d["scope"], maxsplit=1, flags=re.I)[0]
        if task.get("wait") in ("standalone_customer", "standalone_scope"):
            from app.services.moses_document_request import billing_reply
            billing_reply(d,message,task["wait"])
        from app.services.moses_document_request import customer_site
        customer_site(d)
    if not d.get("customer"):
        if d.get("scope"):
            return ask(task, "standalone_customer", "I have the scope. What customer name should I put on the estimate?")
        return ask(task, "standalone_customer", "What customer name should I put on the estimate?")
    if not d.get("scope"):
        return ask(task, "standalone_scope", f"What work should the estimate for {d['customer'].rstrip('.')} cover?")
    # A model followed by a garbled second name can describe one device or two.
    uncertain = re.search(r"\b(?P<model>[a-z]*\d[\w-]{2,}) and (?P<name>[a-z][a-z-]*(?: [a-z][a-z-]*)?) "
                          r"(?P<device>exit device|door closer|panic bar)\b", d["scope"], re.I)
    if uncertain and not d.get("hardware_verified"):
        if task.get("wait") != "verify_exit_device" or not re.search(r"\b\d{3,}[a-z-]*\b",message,re.I):
            return ask(task, "verify_exit_device", f'I heard “{uncertain[0]}”. What manufacturer and model should I put on the estimate?')
        part = re.sub(r"^(?:it is|it['’]s|use|I meant)\s+", "", message.strip(" .!?"), flags=re.I)
        if uncertain["device"].casefold() not in part.casefold():
            part += " " + uncertain["device"]
        d["hardware_verified"] = True
        d["scope"] = d["scope"][:uncertain.start()] + part + d["scope"][uncertain.end():]
    if task.get("wait") == "closer_term":
        word = message.strip(" .!").casefold()
        if word in {"closer", "a closer", "door closer", "a door closer"}:
            d["scope"] = re.sub(r"\bclothes drawer\b", "door closer", d["scope"], flags=re.I)
        elif word in {"drawer", "a drawer", "clothes drawer", "keep drawer"}:
            d["term_checked"] = True
        else:
            return ask(task, "closer_term", "Which part should appear on the estimate: door closer or drawer?")
    if not d.get("term_checked") and re.search(r"\bclothes drawer\b",d["scope"],re.I) and re.search(r"\bdoor\b",d["scope"],re.I):
        return ask(task, "closer_term", "I heard “clothes drawer” on the door. Did you mean a door closer or a drawer?")
    task["standalone_card"] = {k: d[k] for k in ("customer", "address", "scope", "terms", "field_draft", "email",
                                             "labor_hours", "labor_type", "check_hours", "check_work") if d.get(k)}
    task['finished']=True
    return "\n".join(filter(None, [f"Estimate for {d['customer']}", d.get("address"), d["scope"], "Open the estimate to review parts and pricing."]))
