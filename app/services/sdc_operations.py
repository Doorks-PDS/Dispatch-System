"""Current handoff and reviewed chat intake for Saddleback and Atlas."""
import re
from datetime import datetime
from uuid import NAMESPACE_URL, uuid5
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from app.routers import workspaces as ws

FORMS = {
    "orders": ("SDC production order", ("Customer", "Item", "Notes"), ("customer","item","notes")),
    "software_leads": ("Atlas software inquiry", ("Company","Request","Contact","Email","Phone"), ("company","notes","contact","email","phone")),
}


def intake(text):
    match=re.fullmatch(r"(?:please )?(?:add|create|enter|log|record|start|open) (?:me )?(?:(?:an?|new|another) )*(?P<kind>(?:sdc |saddleback )?(?:production|door) order|sdc order|(?:atlas |software )+(?:sales )?(?:lead|inquiry))(?: (?:for|from) (?P<company>[^.;!?]+?))?(?: (?:about|for) (?P<details>.+?))?[.!? ]*",text.strip(),re.I)
    if not match:
        return None
    kind="orders" if match["kind"].lower().endswith("order") else "software_leads"
    title,fields,_=FORMS[kind]
    return {"title":title,"fields":list(fields),"collection":kind,"initial":[match["company"] or "",match["details"] or ""],
            "save_label":"Save SDC order" if kind=="orders" else "Save Atlas inquiry"}


def save_form(request,thread,turn,kind,values):
    _,_,keys=FORMS[kind]
    if not values[0] or not values[1]:
        raise HTTPException(422,"Enter a customer and item." if kind=="orders" else "Enter a company and request.")
    data=dict(zip(keys,values))
    if kind=="orders":
        data.update(status="Open",order_date=datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat())
    else:
        if data["email"] and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+",data["email"]):
            raise HTTPException(422,"Enter a valid email or leave it blank.")
        data.update(status="New",source="sdc_assistant")
    identity=uuid5(NAMESPACE_URL,"/".join(["sdc-chat",str(request.state.auth_user["id"]),thread,turn])).hex
    return ws._create("sdc",kind,ws.Record(data=data),request,source_id=identity)["item"]


def handoff(request):
    orders=ws.listing("sdc","orders",request)["items"]
    leads=ws.listing("sdc","software_leads",request)["items"]
    orders=[r for r in orders if str(r.get("status") or "").strip().lower() not in {"delivered","complete","completed","canceled","cancelled","closed"}]
    leads=[r for r in leads if str(r.get("status") or "").strip().lower() not in {"won","lost","closed"}]
    lines=[f"{len(orders)} open production order{'s' if len(orders)!=1 else ''}"]
    for r in sorted(orders,key=lambda r:str(r.get("order_date") or r.get("date") or r.get("created_at") or "9999"))[:3]:
        lines.append(" · ".join(str(s) for s in (r.get("customer"),r.get("item"),r.get("status") or "Status unrecorded") if s))
    lines+=["",f"{len(leads)} active Atlas {'inquiry' if len(leads)==1 else 'inquiries'}"]
    for r in sorted(leads,key=lambda r:str(r.get("next_follow_up") or r.get("created_at") or "9999"))[:3]:
        lines.append(" · ".join(str(s) for s in (r.get("company"),r.get("status") or "New") if s))
    return {"answer":"\n".join(lines),"workspace":"sdc","read_only":True,"internal_lookup":True,"matches":[],
            "navigation":[{"label":"Orders & Production","target":"sdc_orders"},{"label":"Sales & Inquiry Report","target":"sdc_sales_report"}]}
