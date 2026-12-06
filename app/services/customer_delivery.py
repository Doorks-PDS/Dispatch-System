"""PDS customer document delivery. Only explicit overrides occupy persistent storage."""
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from fastapi import HTTPException
from pydantic import BaseModel, Field, field_validator
from app.services.file_transaction import file_transaction, atomic_write_text

BOTH = {"cheesecake", "cheesecake factory", "north italia", "board and brew"}
INVOICES = {"viasat", "via sat", "irvine company", "cbre"}


def defaults(company):
    name=re.sub(r"\s+(?:[-–—]\s+|#\s*\d).*?$","",str(company or "").casefold()).strip()
    name=" ".join(re.findall(r"[a-z0-9]+",name.replace("&"," and ")))
    name=re.sub(r"^the |\s+(?:inc|llc|corporation|corp)$","",name).strip()
    # The directory also uses unpunctuated store locations and CBRE site names.
    if re.match(r"^(?:board and brew|north italia|cheesecake factory)\b",name):
        name=next(brand for brand in ("board and brew","north italia","cheesecake factory") if name.startswith(brand))
    if re.match(r"^cbre\s*(?:[-(/]|property management\b)",str(company or "").strip(),re.I):
        name="cbre"
    return {"estimate":name in BOTH,"invoice":name in BOTH|INVOICES,"url":""}


class Change(BaseModel):
    estimate: bool | None = None
    invoice: bool | None = None
    url: str | None = Field(default=None,max_length=2000)

    @field_validator("url")
    @classmethod
    def portal_url(cls,value):
        if not value:return value
        value=value.strip()
        u=urlsplit(value)
        if (u.scheme!="https" or not u.hostname or u.username is not None or u.password is not None
                or "\\" in value or any(ord(c)<33 for c in value)):
            raise ValueError("Enter a full HTTPS portal address without login credentials.")
        return value


def path(request):
    if request.session.get("active_platform")!="pds" or not getattr(request.state,"auth_user",None):
        raise HTTPException(403,"Open the PDS workspace.")
    return Path(request.app.state.data_dir)/"pds_document_delivery.json"


def read(p):
    return json.loads(p.read_text()) if p.exists() else {}


def rows(request):
    saved=read(path(request))
    return [{"id":str(c["id"]),"name":c["company_name"],**defaults(c["company_name"]),**saved.get(str(c["id"]),{})}
            for c in request.app.state.crm_store.list_customers() if c.get("id") and c.get("company_name")]


def update(request,identifier,change,first_url=False):
    p=path(request)
    role=getattr(request.state,"auth_role","")
    if role not in {"office_admin","office"}:raise HTTPException(403,"Office access is required to change delivery settings.")
    company=next((c["company_name"] for c in request.app.state.crm_store.list_customers() if str(c.get("id"))==identifier),None)
    if not company:raise HTTPException(404,"Customer no longer exists.")
    fields=change.model_dump(exclude_none=True)
    with file_transaction(p):
        saved=read(p); overrides=saved.get(identifier,{})
        cfg={**defaults(company),**overrides}
        if first_url:
            if set(fields)!={"url"} or not fields["url"] or not (cfg["estimate"] or cfg["invoice"]):
                raise HTTPException(409,"Reopen the customer's upload settings.")
            if cfg["url"] and cfg["url"]!=fields["url"]:
                raise HTTPException(409,"A portal URL is already saved. Reopen the upload action.")
        saved[identifier]={**overrides,**fields}
        atomic_write_text(p,json.dumps(saved,ensure_ascii=False))
    return {"id":identifier,"name":company,**cfg,**fields}
