"""Open an employee's versioned crew profile with one change ready for review."""
import re

from app.routers import pds_scheduling as scheduling


def propose(request, text):
    intent = re.search(r"\b(?:crew profile|skill ratings?|crew preference|can lead a crew|cannot lead a crew|can.t lead a crew|preferred partner|dispatch priority|needs? a lead|always (?:works? with|assign)|pair|prefers? solo)\b", text, re.I)
    if not intent:
        return
    staff = [p for p in scheduling._people(request,include_unlinked=True) if p["role"] in scheduling.FIELD_ROLES]
    found = []
    for person in staff:
        name=person['name'].strip()
        match=re.search(r'(?<!\w)'+re.escape(name)+r'(?!\w)',text,re.I)
        if match:found.append((match.start(),match.end(),person))
    by_first={}
    for person in staff:
        short=person['name'].split()[0].casefold()
        by_first.setdefault(short,[]).append(person)
    for short,rows in by_first.items():
        for match in re.finditer(r'(?<!\w)'+re.escape(short)+r'(?!\w)',text,re.I):
            if any(a<=match.start()<b for a,b,_ in found):continue
            if len(rows)>1:
                return dict(workspace='pds',read_only=True,answer='Which employee? Use their full name.',editor_preview=[p['name'] for p in rows])
            found.append((match.start(),match.end(),rows[0]))
    matched=[(a,p) for a,_,p in sorted(found,key=lambda v:v[0])]
    if not matched:return
    person=matched[0][1]
    if person["id"] not in {e.get("id") for e in request.app.state.employees_store.list()}:
        return
    item=scheduling.read_skills(person["id"],request)
    proposal=dict(revision=item["revision"])
    display=person["name"]
    profile=item["profile"]
    if len(matched)==2 and re.search(r"\b(?:pair|preferred partner)\b",text,re.I):
        partner=matched[1][1]
        proposal.update(key="partner_id",value=partner["id"])
        old=next((p["name"] for p in staff if p["id"]==profile.get("partner_id")),"No preference")
        display+=f" · Preferred partner · {old} → {partner['name']}"
    elif len(matched)>1:
        return
    else:
        rules=(
            (r"\b(can(?:not|'t)|can) lead a crew\b","can_lead_crew",lambda m:m[1].casefold()=="can","Can lead a crew"),
            (r"\b(?:needs? a lead|always works? with (?:a lead|someone))\b","crew_preference",lambda m:"partner_required","Crew assignment"),
            (r"\bprefer(?:s)? solo\b","crew_preference",lambda m:"solo_preferred","Crew assignment"),
            (r"\bdispatch priority (?:to |is |as )?(first(?: choice)?|preferred|standard)\b","dispatch_priority",lambda m:m[1].split()[0].casefold(),"Dispatch priority"))
        if not re.search(r"\b(?:can|does|should|could|which|who|how)\b",text.split()[0],re.I) and not text.rstrip().endswith('?'):
            for pattern,key,value,label in rules:
                m=re.search(pattern,text,re.I)
                if m:
                    proposal.update(key=key,value=value(m))
                    old=profile.get(key,{"dispatch_priority":"standard","crew_preference":"flexible"}.get(key,False))
                    display+=f" · {label} · {old} → {proposal['value']}".replace('_',' ')
                    break
    return dict(workspace='pds',read_only=True,answer='Review the crew profile.',editor_preview=[display],
                navigation=[dict(target='crew_profile',label='Review crew profile',person=person['id'],name=person['name'],role=person['role'],proposal=proposal)])
