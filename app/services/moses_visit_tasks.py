"""Conversational entry points for the existing PDS visit editor and estimate generator."""
import re
from difflib import SequenceMatcher

from fastapi import HTTPException
from app.routers import pds_scheduling as scheduler
from app.services import moses_schedule_lookup as schedule
from app.services.pds_conversation_tasks import ask, review
from app.services.pds_visit_slot import ORDINALS, primary_visit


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
        if not any(r['id'] == task['job'] and r['visit_id'] == d['visit_id'] for r in schedule.visits(request,d['day'],{"person":"","label":"PDS"})):
            raise HTTPException(409, "That visit moved or was canceled. Check the schedule again.")
        scheduler.save_visit(task['job'], d['visit_id'], change, request)
        return f"Scheduled {d['names']} for {d['customer']} on {change.date}. " + d["slot"]
    day = schedule.day_from(message) if schedule.DAY.search(message) else d.get('day')
    if day:
        d['day'] = day
    target = re.sub(r"\b(?:"+"|".join(ORDINALS)+r") (?:job|stop)\b","visit",message,flags=re.I)
    if not task.get("wait") or schedule.NUMBER.search(target) or re.search(r"\b(?:job|ticket|visit)\b",target,re.I) and not task.get("job"):
        d["selector"] = target
    for i, name in enumerate(ORDINALS,1):
        if re.search(r"\b"+name+r" (?:job|stop)\b",message,re.I):
            d["order"]=i
    crew = re.search(r"\b(?:technicians?|techs?|crew)\s+(.+?)(?=\s+(?:for|to|on|at|as)\b|[,.;!?]?$)", message, re.I)
    if not crew:
        crew = re.search(r"\b(?:assign|schedule|put)\s+(.+?)\s+(?:to|on|for)\b",message,re.I)
        if crew and re.search(r"\b(?:job|ticket|visit)\b",crew[1],re.I):
            crew = None
    if not crew and re.search(r"\b(?:schedule|assign|put)\b",message,re.I):
        crew = re.search(r"\bwith\s+(?:the\s+)?(.+?)(?=\s+(?:on|for|as|tomorrow|today)\b|[,;.!?]|$)", message, re.I)
    if not crew:
        day_match = schedule.DAY.search(message)
        if day_match:
            crew = re.match(r"\s*,?\s*(?:with\s+)?([\w' -]+(?:\s+and\s+|\s+in\s+|\s*&\s*)[\w' -]+?)(?=\s*,|\s+as (?:the|their)|[.!?]*$)", message[day_match.end():], re.I)
    if crew or task.get("wait") == "names":
        raw = crew[1] if crew else message
        raw = re.sub(r"\s+(?:are|will be)\s+(?:the |our )?(?:two |both )?(?:technicians?|techs?|crew)\b.*$", "", raw, flags=re.I)
        raw = raw.strip(" .?!")
        people = scheduler._people(request)
        ids, names = [], []
        for entry in re.split(r"\s*(?:,|\band\b|\bin\b|&)\s*", raw, flags=re.I):
            if not entry.strip():
                continue
            matches = crew_member(entry.strip(), people)
            if len(matches) != 1:
                d.pop("crew", None)
                if matches:
                    choices = ", ".join(p["name"] for p in matches)
                    return ask(task, "names", f"Which {entry.strip()} did you mean? {choices}. Please give the crew names.")
                return ask(task, "names", f"I couldn’t match “{entry.strip()}” to a technician. Who should be on the crew?")
            if matches[0]['id'] not in ids:
                ids.append(matches[0]['id']);names.append(matches[0]['name'])
        if ids:
            d.update(crew=ids,names=' and '.join(names))
    if not day:
        return ask(task,'date','Which day should I schedule the visit?')
    rows=schedule.visits(request,day,{"person":"","label":"PDS"})
    # Stop order in this instruction is the new assignment, never a search filter.
    all_ids = [[r['id'],r['visit_id']] for r in rows]
    previous_choices = d.get("choices", [])
    followup = task.get("wait") == "job" and not schedule.DAY.search(message) and not schedule.NUMBER.search(message)
    if followup and previous_choices:
        live = [[r["id"], r["visit_id"]] for r in rows]
        if live != d.get("offered_day"):
            d.pop("choices",None)
            return ask(task,"job","The schedule changed. Please give the customer or job number again.")
        rows = [r for r in rows if [r["id"],r["visit_id"]] in previous_choices]
    if (task.get('wait') in ('names','date') or task.get('review') and not schedule.NUMBER.search(target) and not any(schedule.mentions_customer(target,r) for r in rows) and not re.search(r'\b(?:at|for|with)\s+(?:the )?[\w-]+\s+(?:job|visit)',target,re.I)) and d.get('selector'):
        query=d['selector']
    elif followup:
        query=message
    else:
        query=target
    candidates=schedule.choose(rows,query)
    if not candidates:
        return ask(task,'job',f"No matching visit on {day}. Which date or customer did you mean?")
    if len(candidates)>1:
        d['offered_day']=all_ids
        d['choices']=[[r['id'],r['visit_id']] for r in candidates]
        return ask(task,'job',"Which visit?\n"+"\n".join(f"{i}. {schedule.line(r)}" for i,r in enumerate(candidates,1)))
    row=candidates[0]
    d['selector']='#'+row['job_number']
    task['job']=row['id']
    if not d.get('crew'):
        return ask(task,'names','Who should be on the crew?')
    job=request.app.state.calendar_store.get_job(row['id'])
    visit=next((v for v in [primary_visit(job),*job.get('schedule_visits',[])] if v['id']==row['visit_id']),None) if job else None
    if not visit or visit['date']!=day:
        return ask(task,'job','The visit moved. Which visit should I schedule?')
    change=dict(date=day,employee_ids=d['crew'],expected={k:visit[k] for k in ('date','employee_ids','time','order')})
    if d.get('order'):
        change['order']=d['order']
    slot=schedule.visit_slot({'published_stop_order':change.get('order',visit['order']),'published_visit_time':visit['time']})['visit_label']
    d.update(change=change,visit_id=row['visit_id'],customer=row['customer'],slot=slot)
    return review(task,f"{row['customer']} · #{row['job_number']} · {day}\nCrew: {d['names']}\n{slot}")


def standalone(request, task, message):
    if request.state.auth_role not in {"office","office_admin"}:
        raise HTTPException(403,"Office access is required to start a standalone estimate.")
    d=task['fields']
    original = task["inputs"][0]
    action = r"(?:re[- ]?secure|furnish|install|replace|repair|adjust|provide|remove|supply|inspect|service)"
    scope = re.search(r"\b(?:to|for)\s+(" + action + r"\b.+?)(?=\s+for (?:the )?(?:customer|client)\b|$)", original, re.I)
    customer = re.search(r"\b(?:estimate|quote|proposal)\s+for\s+(?:(?:the\s+)?(?:customer|custer|client)\s+)?(.+?)(?=[,.]?\s+(?:the\s+)?(?:site\s+)?address\b|\s+at\s+\d|[,;]?\s+to\s+"+action+r"\b|[.!?]?$)", original, re.I)
    address = re.search(r"(?:\b(?:site\s+)?address\s*(?:is\b|:)\s*|\bat\s+(?=\d))(.+?)(?=\s*[,;.]?\s+to\s+" + action + r"\b|[.!?]?$)", original, re.I)
    if customer and not re.match(action+r"\b", customer[1], re.I):
        d.setdefault("customer", customer[1].strip(" .,;:"))
    if address:
        d.setdefault("address", address[1].strip(" .,;:"))
    if scope:
        d.setdefault("scope", scope[1].strip(" .,"))
    if task.get("wait") == "standalone_customer":
        d["customer"] = message.strip().rstrip("!?").strip()
    elif task.get("wait") == "standalone_scope":
        d["scope"] = message.strip(" .")
    if not d.get("customer"):
        return ask(task, "standalone_customer", "I can start an estimate without a job ticket. What customer name should appear on it?")
    if not d.get("scope"):
        return ask(task, "standalone_scope", f"What work should the estimate for {d['customer'].rstrip('.')} cover?")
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
    task["standalone_card"] = {k: d[k] for k in ("customer", "address", "scope") if d.get(k)}
    task['finished']=True
    return "\n".join(filter(None, [f"Estimate for {d['customer']}", d.get("address"), d["scope"], "Open the estimate to review parts and pricing."]))
