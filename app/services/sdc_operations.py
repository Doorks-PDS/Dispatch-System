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


def focus_for(text):
    query = text.strip(" .?!").replace("’", "'")
    if re.fullmatch(r"(?:what(?:'s| is) on my plate|what should I (?:work on|do))(?: today)?",query,re.I):
        return "all"
    if re.fullmatch(r"(?:what|who|which (?:leads|inquiries)) (?:should I follow up (?:on|with)|need(?:s)? (?:a )?follow[- ]?up)(?: today)?",query,re.I):
        return "followups"
    if re.fullmatch(r"(?:which|what) (?:production |door )?orders need attention(?: today)?",query,re.I):
        return "orders"
    return ""


def handoff(request, focus=""):
    orders=ws.listing("sdc","orders",request)["items"]
    leads=ws.listing("sdc","software_leads",request)["items"]
    orders=[r for r in orders if str(r.get("status") or "").strip().lower() not in {"shipped","delivered","complete","completed","canceled","cancelled","closed"}]
    leads=[r for r in leads if str(r.get("status") or "").strip().lower() not in {"won","lost","closed"}]
    if focus == "followups":
        today = datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()
        due = sorted((r for r in leads if r.get("next_follow_up") and str(r["next_follow_up"])[:10]<=today), key=lambda r:r["next_follow_up"])
        lines = [f"{len(due)} Atlas follow-ups due through today."]
        lines.extend(" · ".join(filter(None,(r.get("company"),r.get("next_follow_up"),r.get("status")))) for r in due)
        return {"answer":"\n".join(lines),"workspace":"sdc","read_only":True,"matches":[],
                "navigation":[{"label":"Sales & Inquiry Report","target":"sdc_sales_report"}]}
    lines=[f"{len(orders)} open production order{'s' if len(orders)!=1 else ''}"]
    for r in sorted(orders,key=lambda r:str(r.get("order_date") or r.get("date") or r.get("created_at") or "9999"))[:3]:
        lines.append(" · ".join(str(s) for s in (r.get("customer"),r.get("item"),r.get("status") or "Status unrecorded") if s))
    if focus == "orders":
        return {"answer":"\n".join(lines),"workspace":"sdc","read_only":True,"matches":[],
                "navigation":[{"label":"Orders & Production","target":"sdc_orders"}]}
    lines+=["",f"{len(leads)} active Atlas {'inquiry' if len(leads)==1 else 'inquiries'}"]
    for r in sorted(leads,key=lambda r:str(r.get("next_follow_up") or r.get("created_at") or "9999"))[:3]:
        lines.append(" · ".join(str(s) for s in (r.get("company"),r.get("status") or "New") if s))
    return {"answer":"\n".join(lines),"workspace":"sdc","read_only":True,"internal_lookup":True,"matches":[],
            "navigation":[{"label":"Orders & Production","target":"sdc_orders"},{"label":"Sales & Inquiry Report","target":"sdc_sales_report"}]}
