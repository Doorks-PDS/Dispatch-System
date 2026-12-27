"""Open an editable proposal or a scoped admin form from an office conversation."""
import re
from datetime import timedelta


def handle(req,payload):
    text=payload.message.strip()
    role=req.state.auth_role
    if getattr(payload.task_context,'attachment_id',''):return
    admin=role=='office_admin'
    if admin and re.search(r'\b(?:settings|rules|preferences|limits?|allowance|buffer)\b',text,re.I):
        if re.search(r'\b(?:scheduling|scheduler|crew|travel|drive|flexible stops?|emergency slots?)\b',text,re.I):
            return dict(workspace="pds",answer="Review the scheduling rules in Business Settings.",navigation=[dict(target='crew_rules',label='Scheduling rules')])
        if re.search(r'\b(?:accounting|receipts?|packing slips?|purchase orders?)\b',text,re.I):
            return dict(workspace="pds",answer="Open Accounting Settings to review the paperwork and purchasing rules.",navigation=[dict(target='accounting_rules',label='Accounting rules')])
    hire=re.search(r'\b(?:onboard|add|hire|set up|intake)\s+(?:(?:a|the|our|new)\s+)*(?:employee|technician|tech|crew member)\b(?:\s+(?:named\s+)?([^,;.@\n]+))?',text,re.I)
    if admin and hire:
        name=re.split(r'\s+(?:as|with|email|phone|to|for|who)\b',hire[1] or '',flags=re.I)[0].strip(' :')
        if name.lower() in ('profile','account','login') or len(name.split())>4:name=''
        email=re.search(r'[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}',text)
        return dict(workspace="pds",answer="Review the new employee and enter their sign-in details.",navigation=[dict(target='employee_intake',label='Review new employee',name=name[:80],email=email[0] if email else '',role='tech')])
    if role not in ('office','office_admin'):return
    if (re.search(r'\b(?:week|weekly)\b',text,re.I) and re.search(r'\b(?:plan|propose|lay out|build|draft|fit|assign|organize)\b',text,re.I)
            and re.search(r'\b(?:crew|crews|jobs|visits|dispatch|leads|schedule|open work)\b',text,re.I)):
        from app.services import pds_week_planner as planner
        today=planner.office_today()
        next_week=not re.search(r'\bthis week\b',text,re.I)
        monday=today+timedelta(days=(7 if next_week else 0)-today.weekday())
        plan=planner.build(req,monday,req.app.state.calendar_store.list_jobs())
        names={p["id"]:p["name"] for p in plan["staff"]}
        preview=[f"{r['label']} · {r['reason']}" for r in plan['unplaced'][:3]]
        preview.extend(f"{r['day']} · stop {r['stop']} · {r['label']} · {', '.join(names[i] for i in r['staff'])} · {r['hours']:g} h" for r in plan["rows"][:8])
        return dict(workspace="pds",read_only=True,answer=f"Week of {monday:%b %d} · {len(plan['rows'])} proposed, {len(plan['held'])} flexible, {len(plan['unplaced'])} need review.",
                    editor_preview=preview,
                    navigation=[dict(target='crew_proposal',label='Review weekly schedule',next_week=next_week)])
