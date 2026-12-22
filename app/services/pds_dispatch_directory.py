"""Read-only, PDS-only identification for new dispatch and sales lead documents."""
from collections import defaultdict
from fastapi import HTTPException
from functools import lru_cache
import json
import re
from unicodedata import normalize

from app.services.moses_intake_directory import address_key
from app.services.pds_dispatch_scope import concise_scope
from app.services.pds_ticket_directory import _active


def key(value):
    value=normalize("NFKD",str(value or "").casefold()).replace("&"," and ")
    return " ".join(re.findall(r"[^\W_]+",re.sub(r"[\u0300-\u036f'’]","",value)))


LEGAL=re.compile(r"(?:\s+(?:inc|incorporated|llc|l l c|llp|corporation|corp|company|co|ltd|limited))+$")
DBA=re.compile(r"\s*(?:\bd[ ./]*b[ ./]*a\b|\bdoing business as\b|\ba/k/a\b)\s*",re.I)
BRANCH=re.compile(r"\s*(?:\([^()]+\)|\s+[-–—]\s+[^-]+|\s+#\d+)\s*$")


def company(value):
    return LEGAL.sub("",key(value).removeprefix("the "))


def contact_name(value):
    pieces=str(value or "").split(",")
    return key(" ".join(reversed(pieces)) if len(pieces)==2 else value)


def digits(value):
    number=re.sub(r"\D","",str(value or ""))
    return number[-10:] if len(number)==10 or len(number)==11 and number.startswith("1") else ""


def phones(person):
    return {digits(person.get(k)) for k in ("phone","cell_phone","phone_number")}-{""}


def mailbox(record):
    return str(record.get("email") or "").strip().casefold()


def site_key(value):
    return address_key(str(value or "").replace("#"," suite "))


def same_site(a,b):
    if not a or not b or not re.match(r"\d+\s+\w",a):
        return False
    if a==b:
        return True
    short,long=sorted([a,b],key=len)
    return bool(len(short.split())>=3 and long.startswith(short+" ") and
                not re.match(r"(?:ste|unit|building|bldg|apt|floor|room|rm)\b",long[len(short)+1:]))


def usable(record):
    return _active(record) and record.get("active",True) and key(record.get("status")) not in ("inactive","disabled")


class Directory:
    def __init__(self,customers,contacts,sites):
        self.customers={}
        self.names=defaultdict(set)
        self.variants=defaultdict(set)
        self.aliases=defaultdict(set)
        self.branches=defaultdict(set)
        self.people=defaultdict(list)
        self.emails=defaultdict(list)
        self.sites=defaultdict(list)
        duplicate=set()
        for row in customers:
            if not usable(row) or not key(row.get("company_name")):
                continue
            ident=row["id"]
            if ident in self.customers:
                duplicate.add(ident)
            self.customers[ident]=row
        for ident in duplicate:
            del self.customers[ident]
        for ident,row in self.customers.items():
            name=row["company_name"]
            self.names[key(name)].add(ident)
            labels=DBA.split(name)
            for field in ("dba","alias","aliases","trade_name"):
                extra=row.get(field) or []
                labels.extend(extra if isinstance(extra,list) else str(extra).split(";"))
            for label in labels:
                if not label:
                    continue
                label=str(label).strip(" ,:-()") if label!=name else name
                self.aliases[key(label)].add(ident)
                variant=company(label)
                if variant:
                    self.variants[variant].add(ident)
                base=BRANCH.sub("",label)
                if base!=label and company(base):
                    self.branches[company(base)].add(ident)
            if row.get("address"):
                self.sites[ident].append(row["address"])
        for row in sites:
            if not isinstance(row,dict) or not row.get("address") or not usable(dict(row,id="site")):
                continue
            ident=row.get("customer_id")
            if not ident:
                names=self.names.get(key(row.get("customer") or row.get("company_name")),set())
                if len(names)==1:
                    ident=next(iter(names))
            if ident in self.customers:
                self.sites[ident].append(row["address"])
        for person in contacts:
            if not usable(person) or not person.get("name"):
                continue
            ident=person.get("customer_id")
            if not ident:
                names=self.names.get(key(person.get("company_name")),set())
                if len(names)==1:
                    ident=next(iter(names))
            if ident not in self.customers:
                continue
            entry=(ident,person)
            self.people[contact_name(person["name"])].append(entry)
            if mailbox(person):
                self.emails[mailbox(person)].append(entry)

    def resolve(self,fields):
        raw=fields.get("customer","")
        person=fields.get("contact","")
        address=site_key(fields.get("address"))
        mail,phone=mailbox(fields),phones(fields)
        result=dict(extracted_customer=raw,extracted_contact=person,customer_id="",contact_id="",choices=[])
        def done(status,reason):
            return dict(result,status=status,reason=reason)
        def agrees(row):
            return not ((mail and mailbox(row) and mail!=mailbox(row)) or
                        (phone and phones(row) and phone.isdisjoint(phones(row))))
        def verified(row):
            return agrees(row) and bool(mail and mail==mailbox(row) or phone & phones(row))
        names=self.names.get(key(raw),set())
        variants=self.variants.get(company(raw),set())
        branches=self.branches.get(company(raw),set())
        accounts=names|variants|branches
        contacts=(self.people.get(contact_name(person or raw),[]) if person or (raw and not accounts)
                  else self.emails.get(mail,[]))
        verified_ids={ident for ident,row in contacts if verified(row)}
        by_person=False
        if not accounts:
            people=self.people.get(contact_name(raw),[]) if raw else contacts
            if not people:
                return done("new" if raw else "none","No matching saved customer.")
            accounts={ident for ident,_ in people}
            by_person=True
            if raw and person and contact_name(raw)!=contact_name(person):
                verified_ids=set()
            if raw and not person:
                contacts=people
        at_site={ident for ident in accounts if any(same_site(address,site_key(v)) for v in self.sites[ident])}
        supported=accounts & verified_ids
        selected=accounts
        if at_site:
            selected=selected & at_site
        if verified_ids:
            selected=selected & verified_ids
        def label(ident):
            if ident in at_site:return "Service address"
            if ident in supported:return "Contact details"
            if ident in names:return "Customer name"
            if ident in variants:return "Business name or alias"
            if ident in branches:return "Branch name"
            return "Contact name"
        explicit_suffix=LEGAL.search(key(raw))
        exact=names|self.aliases.get(key(raw),set())
        strong=(not by_person and bool(exact or (variants and not explicit_suffix))
                or bool(supported) or bool(at_site and not by_person))
        if exact and not selected.intersection(exact):
            strong=False
        if len(selected)!=1 or not strong:
            for ident in sorted(accounts,key=lambda i:(i not in selected,self.customers[i]["company_name"]))[:8]:
                c=self.customers[ident]
                result["choices"].append(dict(id=ident,company_name=c["company_name"],address=c.get("address",""),reason=label(ident)))
            return done("suggest","Check the customer and service location.")
        ident=next(iter(selected))
        result["customer_id"]=ident
        fields["customer"]=self.customers[ident]["company_name"]
        if not person and not by_person:
            contacts=self.emails.get(mail,[]) if mail else []
        candidates=[row for owner,row in contacts if owner==ident and agrees(row)]
        if len(candidates)>1:
            candidates=[row for row in candidates if verified(row)]
        if len(candidates)==1 and (person or verified(candidates[0])):
            record=candidates[0]
            result["contact_id"]=record["id"]
            fields["contact"]=record["name"]
            for field,source in (("email","email"),("phone","phone_number"),("cell_phone","cell_phone")):
                value=record.get(source)
                if value and not fields.get(field) and not (field!="email" and digits(value) in phone):
                    fields[field]=value
        return done("matched",label(ident))


@lru_cache(maxsize=2)
def _cached(crm,site_path,version):
    sites=[]
    if site_path and site_path.is_file():
        data=json.loads(site_path.read_text(encoding="utf-8-sig"))
        sites=data if isinstance(data,list) else data.get("items",[])
    return Directory(*crm.ticket_phone_directory(),sites)


def directory(request):
    crm=getattr(request.app.state,"crm_store",None)
    if not crm or not hasattr(crm,"ticket_phone_directory"):
        return
    site_path=getattr(getattr(request.app.state,"address_store",None),"path",None)
    if not getattr(crm,"customers_path",None) or not getattr(crm,"contacts_path",None):
        return Directory(*crm.ticket_phone_directory(),[])
    def stamp(path):
        if path and path.exists():
            s=path.stat()
            return s.st_ino,s.st_mtime_ns,s.st_size
    stamps=tuple(stamp(p) for p in (crm.customers_path,crm.contacts_path,site_path))
    return _cached(crm,site_path,stamps)


def attach(request,result,pds):
    if not pds or not result.get("fields"):
        return result
    try:
        index=directory(request)
        if index:
            fields=dict(result["fields"])
            choice=index.resolve(fields)
            if choice["choices"]:
                from app.services.pds_roles import scope_text
                for option in choice["choices"]:
                    option["address"]=scope_text(str(option["address"] or ""))
            result.update(directory=choice,fields=fields)
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        result.setdefault("warnings",[]).append("Saved customers are unavailable. Verify these details before saving.")
    return result


LABELS={
    "customer":"customer","billing customer":"customer","company":"customer","customer name":"customer",
    "service address":"address","jobsite":"address","jobsite address":"address","job site":"address",
    "site contact":"contact","contact":"contact","site phone":"phone","site cell":"cell_phone",
    "site email":"email","contact email":"email","caller":"caller_name","work requested":"job_notes",
    "scope of work":"job_notes","work description":"job_notes","site instructions":"office_notes",
    "po number":"po_number","estimate number":"estimate_number","po":"po_number",
    "site address":"address","job site address":"address","site contact name":"contact",
    "contact name":"contact","contact phone":"phone","cell phone":"cell_phone",
    "requested work":"job_notes","scope":"job_notes","request description":"job_notes",
    "purchase order number":"po_number","purchase order":"po_number","job location":"address"
}


def labeled_request(text):
    """A complete, current structured request can bypass model latency. Leave free text to extraction."""
    fields={}
    body=re.sub(r"\A(?:(?:from|to|cc|date|subject|message-id|references):[^\n]*\n)+\s*","",text,flags=re.I)
    for line in body.splitlines():
        if re.match(r"^(?:>|on .+ wrote:|---+ ?original message|from:|--$)",line,re.I):
            break
        if not line.strip():continue
        if line.count("\t")==1 and key(line.split("\t",1)[0]) in LABELS:
            label,sep,value=line.partition("\t")
        else:
            label,sep,value=line.partition(":")
        field=LABELS.get(key(label))
        if not sep or not field or field in fields or not value.strip() or len(value)>500:
            return
        fields[field]=value.strip()
    if fields.get("customer") and fields.get("job_notes") and (fields.get("address") or fields.get("contact")):
        fields["job_notes"]=concise_scope(fields["job_notes"])
        return fields


def tabular_request(text, suffix):
    """Preserve non-request text and never feed separate jobs to a single-ticket parser."""
    import csv
    from io import StringIO
    delimiter = "," if suffix == ".csv" else "\t"
    if delimiter not in text:
        return text
    try:
        rows = [[v.strip() for v in row] for row in csv.reader(StringIO(text), delimiter=delimiter)
                if any(v.strip() for v in row)]
    except csv.Error:
        return text
    # Office text extraction prefixes each spreadsheet with its worksheet name.
    if suffix == ".xlsx" and rows and len(rows[0]) == 1:
        rows.pop(0)
    if not rows:
        return text
    def field(label):
        return LABELS.get(key(label))
    if all(len(row)==2 and field(row[0]) for row in rows):
        pairs = rows
    elif all(field(v) for v in rows[0]) and len(rows[0]) >= 2 and len(rows) > 1:
        if len(rows) > 2:
            raise HTTPException(422, "This sheet contains multiple rows. Select one request for this ticket.")
        if len(rows[1]) != len(rows[0]):
            return text
        pairs = list(zip(*rows))
    else:
        return text
    seen = set()
    result = []
    for label,value in pairs:
        if not value:
            continue
        if field(label) in seen:
            raise HTTPException(422, "Repeated request details. Select one request for this ticket.")
        seen.add(field(label))
        result.append(label.rstrip(":") + ": " + value)
    return "\n".join(result)
