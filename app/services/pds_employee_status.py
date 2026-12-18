"""Preview and confirm a single PDS roster change. Login accounts are read only."""
from datetime import datetime, timezone
from hashlib import sha256
from hmac import compare_digest
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from app.services.file_transaction import file_transaction
from app.services.pds_roles import ACCOUNT_ROLES
from app.services.pds_staff_email_613 import _locked_store, _read_store
from app.services.pds_visit_slot import scheduled_visits

NAME = r"([^\W\d_]+(?:[.'’\- ][^\W\d_]+){0,7}?\.?)"
TITLE = r"(?:(?:the )?(?:employee|technician|tech|staff member) )?"
STATUS = r"(inactive|active)"
SCOPE = "This only changes the PDS employee roster. Login access, roles, pay records and existing assignments stay unchanged."


def parse(message):
    if not message or len(message)>200 or '\n' in message:
        return None
    text=' '.join(message.strip(' .!?').split())
    text=re.sub(r"^(?:(?:hey )?moses[, ]+)?(?:(?:can|could|would) you )?(?:please )?", "", text, flags=re.I)
    if re.search(r"\b(?:if|or|and|unless|except|maybe|might|never|not|don['’]t|temporarily|tomorrow|today|everyone|all|account|login|password|payroll|disable|access|job|order|part|service|customer|vendor|supplier|invoice|estimate|product|ticket)\b", text, re.I):
        return None
    for pattern in (
        rf"(?:set|update|change) (?:the )?(?:employee |employment |roster )?status (?:for|of) {TITLE}{NAME} to {STATUS}",
        rf"(?:set|make|mark|change|update) {TITLE}{NAME}(?:['’]s)?(?: (?:employee |employment |roster )?status)? (?:to |as )?{STATUS}(?: on the (?:employee )?roster)?",
    ):
        if match:=re.fullmatch(pattern,text,re.I):
            name, status=match.groups()
            return name,status.title()
    if match:=re.fullmatch(rf"(deactivate|reactivate|activate) {TITLE}{NAME}(?: on the (?:employee )?roster)?",text,re.I):
        return match[2], 'Inactive' if match[1].lower()=='deactivate' else 'Active'
    if match:=re.fullmatch(rf"(?:show|check|what is|what['’]s) (?:the )?(?:employee|employment|roster) status (?:of|for) {TITLE}{NAME}",text,re.I):
        return match[1], ''
    return None


def _guard(req):
    actor=getattr(req.state,'auth_user',None)
    if (req.session.get('active_platform')!='pds' or not isinstance(actor,dict) or not actor.get('id')
            or actor.get('role','office_admin')!='office_admin' or actor.get('active') is False
            or getattr(req.state,'auth_role',None)!='office_admin'):
        raise HTTPException(403,"Only a PDS office admin can review employee status.")
    return actor


def _visits(req, ids):
    path=getattr(getattr(req.app.state,'calendar_store',None),'path',None)
    if not path:
        raise HTTPException(503,'Check the PDS calendar before changing employee status.')
    try:
        today=datetime.now(ZoneInfo('America/Los_Angeles')).date().isoformat()
        jobs=json.loads(Path(path).read_text(encoding='utf-8'))['jobs']
        if not isinstance(jobs,list):
            raise ValueError
        upcoming=[]
        for row in scheduled_visits(jobs,calendar_only=True):
            if (row.get('platform') or 'pds')!='pds' or (row.get('date') or '')<today:
                continue
            staff=set(row.get('assigned_employee_ids') or []) | set(row.get('assigned_technician_ids') or [])
            staff.update(row.get('planned_employee_ids') or [])
            staff.update([row.get('assigned_lead_id'),row.get('planned_employee_id')])
            if ids.intersection(staff):
                upcoming.append((row['date'],row.get('job_number') or '',row.get('id') or '',row['visit_id']))
        return sorted(upcoming)
    except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
        raise HTTPException(503,'Check the PDS calendar before changing employee status.') from exc


def _key(value):
    return ' '.join(str(value or '').replace('’',"'").casefold().split())


def _match(rows, users, name, actor):
    selected=[e for e in rows if _key(e.get('name'))==_key(name)]
    if len(name.split())<2:
        options=[e['name'] for e in rows if _key(e.get('name')).startswith(_key(name)+' ')]
        hint=' Possible matches include '+', '.join(sorted(options)[:4])+'.' if options else ''
        raise HTTPException(409,'Use the full employee name.'+hint)
    if len(selected)!=1:
        raise HTTPException(409,'I need one exact employee profile. Check the full name in Employees. Login accounts are separate.')
    emp=selected[0]
    ident,mail,link=emp.get('id'),_key(emp.get('email')),emp.get('login_user_id')
    linked=[u for u in users if (u.get('id') and u['id'] in (link,ident))
            or _key(u.get('name') or u.get('username'))==_key(name) or mail and _key(u.get('email'))==mail]
    login=linked[0] if len(linked)==1 else {}
    uid=login.get('id')
    if (not ident or len(linked)>1 or link and link!=uid or login and not uid or
            any(e is not emp and (e.get('id')==ident or mail and _key(e.get('email'))==mail or
                uid and uid in (e.get('id'),e.get('login_user_id'))) for e in rows)):
        raise HTTPException(409,'Check overlapping employee names, IDs or login links in Employees.')
    if (ident==actor['id'] or uid==actor['id'] or _key(name)==_key(actor.get('name'))
            or mail and mail==_key(actor.get('email'))):
        raise HTTPException(409,'You cannot change your own employee status here.')
    for record in (emp,login):
        if record and (record.get('role') not in ACCOUNT_ROLES or record.get('role')=='office_admin'
                or record.get('deleted_at') or record.get('archived') or record.get('archived_at')
                or record.get('intake_complete') is False or record.get('staff_intake_id') and not record.get('intake_complete')
                or not isinstance(record.get('active',True),bool)):
            raise HTTPException(409,'This profile requires a separate office review.')
    return emp,login


def _review(req,command):
    actor=_guard(req)
    parsed=parse(command)
    if not parsed:
        raise HTTPException(422,'Name one employee and specify active or inactive.')
    name,target=parsed
    payload=_read_store(getattr(req.app.state,'employees_store',None),'Employee directory')
    users=_read_store(getattr(req.app.state,'users_store',None),'Login directory')['items']
    emp,login=_match(payload['items'],users,name,actor)
    active=emp.get('active',True)
    current=str(emp.get('status') or ('Active' if active else 'Inactive')).strip().title()
    if current not in ('Active','Inactive') or ('active' in emp and active!=(current=='Active')):
        raise HTTPException(409,'Check the conflicting employee status fields in Employees.')
    name=emp['name']
    if not target or target==current:
        return {'answer':f'{name} is {current.lower()} on the employee roster. No changes made.'},None,None
    visits=_visits(req,{emp['id'],login.get('id')}-{None,''})
    note='No visits found from today forward.'
    if visits:
        note=f"Review {len(visits)} upcoming visit{'s' if len(visits)!=1 else ''}, starting {visits[0][0]}."
    if not login or login.get('active') is False:
        note+=' This profile has no matching active sign-in. A roster change cannot enable one.'
    elif target=='Inactive':
        note+=' Future crew reminders may exclude this employee. Their login remains active.'
    data=dict(name=name,current=current,target=target,note=note,scope=SCOPE)
    identity=[actor['id'],command,data,visits,emp['id'],emp.get('updated_at'),emp.get('role'),
              login.get('id'),login.get('updated_at'),login.get('role')]
    data['stamp']=sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()
    return data,payload,emp


def _clarified_name(command,history):
    """Only fill the requested first name on the immediate, unambiguous clarification turn."""
    if (len(history)<2 or history[-2].get('role')!='user' or history[-1].get('role')!='assistant'
            or not history[-1].get('content','').startswith('Use the full employee name.')):
        return None
    initial=parse(history[-2].get('content',''))
    name=command.rstrip(' .!')
    if (not initial or not initial[1] or len(initial[0].split())!=1 or len(name)>110
            or not re.fullmatch(NAME,name) or not _key(name).startswith(_key(initial[0])+' ')):
        return None
    return f'Mark employee {name} {initial[1].lower()}'


def chat(req,payload):
    command=payload.message.strip()
    p=req.session.get('active_platform')
    if p=='pds' and not parse(command):
        command=_clarified_name(command,getattr(payload,'history',[]) or []) or command
    parsed=parse(command)
    if not parsed or p not in ('pds','sdc') or getattr(getattr(payload,'task_context',None),'attachment_id',None):
        return
    if p=='sdc':
        if not re.search(r'\b(employee|roster|employment|staff member)\b',command,re.I):
            return
        return dict(workspace=p,read_only=True,navigation=[],matches=[],answer='Atlas cannot change a PDS employee from SDC.')
    result=dict(workspace=p,read_only=True,navigation=[],matches=[])
    try:
        data,_,_=_review(req,command)
    except HTTPException as exc:
        return dict(result,answer=exc.detail)
    if 'answer' in data:
        return dict(result,**data)
    proposal=dict(command=command,stamp=data['stamp'])
    result['navigation']=[dict(target='employee_status',label='Review employee status',proposal=proposal)]
    return dict(result,answer=f"{data['name']} · {data['current']} → {data['target']}\n{data['note']}\n{SCOPE} Nothing has been changed.")


def confirm(req,command,stamp,*,apply=False):
    _guard(req)
    users=getattr(req.app.state,'users_store',None)
    if not getattr(users,'path',None):
        raise HTTPException(503,'Check the employee and login directories before editing.')
    # Match the lock order used by PDS staff intake. No login writes.
    with file_transaction(users.path), _locked_store(req):
        data,payload,emp=_review(req,command)
        if not data.get('stamp') or not compare_digest(data['stamp'],stamp):
            raise HTTPException(409,'The employee or schedule changed. Ask Moses for a fresh review.')
        if not apply:
            return data
        now=datetime.now(timezone.utc).isoformat()
        if not isinstance(payload.get('roster_changes',[]),list):
            raise HTTPException(503,'Check employee history before updating the roster.')
        payload.setdefault('roster_changes',[]).append(dict(employee_id=emp['id'],previous=data['current'],
            status=data['target'],actor=req.state.auth_user['id'],changed_at=now))
        emp.update(status=data['target'],active=data['target']=='Active',updated_at=now)
        req.app.state.employees_store._save(payload)
        return dict(ok=True,name=emp['name'],status=emp['status'])
