"""Review a single staffing change against a published PDS visit."""
import re
from fastapi import HTTPException
from app.routers import pds_scheduling as scheduler
from app.services import moses_schedule_lookup as dates
from app.services.pds_visit_slot import primary_visit, visit_slot


_PREFIX = (r"(?:(?:hey[, ]+)?moses[, ]+)?(?:please )?(?:(?:could|would|can) you |i need you to )?"
           r"(?:please )?")
_NAME = r"[^\W\d_][\w’'-]*(?: [^\W\d_][\w’'-]*){0,2}"
_OLD = "(?P<out>"+_NAME+")"
_NEW = "(?P<in>"+_NAME+")"
_TARGET = (r" (?:the )?(?:(?:job|ticket|visit|dispatch|sales lead)\s*(?:number )?#?\s*|#)"
           r"(?P<number>\d{4}-\d{1,5}|\d{6})(?: (?:on )?(?P<day>"+dates.DAY.pattern+r"))?[.!?]*")
_COMMAND = re.compile(_PREFIX+r"(?:replace|swap|switch|substitute|add|take|pull|remove|put|use|assign) ",re.I)
_FORMS = [re.compile(_PREFIX+action+_TARGET,re.I) for action in (
    r"(?:replace|switch) "+_OLD+" with "+_NEW+" (?:on|for)",
    r"swap "+_OLD+" (?:for|with) "+_NEW+" (?:on|for)",
    r"(?:put|use|assign|substitute) "+_NEW+" (?:instead of|in place of|for) "+_OLD+" (?:on|for)",
    r"add "+_NEW+" to(?: the crew (?:on|for))?",
    r"(?:take|pull) "+_OLD+" off(?: of)?",
    r"remove "+_OLD+" from",
)]
_RISK = re.compile(r"\b(?:not|nor|and|or|maybe|if|unless|except|instead|parts?|hours?|hinges?|labor|notes?|description|contact|address|po|customer|invoice|estimate|phone|email|stock|closers?)\b",re.I)


def instruction(text):
    if not _COMMAND.match(text):
        return None
    for pattern in _FORMS:
        if match := pattern.fullmatch(text):
            change=match.groupdict()
            if not _RISK.search((change.get("out") or "")+" "+(change.get("in") or "")):
                return change
    return None


def _staff(name, roster, group=None):
    key = name.casefold()
    choices = [p for p in roster if group is None or p['id'] in group]
    exact = [p for p in choices if p['name'].casefold()==key]
    return exact or [p for p in choices if key in p['name'].casefold().split()[:1]]


def _guard(request,jobs,plan):
    from app.services.moses_dispatch_board import conflicts, absence_warnings
    roster={p['id']:p['name'] for p in scheduler.visit_roster(request)}
    if any(roster.get(i)!=name for i,name in plan['staff'].items()):
        raise HTTPException(409,"The roster changed. Review the assignment again.")
    day=plan["fields"]["date"]
    if day<dates.office_today().isoformat():
        raise HTTPException(409,"That visit is now in the past. Review the dispatch calendar.")
    if not getattr(request.app.state,"timeoff_store",None):
        raise HTTPException(409,"I couldn't check time off. Review the dispatch calendar before changing this crew.")
    off=absence_warnings(request,day,roster,[plan])
    if off:
        raise HTTPException(409,", ".join(off)+" has approved time off. Check the dispatch calendar.")
    if conflicts(jobs,day,[plan]):
        raise HTTPException(409,"This crew has a conflicting stop or start time. Check the dispatch calendar.")


def revise(request,task,message,commit):
    from app.services.moses_dispatch_board import FINISHED
    from app.services.pds_conversation_tasks import ask,review
    from app.services.moses_pds_office_613 import _read
    from app.services.moses_ticket_cards import present

    scheduler._dispatcher(request)
    f=task["fields"]
    change=f["crew_edit"]
    store=request.app.state.calendar_store
    jobs=_read(store.path,'jobs') if getattr(store,'path',None) else store.list_jobs()
    matches=[j for j in jobs or [] if j.get('job_number')==change['number'] and (j.get('platform') or 'pds')=='pds']
    def stop(reason):
        task['finished']=True
        return "No changes made. "+reason
    if len(matches)!=1:
        return stop("Check the ticket number. I need one matching PDS ticket.")
    job=matches[0]
    if (str(job.get("status","")).strip().casefold() in FINISHED|{"completed","closed","void"}
            or str(job.get("source","")).upper().startswith("LEGACY") or job.get("archived") or job.get("deleted_at")):
        return stop("Check the ticket status before changing its crew.")
    if commit:
        plan=f["proposal"]
        if (plan['job']!=job['id'] or plan['identity']!=identity(job)
                or plan['number']!=job.get("job_number")):
            return stop("The ticket changed. Please review it again.")
        _guard(request,jobs,plan)
        scheduler.save_visit(plan['job'],plan['visit'],scheduler.VisitChange(**f["change"]),request)
        task["schedule_changed"]=True
        return f"Scheduled {f['names']} for {job['customer']} on {f['date']}. No reminders sent."

    wait=task.get('wait')
    if wait=='date' and dates.DAY.fullmatch(message.strip(" .?!")):
        change['day']=message.strip(" .?!")
    elif wait in ('in','out') and re.fullmatch(_NAME,message.strip(" .?!")):
        change[wait]=message.strip(" .?!")
    elif f.get("proposal"):
        correction=re.sub(r" instead$","",message.strip(" .?!"),flags=re.I)
        edit=re.fullmatch(r"(?:actually[, ]+)?(?:use |make that |put )?("+_NAME+r")",correction,re.I)
        if not edit or not change.get('in') or _RISK.search(edit[1]):
            return stop("Give me the full revised crew instruction, including the job number.")
        change['in']=edit[1]
    day=dates.day_from(change['day']) if change.get('day') else None
    today=dates.office_today().isoformat()
    if change.get('day') and not day:
        return ask(task,'date','Which visit date? Use YYYY-MM-DD.')
    visits=[v for v in [primary_visit(job),*job.get('schedule_visits',[])]
            if v.get('date') and v['date']>=today and (not day or v['date']==day)]
    if not visits:
        return stop("I couldn't find an upcoming visit on that ticket for the requested day.")
    if len(visits)!=1:
        return ask(task,'date',f"Which visit for #{change['number']} at {job.get('address') or job['customer']}? "+
                   ", ".join(sorted(v['date'] for v in visits)))
    v=visits[0]
    if v['id']=='primary' and (job.get('assignment_tentative') or job.get('assigned_lead_id')
            or job.get('scheduled_date') and job['scheduled_date']!=v['date']
            or job.get('planned_employee_ids') and job['planned_employee_ids']!=v['employee_ids']):
        return stop("Please check this ticket’s lead or separate schedule plan in the visit editor.")
    ids=list(v['employee_ids'])
    roster=scheduler.visit_roster(request)
    people={p['id']:p['name'] for p in roster}
    if not ids or any(i not in people for i in ids):
        return stop("Choose an active crew for this visit in the schedule.")
    found={}
    for field in ('out','in'):
        if name:=change.get(field):
            candidates=_staff(name, roster, ids if field=='out' else None)
            if len(candidates)!=1:
                names=", ".join(p['name'] for p in candidates)
                return ask(task,field,("Which "+name+"? "+names if names else
                    ("Who should come off this crew? " if field=='out' else "Which active technician should join? ")+
                    "Give me their full name."))
            found[field]=candidates[0]['id']
    if found.get('in') in ids:
        return stop("That technician is already assigned.")
    after=ids.copy()
    index=after.index(found['out']) if 'out' in found else len(after)
    if 'out' in found:
        after.pop(index)
    if 'in' in found:
        after.insert(index,found['in'])
    if not after:
        return stop("That would leave the visit unstaffed. Name a replacement or review the ticket.")
    if len(after)>30:
        return stop("Check the crew size in the visit editor.")
    plan=dict(job=job['id'],visit=v['id'],number=job['job_number'],identity=identity(job),
              staff={i:people[i] for i in ids+after},fields=dict(date=v['date'],employee_ids=after,time=v['time'],order=v['order']))
    _guard(request,jobs,plan)
    expected={k:v[k] for k in ('date','employee_ids','time','order')}
    expected.update(technician_notes=v.get('technician_notes',{}),crew_note=v.get('crew_note',''))
    f.update(proposal=plan,change=dict(date=v['date'],employee_ids=after,expected=expected),
             names=" and ".join(people[i] for i in after),date=v['date'])
    task['job']=job['id']
    label=visit_slot(dict(published_stop_order=v['order'],published_visit_time=v['time']))['visit_label']
    row={k:job.get(k,'') for k in ('id','customer','address','job_number','kind','status')}
    present(task,"Save this crew change?",[{**row,"date":v['date'],"visit_id":v["id"],"visit_label":label,
            "crew":[people[i] for i in after],"source":"Proposed crew"}])
    before=" and ".join(people[i] for i in ids)
    note="\nThe departing technician’s private instructions will be removed." if found.get('out') in expected['technician_notes'] else ""
    return review(task,f"#{job['job_number']} · {job['customer']} · {job.get('address') or 'Address missing'}\n"
                  f"{v['date']} · {label}\n{before} → {f['names']}{note}\nThis visit only. No reminders will be sent.")


def identity(job):
    return [job.get(k) for k in ('customer','address','status','assignment_tentative','assigned_lead_id',
                                'scheduled_date','planned_employee_ids')]
