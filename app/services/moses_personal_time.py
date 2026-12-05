"""Collect a signed-in employee's dates and hours for the normal personnel records."""
import re

from app.services import moses_schedule_lookup as schedule, moses_visit_moves as moves
from app.services import pds_timecard_dictation as dictation, pds_timecard_staff as staff
from app.services.moses_visit_tasks import crew_member
from app.services.pds_conversation_tasks import YES, ask, review


def intent(text):
    if re.search(r"\b(?:how many|show|who|how do|balance|approve|approval|delete|don't|do not|what if|policy|did i|already)\b",text,re.I):
        return ""
    if re.search(r"\b(?:time\s?card|timesheet)\b",text,re.I) and re.search(
            r"\b(?:fill|make|add|enter|log|file|record|submit|start|create|worked|clocked|my)\b",text,re.I):
        return "personal_timecard"
    if re.search(r"\b(?:time[- ]?off|vacation|PTO|days? off)\b",text,re.I) and re.search(
            r"\b(?:request|take|need|file|submit|put in|fill out|book)\b",text,re.I):
        return "personal_leave"
    return ""


def dates(text):
    # A weekday immediately before a calendar date describes the same day.
    pattern=r"(?:(?:"+ "|".join(schedule.WEEK)+r"),?\s+)?(?:"+moves.NAMED_DATE.pattern+r")|"+schedule.DAY.pattern
    numeric = r"\b(\d{1,2})/(\d{1,2})(?:/(\d{4}))?\b"
    result = []
    for match in re.finditer(numeric + "|" + pattern, text, re.I):
        if match[1] is None:
            result.append(moves.parse_day(match[0], "destination"))
            continue
        from datetime import date
        year = int(match[3]) if match[3] else schedule.office_today().year
        try:
            result.append(date(year, int(match[1]), int(match[2])).isoformat())
        except ValueError:
            result.append("")
    return result


def leave_form_fields(text, names):
    """Draft editable fields for the existing request form, without creating a request."""
    from app.services.pds_conversation_tasks import digits
    from app.services import moses_reminder_notes
    fields, questions = {}, []
    note = re.search(r"\b(?:notes?|reason)(?:\s+is)?\s*[:=,]\s*(.+)|\bbecause\s+(.+)", text, re.I)
    if note:
        fields["notes"] = (note[1] or note[2]).strip()
        text = text[:note.start()]
    if names:
        people = [{"name": name} for name in names if name.strip()]
        tokens = re.findall(r"\b" + moses_reminder_notes.name_pattern(people) + r"\b", text, re.I)
        matched = {name for name in names for word in tokens if word.casefold() in {name.casefold(), name.split()[0].casefold()}}
        if len(matched) == 1:
            fields["employee"] = matched.pop()
        elif matched:
            questions.append("Choose the employee for this request.")
    found = dates(text)
    if 1 <= len(found) <= 2 and all(found) and found[0] <= found[-1] and (
            len(found) == 1 or re.search(r"\b(?:to|through|thru|until)\b|\s[–-]\s", text, re.I)):
        fields.update(start=found[0], end=found[-1])
    else:
        questions.append("Choose the first and last date.")
    unpaid = re.search(r"\b(?:unpaid|without (?:using )?pto|no pto|(?:don['’]t|do not) (?:use|take) (?:my )?pto)\b", text, re.I)
    if unpaid:
        fields.update(use_pto=False, pto_hours=0)
    elif re.search(r"\b(?:pto|paid time off)\b", text, re.I):
        fields["use_pto"] = True
        hours = re.findall(r"\b(\d+(?:\.\d+)?)\s*(?:hours?|hrs?)\b", digits(text), re.I)
        if len(hours) == 1 and float(hours[0]) > 0 and not re.search(r"per day|each day|a day", text, re.I):
            fields["pto_hours"] = float(hours[0])
        else:
            questions.append("Enter the total PTO hours.")
    return {"fields": fields, "questions": questions}


def card_recipient(text, waiting):
    # Only interpret an employee in a recipient clause or a response to the employee prompt.
    # Keep dates, shift hours and free-text notes out of the name matcher.
    clause = re.split(r"\b(?:notes?|reason)\s*[:=]", text, maxsplit=1, flags=re.I)[0]
    marker = re.search(r"\b(?:time\s?card|timesheet)\b", clause, re.I)
    possessive = re.search(r"([\w'-]+(?:\s+[\w'-]+){0,3})[’']s\s+(?:time\s?card|timesheet)", clause, re.I)
    if possessive:
        prefix = re.split(r"\b(?:for|enter|file|submit|create|log|add|record|do|out|in|update|make)\s+", possessive[1], flags=re.I)
        return prefix[-1].strip()
    if marker and re.search(r"\bmy\s*$", clause[:marker.start()], re.I):
        return "me"
    parts = re.split(r"\b(?:on behalf of|for|instead of)\s+", clause, flags=re.I)
    parts = parts[1:] if len(parts) > 1 else ([clause] if waiting and not marker else [])
    for part in parts:
        part = moves.NAMED_DATE.sub(",", schedule.DAY.sub(",", part))
        part = re.split(r"\b(?:from|worked|working|clocked|on|with|shift|at|no lunch|lunch|instead)\b|[,;:.!?\d]", part, maxsplit=1, flags=re.I)[0].strip()
        if part and part.casefold() not in {"the", "a", "next", "this", "last"}:
            return part
    return ""


def card_worker(request, task, text, commit):
    d = task["fields"]
    office = request.state.auth_role in {"office", "office_admin"}
    if commit:
        if not d.get("employee_id"):
            raise ValueError("The timecard needs a field employee. Tell me who worked the shift.")
        person = staff.resolve(request, d["employee_id"])
        if person["name"] != d.get("name"):
            raise ValueError("The employee name changed. Select the employee again.")
        return person, ""
    subject = card_recipient(text, task.get("wait") == "person")
    if subject.casefold() in {"me", "myself", "my own", "mine"}:
        subject = ""
        d.pop("employee_id", None)
    if subject:
        people = crew_member(subject.rstrip("."), staff.field_staff(request))
        if len(people) != 1:
            d.pop("employee_id", None)
            names = " or ".join(p["name"] for p in people)
            return None, ("Which employee did you mean, " + names + "?" if names else "Who worked the shift? Choose a technician, lead or hybrid employee. Give me their name.")
        wanted = people[0]
        if not office and wanted["id"] != staff.resolve(request)["id"]:
            d.pop("employee_id", None)
            return None, "You can enter your own timecard here. Say “for me” or cancel."
        d["employee_id"] = wanted["id"]
    if office and not d.get("employee_id"):
        return None, "Who worked the shift? Choose a technician, lead or hybrid employee. Office staff can enter a timecard for them."
    person = staff.resolve(request, d.get("employee_id", ""))
    d.update(employee_id=person["id"], name=person["name"])
    return person, ""


def advance(request,task,text,commit):
    user=request.state.auth_user
    name=user.get("name") or user.get("username")
    if not name:
        raise ValueError("Set the name on your employee account before filing.")
    leave=task["kind"]=="personal_leave"
    d=task["fields"]
    person, recipient_question = (None, "") if leave else card_worker(request, task, text, commit)
    if commit:
        if leave and name!=d["name"]:
            raise ValueError("Your account name changed. Review this request again.")
        if leave:
            request.app.state.timeoff_store.create_item(dict(employee_name=name,start_date=d["start_date"],
                end_date=d["end_date"],notes=d.get("notes",""),status="pending"),operation_id=task["id"])
            return f"Submitted {name}’s time-off request for {d['start_date']} through {d['end_date']}. Pending approval."
        request.app.state.timecards_store.create(dict(**staff.entry_fields(request, person),date=d["date"],
            start_time=d["start"],end_time=d["end"],lunch_taken=d["lunch_taken"]=="yes",
            lunch_start=d.get("lunch_start",""),lunch_end=d.get("lunch_end",""),notes=d.get("notes","")),operation_id=task["id"])
        return f"Saved {person['name']}’s timecard for {d['date']}, {d['start']}–{d['end']}."
    if YES.fullmatch(text) and task.get("wait"):
        return task["last_question"]
    # Remove dates before detecting a named recipient. "For December 7"
    # describes the employee's shift, while "for Alex" names someone else.
    subject=schedule.DAY.sub(" ",moves.NAMED_DATE.sub(" ",text))
    on_behalf=re.search(r"\b(?:for|on behalf of)\s+([a-z][\w'-]*)",subject,re.I)
    if leave and (re.search(r"\b\w+'s\s+(?:time\s?card|time off)",subject,re.I) or
            (on_behalf and on_behalf[1].lower() not in {"me","my","myself","the","a","from","until","through","to","vacation","work","next","this","last"})):
        return ask(task,"person","I can file your own record here. Is this for you? Say “for me” or cancel.")
    if leave and task.get("wait")=="person" and not re.search(r"\b(?:me|mine|my own)\b",text,re.I):
        return task["last_question"]
    if leave:
        d["name"]=name
    note=re.search(r"\b(?:notes?|reason)\s*(?:is\s+|[:=]\s*)(.+)",text,re.I)
    if note:
        d["notes"]=note[1].strip()
        text=text[:note.start()]
    found=dates(text)
    if leave:
        if re.search(r"\b(?:half[- ]day|half (?:a |the )?day|hours? off|morning only|afternoon only|next week|next month)\b",text,re.I):
            return ask(task,"dates","Which full dates should I request? For partial days, enter the hours in the Time Off form.")
        if found and (len(found)>2 or not all(found) or found[-1]<found[0]):
            d.pop("start_date",None)
            return ask(task,"dates","What are the first and last days off? You can use YYYY-MM-DD.")
        if found:
            from datetime import date, timedelta
            from app.services.pds_conversation_tasks import digits
            length=re.search(r"\b(\d+) (?:work(?:ing)? |business )?days?\b",digits(text))
            if length and (int(length[1])<1 or int(length[1])>365 or re.search(r"business days|working days",text,re.I)):
                return ask(task,"dates","What are the exact start and end dates?")
            end=found[-1]
            if len(found)==1 and length:
                end=(date.fromisoformat(found[0])+timedelta(days=int(length[1])-1)).isoformat()
            d.update(start_date=found[0],end_date=end)
        if not d.get("start_date"):
            return ask(task,"dates","Which day or date range would you like to request off?")
        summary=f"Request time off for {name} · {d['start_date']} through {d['end_date']} · pending office approval"
    else:
        if re.search(r"\b(?:PTO|holiday|roll[- ]?up|double time|overnight)\b",text,re.I):
            task["finished"]=True
            return "Use the Time Card form for this entry so you can review its special hours."
        if found:
            if len(found)!=1 or not found[0]:
                d.pop("date",None)
            else:d["date"]=found[0]
        times=dictation.propose(text)
        # A follow-up about lunch must not overwrite the shift already entered.
        if re.match(r"^\s*(?:my |took )?(?:lunch|break)\b",text,re.I):
            times.pop('start',None);times.pop('end',None)
        main=re.split(r"\b(?:lunch|break)\b",text,maxsplit=1,flags=re.I)[0]
        shift=re.search("("+dictation.CLOCK+r")\s*(?:to|until|through|[-–])\s*("+dictation.CLOCK+")",main,re.I)
        if shift:
            times.update(start=dictation.clock(shift[1]),end=dictation.clock(shift[2]))
        if times.get("lunch_taken")=="no":
            d.pop("lunch_start",None);d.pop("lunch_end",None)
        d.update(times)
        if recipient_question:
            return ask(task, "person", recipient_question)
        if not d.get("date"):
            return ask(task,"date","Which date is this timecard for?")
        if not d.get("start") or not d.get("end") or d["start"]>=d["end"]:
            return ask(task,"shift","What were your shift start and end times? Include AM or PM.")
        if d.get("lunch_taken")!="no" and not (d.get("lunch_start") and d.get("lunch_end") and
            d["start"]<=d["lunch_start"]<d["lunch_end"]<=d["end"]):
            return ask(task,"lunch","What time did lunch start and end, or did you take no lunch?")
        lunch="No lunch" if d["lunch_taken"]=="no" else f"Lunch {d['lunch_start']}–{d['lunch_end']}"
        summary=f"{person['name']} · {d['date']} · Shift {d['start']}–{d['end']} · {lunch}"
    return review(task,summary+("\n"+d["notes"] if d.get("notes") else ""))
