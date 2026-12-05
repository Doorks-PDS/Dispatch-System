"""Conversation for placing a ticket on a planning date without publishing a crew or time."""
import re

from app.routers import pds_calendar_queue as queue
from app.services import moses_visit_moves as moves

BIN = re.compile(r"\b(?:open work(?: bin| queue)?|scheduling (?:bin|queue)|unscheduled (?:work|jobs)|(?:the |our )?(?:dispatch|calendar) (?:bin|queue))\b", re.I)
PLACE = re.compile(r"\b(?:put|place|move|pencil|drop|schedule|add)\b", re.I)
READ = re.compile(r"\b(?:what|which|list|show|anything|how many)\b", re.I)
COMPOUND = re.compile(r"\b(?:first|second|third|crew|assign|email|text|notify|am|pm|a\.m|p\.m|o.clock|noon|midnight)\b|\d:\d\d|\d\s*(?:am|pm)\b|\bat\s+\d{1,2}\b(?!\s+(?:\w+\s+)?(?:street|st|road|rd|avenue|ave|dr|drive|lane)\b)", re.I)
CONDITIONAL = re.compile(r"\b(?:what if|suppose|hypothetically|maybe|might|unless|if|don't|do not|hold off)\b", re.I)
FILLER = set("hey moses please um uh like actually can could would you we i just wanna want need to put place move drop add pencil schedule in into on from the this that for job jobs lead dispatch task at one it instead okay wait no sorry mean make lets onto our a which is let's switch change use date and thanks".split())


PARTS_QUERY = re.compile(r"\b(?:parts on order|parts (?:are )?(?:we(?:'re)? |we are )?waiting (?:on|for)|(?:waiting|awaiting) (?:on |for )?parts)\b", re.I)

def intent(message):
    has_bin = BIN.search(message)
    if (has_bin or PARTS_QUERY.search(message)) and re.search(r"\b(?:what|which|list|show|anything|how many|are there)\b", message, re.I) and not re.search(r"\b(?:move|drop|place|put|add|pencil)\b", message, re.I):
        return "calendar_queue_list"
    if has_bin and PLACE.search(message):
        return "calendar_placement"
    if READ.search(message) and (has_bin or re.search(r"\b(?:still )?needs? a (?:calendar )?date\b", message, re.I)):
        return "calendar_queue_list"
    return ""


def query_words(message):
    text = BIN.sub(" ", message)
    text = moves.NAMED_DATE.sub(" ", moves.schedule.DAY.sub(" ", text))
    return [w for w in re.findall(r"[\w-]+", text.casefold()) if w not in FILLER]


def advance(request, task, message, confirm):
    from app.services.pds_conversation_tasks import ask, review

    queue._dispatcher(request)
    data = task["fields"]
    if confirm:
        row = data["selected"]
        queue.place(row["id"], queue.Placement(kind=row["kind"], day=data["day"], previous=row["previous"],
                                               revision=row["revision"], expected_status=row.get("status"), expected_ticket=(row["title"],row["address"],row["number"])), request)
        task.update(finished=True, schedule_changed=True)
        detail = "Kept the task’s assignee." if row["kind"] == "task" else "Review crew and arrival time in the scheduler."
        verb = "Placed" if row["kind"] == "task" else "Marked as Scheduled:"
        return f"{verb} {row['title']} on {data['day']}. {detail}"
    from app.services.moses_ticket_cards import present, queue_card
    rows = queue.queue_items(request)
    if task["kind"] == "calendar_queue_list":
        task["finished"] = True
        if PARTS_QUERY.search(message):
            rows = [r for r in rows if r['bucket'] == 'parts_on_order']
        elif re.search(r"\bdispatch (?:bin|queue)", message,re.I):
            rows = [r for r in rows if r['bucket'] == 'dispatch']
        if not rows:
            return "No matching open work." if PARTS_QUERY.search(message) else "Open work is clear."
        present(task,f"{len(rows)} open work item(s) to place."+(" Showing the first five." if len(rows)>5 else ""),[queue_card(r) for r in rows[:5]])
        preview = "\n".join(label(row) for row in rows[:5])
        return f"{len(rows)} open work item(s) to place.\n{preview}" + ("\nOpen the calendar to search the rest." if len(rows)>5 else "")
    rows = [row for row in rows if not (row.get("task") or {}).get("repeat_months")]
    if CONDITIONAL.search(message) or COMPOUND.search(message):
        task["finished"] = True
        return "The open-work calendar can pencil in a date. Open the visit scheduler for a promised time, crew, or customer message. I haven’t changed the ticket."
    # A spoken correction can replace both the day and the site. Discard the earlier proposal.
    correction = re.split(r"(?:[,;]\s*|\s+)(?:no[, ]+(?:actually|sorry)|wait[, ]+actually|sorry[, ]+make (?:it|that)|I mean)\s+", message, flags=re.I)
    spoken = correction[-1]
    day = moves.parse_day(spoken, "destination")
    words = query_words(spoken)
    if len(correction)>1:
        if not words and day:
            words = query_words(correction[0])
        if not day and words:
            day = moves.parse_day(correction[0], "destination")
    if day:
        data["day"] = day
    elif moves.NAMED_DATE.search(spoken) or moves.schedule.DAY.search(spoken):
        data.pop("day",None)
    if words:
        matches = [r for r in rows if all(w in queue.searchable_text(r) for w in words)]
        shortlist = data.pop("shortlist", [])
        if shortlist and not intent(message):
            narrowed = [r for r in matches if r["id"] in shortlist]
            if narrowed:
                matches = narrowed
        data.pop("selected",None)
        if len(matches) != 1:
            if matches:
                present(task,"Which site should I place? Give me the job number or street.",[queue_card(r) for r in matches[:6]])
                data["shortlist"] = [r["id"] for r in matches]
                return ask(task,"site","Which site should I place? Give me the job number or street.\n"+"\n".join(label(r) for r in matches[:6]))
            return ask(task,"site","I couldn’t match that open work. Which customer, street, or ticket number should I look for?")
        row = matches[0]
        data["selected"] = {k:row.get(k) for k in ("id","kind","title","number","address","previous","revision","status")}
    row = data.get("selected")
    if not row:
        return ask(task,"site","Which open work item? Give me the customer, street, or job number.")
    if not data.get("day"):
        return ask(task,"day",f"What date should I pencil in for {label(row)}?")
    detail = "keep its current assignee" if row["kind"] == "task" else "mark it Scheduled and review crew and time"
    return review(task,f"Place {label(row)} on {data['day']} and {detail}?")


def label(row):
    return " · ".join(v for v in (row["title"], row["address"], "#"+row["number"] if row["number"] else "") if v)
