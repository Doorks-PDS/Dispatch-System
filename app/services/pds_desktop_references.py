"""Office search aliases from receipts for the active QuickBooks Desktop company."""
from collections import defaultdict

from app.services import pds_desktop_directory as directory
from app.services import pds_desktop_items as items
from app.services import pds_desktop_posting as posting
from app.services import pds_qbwc as desktop
from app.services import pds_quickbooks_bridge as qb
from app.services import pds_quickbooks_numbering as numbering
from app.services import pds_quickbooks_purchase_orders as orders


def profile(request):
    state = getattr(request, "state", None)
    if not getattr(state, "auth_user", None) or getattr(state, "auth_role", "") not in {"office","office_admin"}:
        return None
    if request.session.get("active_platform") != "pds" or not getattr(request.app.state, "data_dir", None):
        return None
    return company_profile(request)


def company_profile(request):
    """Verified PDS connection used by office views and the inbound accounting worker."""
    path = desktop._path(request)
    if not path.exists() or qb._mode(request) != "desktop":
        return None
    record = qb._load(path)["items"]
    return record if record.get("verified_at") and record.get("origin") == desktop._origin() else None


def receipts(request, record):
    scope = directory.company_scope(record)
    return {key:p for key,p in qb._load(posting.journal(request))["items"].items()
            if p.get("scope") == scope and p.get("state") == "created"
            and p.get("reference") and p.get("txn")}


def document_aliases(request):
    record = profile(request)
    if not record:
        return {}
    result = {key:dict(number=p["reference"], job_id=p.get("values",{}).get("job_id",""), confirmed=False)
              for key,p in receipts(request,record).items()}
    scope = directory.company_scope(record)
    for key, ref in numbering._references(request).items():
        if ref.get("quickbooks_company_id") == scope and ref.get("quickbooks_number"):
            previous = result.get(key,{})
            result[key] = dict(number=ref["quickbooks_number"], job_id=ref.get("job_id") or previous.get("job_id",""), confirmed=True)
    return result


def job_reference_map(request):
    aliases = document_aliases(request)
    if not aliases:
        return {}
    # Older Desktop receipts predate the job ID snapshot. Resolve using the saved document's ID.
    if any(key.startswith("invoice:") and not ref["job_id"] for key,ref in aliases.items()):
        docs = request.app.state.documents_store.list_documents()
        attach_source_ids(aliases,docs,"invoice","number")
    if any(key.startswith("supplier_po:") and not ref["job_id"] for key,ref in aliases.items()):
        attach_source_ids(aliases,orders._source(request),"supplier_po","po_number")
    by_job = defaultdict(list)
    for key, ref in aliases.items():
        if ref["job_id"]:
            kind, local = key.split(":",1)
            by_job[ref["job_id"]].append(dict(kind=kind, local=local, number=ref["number"], confirmed=ref["confirmed"]))
    return by_job


def annotate_jobs(request, jobs):
    by_job = job_reference_map(request)
    for job in jobs:
        job_id = str(job.get("id") or "")
        if job.get("source") == "CURRENT" and job_id in by_job:
            job["qb_documents"] = by_job[job_id]


def attach_source_ids(aliases, records, kind, number_key):
    found = defaultdict(list)
    for doc in records:
        if kind == "invoice" and doc.get("type") != "invoice":
            continue
        key = kind+":"+str(doc.get(number_key) or "")
        if key in aliases and not aliases[key]["job_id"]:
            found[key].append(str(doc.get("job_id") or ""))
    for key, ids in found.items():
        if len(ids)==1:
            aliases[key]["job_id"]=ids[0]


def catalog_aliases(request, catalog):
    record = profile(request)
    if not record:
        return {}
    posted = receipts(request,record)
    by_code = defaultdict(set)
    for local in catalog:
        if isinstance(local,dict) and local.get("id") and not local.get("catalog_archived"):
            by_code[items.key(local.get("part_number"))].add(str(local["id"]))
    links = {}
    for post in sorted(posted.values(),key=lambda p:p.get("received_at","")):
        for line in post["values"]["lines"]:
            name = line.get("item","")
            remote = post.get("ids",{}).get("item:"+name)
            if not remote:
                continue
            local = line.get("local_id")
            if not local:
                candidates = by_code.get(items.key(line.get("code") or line.get("suggested")))
                if not candidates or len(candidates)!=1:
                    continue
                local = next(iter(candidates))
            links[local,post["kind"]] = (remote,name)
    result = defaultdict(list)
    run = items.status(record).get("run")
    current = {}
    if run and directory.database(request).exists():
        with directory.connection(request) as db:
            scope=directory.company_scope(record)
            for row in db.execute("SELECT l.local,d.id,d.name FROM links l JOIN desktop_items d ON d.id=l.remote AND d.run=? WHERE l.company=? AND l.kind='parts'", (run,scope)):
                links[row['local'],'catalog']=(row['id'],row['name'])
            ids = sorted({remote for remote,_ in links.values()})
            for i in range(0,len(ids),400):
                batch = ids[i:i+400]
                marks = ",".join("?" for _ in batch)
                for row in db.execute(f"SELECT id,name,part FROM desktop_items WHERE run=? AND id IN ({marks})",(run,*batch)):
                    current[row["id"]] = row
    for (local,kind),(remote,posted_name) in links.items():
        row = current.get(remote)
        result[local].append(dict(kind=kind, name=row["name"] if row else posted_name, list_id=remote,
                                  part_number=row["part"] if row else "",posted_name=posted_name))
    return result
