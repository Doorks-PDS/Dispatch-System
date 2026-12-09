"""Project supplier quote needs from current PDS recommendations and existing pricing requests."""
import re
import json
import hashlib
from pathlib import Path
from app.services.file_transaction import file_transaction, atomic_write_text

from fastapi import HTTPException
from app.routers import pds_supplier_quotes as rfqs

ASSEMBLIES = (
    ("Gate operator", r"(?:(?:slide|swing|sliding|vehicular|perimeter) )?gate (?:motor|operator)|operator (?:on|for) (?:the |a )?(?:slide |swing )?gate"),
    ("Security grille",r"(?:(?:rolling|coiling|slide[- ]folding|side[- ]folding|roll[- ]down|overhead|storefront) )*(?:security grilles?|security grills?|rolling grilles?|coiling grilles?)"),
    ("Rolling fire door",r"(?:rolling|coiling) fire doors?"),
    ("Rolling sheet door",r"rolling sheet doors?"),
    ("Rolling counter door",r"(?:(?:rolling|coiling) )?counter (?:doors?|shutters?)"),
    ("Glass",r"(?:store[- ]?front|door|sidelight|window|door lite) glass|(?:insulated|insulating) glass units?|glass lites?|IGUs?"),
    ("Glass", r"(?:(?:insulated|tempered|laminated|broken|cracked|damaged) )*(?:pieces? of glass|glass(?: lite| pane| panel| unit)?|glazing unit)"),
    ("Hollow metal frame",r"hollow[- ]metal (?:door )?frames?"),
    ("Hollow metal door",r"hollow[- ]metal (?:doors?|leaves|leaf)"),
    ("Storefront frame",r"(?:aluminum |aluminium )?store[- ]?front (?:door )?frames?"),
    ("Storefront door",r"(?:aluminum |aluminium )?store[- ]?front (?:doors?|leaves|leaf)"),
    ("Rolling steel door",r"(?:rolling[- ]steel|rolling service|overhead coiling|coiling steel) doors?"),
    ("Roll-up door",r"(?:roll[- ]up|coiling) doors?"),
    ("Gate",r"(?:(?:swing|rolling|slide|sliding|vehicular|perimeter|steel) )?gates?"),
    ("Door",r"(?:wood |metal |aluminum |entry |commercial )?doors?"),
    ("Frame",r"(?:door )?frames?"),
)
VERB = re.compile(r"\b(?:replac(?:es?|ing|ement(?: (?:of|for))?)|re-glaze|reglaze|furnish (?:and|&) install|f\s*&\s*i|install (?:a |an |new )?new|(?:quote|pricing) (?:for|on)|needs? (?:a |an )?new)\s+",re.I)
HARDWARE = re.compile(r"^\s*(?:[-/]\s*)?(?:(?:door |frame |operator |limit )?(?:locks?|hinges?|closers?|arms?|brackets?|switches?|motors?)|operators?|pivots?|hinges?|springs?|stops?|sweeps?|locks?|rollers?|arms?|motors?|track|gearbox|seals?|gasket|bead|hardware|sensor|panel clips?|exit (?:devices?|bars?)|panic (?:devices?|bars?|hardware)|push bars?|strikes?|thresholds?|handles?|switch|brackets?|bottom bars?|slats?|curtains?|guides?|limits?|photo eyes?|lite kit|glazing stops?)\b",re.I)
NEGATIVE = re.compile(r"\b(?:no need to|do not|don't|not (?:to|going to|recommend|necessary to)|instead of|rather than|avoid|declined to|if (?:we|they)|already)\b",re.I)
QUOTE_STATES={"quote","to be quoted","to be quoted/complete","complete/quote","sales lead","sales_lead"}


def assemblies(text, door_type=""):
    from app.services.pds_trade_terms import expand
    text,door_type=expand(text),expand(door_type)
    found=[]
    # Convert the common passive recommendation while leaving negated or completed work alone.
    text=re.sub(r"([^.;!?\n]+?)\s+(?:needs? to be replaced|(?:requires?|needs?) replacement|replacement (?:is )?recommended)\b",lambda m:m[0] if re.search(r"\b(?:not|no|never|without)\b",m[1],re.I) else "replace "+m[1].strip()+".",str(text or ""),flags=re.I)
    for clause in re.split(r"[.;!?\n]|\bbut\b",str(text or ""),flags=re.I):
        for action in VERB.finditer(clause):
            if NEGATIVE.search(clause[:action.start()]):
                continue
            tail=clause[action.end():].strip()
            chunks=re.split(r"\s+(?:and|&)\s+|,\s*",tail,flags=re.I)
            family=""
            for chunk in chunks:
                item=re.sub(r"^(?:(?:the|a|an|all|both|entire|existing|new|damaged|broken|cracked|bent|failed|shattered|pair of|two|one|\d+)\s+)+","",chunk,flags=re.I)
                match=next(((name, m) for name,pattern in ASSEMBLIES if (m:=re.match(r"(?:"+pattern+r")\b",item,re.I))),None)
                if not match and re.search(r"gate",door_type,re.I):
                    operator=re.match(r"(?:gate )?(?:operator|motor)\b",item,re.I)
                    if operator:
                        match=("Gate operator",operator)
                if not match:
                    break
                name,m=match
                if HARDWARE.match(item[m.end():]) or re.search(r"\b(?:already replaced|by others|by owner|by customer|not required)\b",chunk,re.I):
                    break
                if name in {"Door","Frame"}:
                    context=(family+" "+door_type).lower()
                    if "storefront" in context:
                        name="Storefront "+name.lower()
                    elif "hollow metal" in context:
                        name="Hollow metal "+name.lower()
                family=name
                if name not in found:
                    found.append(name)
    return found


def guard(request):
    if request.session.get("active_platform")!="pds" or request.state.auth_role not in {"office_admin","office"} or not request.state.auth_user:
        raise HTTPException(403,"PDS office access required for supplier pricing.")


def decisions_file(request):
    return Path(request.app.state.data_dir)/"moses_pds"/"supplier_quote_flags.json"


def disposition(request,job_id,action,reason,signature):
    guard(request)
    job=request.app.state.calendar_store.get_job(job_id)
    if not job or job.get("id")!=job_id:
        raise HTTPException(404,"That job is unavailable.")
    path=decisions_file(request)
    reason=" ".join(reason.split())
    with file_transaction(path):
        rows=json.loads(path.read_text()) if path.exists() else {}
        row=rows.setdefault(job_id,{})
        if action=="flag":
            if not reason:
                raise HTTPException(422,"Describe the item that needs pricing.")
            row.setdefault("manual",{})[reason]=True
            row.setdefault("handled",{}).pop(issue_key("Specialty item",reason),None)
        elif action=="handled":
            if not any(n["key"]==signature for item in queue(request)["items"] if item["id"]==job_id for n in item["needs"]):
                raise HTTPException(409,"The recommendation changed. Refresh the list.")
            row.setdefault("handled",{})[signature]=True
        atomic_write_text(path,json.dumps(rows))
    return {"saved":True}


def issue_key(name,reason):
    return hashlib.sha256((name+"|"+reason).encode()).hexdigest()


def queue(request):
    guard(request)
    return for_jobs(request, request.app.state.calendar_store.list_jobs())


def for_jobs(request, jobs):
    """Project pricing flags for jobs already authorized by the calling workflow."""
    path=decisions_file(request)
    flags=json.loads(path.read_text()) if path.exists() else {}
    requests=rfqs._read(rfqs._folder(request)/"requests.json")
    by_job={}
    for row in requests:
        by_job.setdefault(str(row.get("job_number") or "").strip().casefold(),[]).append(row)
    result=[]
    for job in jobs:
        status=str(job.get("status") or "").strip().casefold()
        if status in {"cancelled","canceled","invoiced","done","quote sent","complete","approved","parts on order","to be invoiced"} or job.get("sent_quote_number"):
            continue
        forms=[f for f in job.get("completion_forms") or [] if isinstance(f,dict)]
        forms.extend(f for f in job.get("recommendation_forms") or [] if isinstance(f,dict))
        active=status in QUOTE_STATES or (not status and job.get("kind")=="sales_lead")
        decision=flags.get(str(job.get("id") or ""),{})
        if not active and not decision.get("manual") and not any(f.get("ready_to_quote") is True for f in forms):
            continue
        findings={}
        for source in ([job] if active else []) + forms:
            keys=("recommendations","additional_recommendations","parts_required","description","job_notes","job_description","office_notes") if source is job else ("recommendations","additional_recommendations","parts_required")
            for key in keys:
                for name in assemblies(source.get(key),str(source.get("door_type") or job.get("door_type") or "")):
                    findings.setdefault(name,str(source[key]))
        needs=[]
        for name,reason in list(findings.items())+[("Specialty item",note) for note in decision.get("manual",{})]:
            evidence=reason
            reason=reason[:450]
            signature=issue_key(name,reason)
            if signature in decision.get("handled",{}):
                continue
            # A quote for hardware on the same job does not cover a replacement door.
            related=[r for r in by_job.get(str(job.get("job_number") or "").strip().casefold(),[]) if job.get("job_number") and (name in assemblies("Quote for "+str(r.get("description") or "")) + assemblies(r.get("description")) or str(r.get("description") or "").strip().casefold()==reason.strip().casefold())]
            statuses={r.get("status") for r in related}
            state=next((s for s in ("ready_for_estimate","quote_received","send_uncertain","awaiting_supplier","draft") if s in statuses),"needed")
            needs.append({"assembly":name,"reason":reason,"evidence":evidence,"status":state,"key":signature})
        if needs and job.get("id"):
            result.append({k:str(job.get(k) or "") for k in ("id","job_number","customer","status")} | {"address":job.get("address") or job.get("service_address") or job.get("jobsite_address") or "", "needs":needs})
    result.sort(key=lambda row:(row["customer"].casefold(),row["job_number"]))
    return {"items":result,"count":sum(any(n["status"]=="needed" for n in j["needs"]) for j in result)}
