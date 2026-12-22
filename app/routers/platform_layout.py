"""Versioned hub card layout preferences, scoped to the signed-in business."""
from typing import Literal
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field, ConfigDict
from app.services import workspace_revisions as revisions, workspace_tabs as tabs
from app.services.pds_roles import ACCOUNT_ROLES

router=APIRouter(prefix="/platform-layout",tags=["Platform Editor"])
PAGES={
 "pds":{"Communications":["Email workspace","Customer Portal","Moses Center"],
        "Estimates, invoices & orders":["Estimates","Invoices","Purchase Orders","Draft Board"],
        "Directories & settings":["Billing settings","Moses knowledge","Job Log","Customers & Contacts","Suppliers","Parts List","Business Settings","Document Library & AI Upload"],
        "Reports & payments":["Overview & Tax Report","Accounts Receivable","Accounts Payable","Supplier Bills & Payments"],
        "Documents & inventory":["Receipts & Statements","Paid QuickBooks Invoices","Document Library","Inventory & Receiving"],
        "People & settings":["Employees","Accounting Settings"]},
 "sdc":{"Business Hub":["Atlas Center","Generator","Document Library","Estimates","Invoices","Purchase Orders","Suppliers","Customers","Settings"],
        "Accounting Hub":["Overview","Sales & orders","Income & payments","Expenses","Receipts & statements","Reports & exports"]}}


PAGES["pds"].update({
    "Moses Center tools":["Refresh inbox","Enter email manually","Log phone call"],
    "Workspace navigation":["Job Flow","Office Flow","Field Flow"],
    "Job Flow":["Job Flow","To-Do List","All Jobs","Technical Library","Door Records"],
    "Office Flow":["Data Center","Business Hub","Accounting Hub","QuickBooks Hub","Moses Center","Data Import"],
    "Field Flow":["Time Card","Receipt Upload","Time Off","Sign Off","Takeoffs"]})
PAGES["sdc"].update({
    "Atlas Center tools":["Email campaigns","Accounting Hub","Knowledge bins"],
    "Workspace navigation":["Job Flow","Office Flow","Business Development"],
    "Spending & receipts":["Spending & Receipts","Spending breakdown","Expenses","Receipts & statements","Historical records"],
    "Job Flow":["Dashboard","Orders & Production","Products"],
    "Office Flow":["Atlas Center","Business Hub","Accounting Hub","Data Import"],
    "Business Development":["Sales & Inquiry Report","Atlas Storefront","SDC Storefront","PDS Parts Storefront"]})


for platform, tools in tabs.MODULES.items():
    PAGES[platform][tabs.GROUP] = tools


class Card(BaseModel):
    model_config=ConfigDict(extra="forbid")
    key:str=Field(min_length=1,max_length=80)
    label:str=Field(default="",max_length=60)
    hidden:bool=False


class Board(BaseModel):
    model_config=ConfigDict(extra="forbid")
    name:str=Field(min_length=1,max_length=60,pattern=r".*\S.*")
    cards:list[Card]=Field(min_length=1,max_length=30)


class Page(BaseModel):
    model_config=ConfigDict(extra="forbid")
    boards:list[Board]=Field(default_factory=list,max_length=12)
    density:Literal["standard","compact"]="standard"
    cards:list[Card]=Field(max_length=30)


class Edit(BaseModel):
    revision:int=Field(ge=0)
    page:str=Field(max_length=80)
    layout:Page


class Restore(BaseModel):
    revision:int=Field(ge=0)
    restore:int=Field(ge=0)


def guard(req,platform,write=False):
    role=getattr(req.state,"auth_role",None)
    if (platform not in PAGES or req.session.get("active_platform")!=platform or not getattr(req.state,"auth_user",None)
            or role not in ACCOUNT_ROLES or ((write or platform=="sdc") and role!="office_admin")):
        raise HTTPException(403,"Switch to the appropriate workspace with an authorized account.")


@router.get('/{platform}')
def get_layout(platform:str,request:Request,response:Response):
    guard(request,platform)
    response.headers['Cache-Control']='private, no-store'
    version,layout=revisions.current(request,"hub-layout",{})
    admin=request.state.auth_role=='office_admin'
    if not admin:
        layout={k:v for k,v in layout.items() if k!=tabs.GROUP}
    return dict(revision=version,layout=layout,pages=PAGES[platform] if admin else {},
                tab_templates=tabs.PRESETS[platform] if admin else {})


@router.put('/{platform}')
def publish(platform:str,request:Request,payload:Edit):
    guard(request,platform,True)
    keys=[c.key for c in payload.layout.cards]
    if payload.page not in PAGES[platform] or len(set(keys))!=len(keys) or set(keys)-set(PAGES[platform][payload.page]):
        raise HTTPException(422,"Choose cards from this section.")
    names=[b.name.strip().casefold() for b in payload.layout.boards]
    if len(names)!=len(set(names)):
        raise HTTPException(422,"Choose a distinct name for each page.")
    for board in payload.layout.boards:
        modules=[c.key for c in board.cards]
        if len(modules)!=len(set(modules)) or set(modules)-set(PAGES[platform][payload.page]) or not any(not c.hidden for c in board.cards):
            raise HTTPException(422,"Include at least one visible module from this hub section.")
    _,layout=revisions.current(request,"hub-layout",{})
    layout[payload.page]=payload.layout.model_dump()
    version,data=revisions.store(request,"hub-layout",payload.revision,layout,{})
    return dict(revision=version,layout=data)


@router.get('/{platform}/history')
def history(platform:str,request:Request):
    guard(request,platform,True)
    return {"items":revisions.history(request,"hub-layout")}


@router.post('/{platform}/revert')
def revert(platform:str,request:Request,payload:Restore):
    guard(request,platform,True)
    version,layout=revisions.store(request,"hub-layout",payload.revision,None,{},payload.restore)
    return dict(revision=version,layout=layout)


@router.get('/{platform}/history/{number}')
def preview_revision(platform:str,request:Request,number:int):
    guard(request,platform,True)
    return {"data":revisions.at(request,"hub-layout",number,{})}


from app.services import office_preferences as preferences


class PreferenceEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=0)
    values: preferences.Preferences


@router.get("/{platform}/preferences")
def preference_read(platform: str, request: Request, response: Response):
    guard(request, platform, True)
    response.headers["Cache-Control"] = "private, no-store"
    return preferences.read(request)


@router.put("/{platform}/preferences")
def preference_edit(platform: str, request: Request, payload: PreferenceEdit):
    guard(request, platform, True)
    # A previous editor may send only the settings it understands. Preserve
    # every omitted value, with the usual revision check inside the writer.
    updated = preferences.read(request)["values"]
    updated.update(payload.values.model_dump(exclude_unset=True))
    number, data = revisions.store(request, preferences.SECTION, payload.revision,
                                   updated, preferences.DEFAULTS)
    return dict(revision=number, values=data)


@router.get("/{platform}/preferences/history")
def preference_versions(platform: str, request: Request):
    guard(request, platform, True)
    return dict(items=revisions.history(request, preferences.SECTION))


@router.get("/{platform}/preferences/history/{number}")
def preference_version(platform: str, request: Request, number: int):
    guard(request, platform, True)
    data = revisions.at(request, preferences.SECTION, number, preferences.DEFAULTS)
    return dict(data=preferences.Preferences(**data).model_dump())


@router.post("/{platform}/preferences/revert")
def preference_restore(platform: str, request: Request, payload: Restore):
    guard(request, platform, True)
    number, data = revisions.store(request, preferences.SECTION, payload.revision,
                                   {}, preferences.DEFAULTS, restore=payload.restore)
    return dict(revision=number, values=preferences.Preferences(**data).model_dump())


class CustomerApproval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(pattern=r"^[0-9a-f]{64}$")


@router.get("/{platform}/customer-request/{ident}")
def customer_review(platform: str, ident: str, request: Request, response: Response):
    from app.services import customer_updates
    response.headers["Cache-Control"] = "private, no-store"
    account=customer_updates.preview(request,platform,ident)
    if account:
        return account
    from app.services import document_requests
    offer=document_requests.from_case(request,platform,ident)
    return dict(document=offer) if offer else {}


@router.post("/{platform}/customer-request/{ident}")
def customer_approve(platform: str, ident: str, payload: CustomerApproval, request: Request, response: Response):
    from app.services import customer_updates
    response.headers["Cache-Control"] = "private, no-store"
    return customer_updates.approve(request, platform, ident, payload.token)


class DocumentReview(BaseModel):
    model_config=ConfigDict(extra="forbid")
    ident: str = Field(default="",max_length=120)
    command: str = Field(default="",max_length=1400)
    stamp: str = Field(pattern=r"^[0-9a-f]{64}$")


@router.post("/{platform}/document-review")
def review_document_change(platform: str, payload: DocumentReview, request: Request, response: Response):
    from app.services import document_requests
    guard(request,platform,True)
    if platform=="pds":
        from app.services.pds_center_access import require
        require(request)
    else:
        from app.routers import workspaces
        workspaces.guard(request,platform,"estimates_invoices")
    response.headers["Cache-Control"]="private, no-store"
    return document_requests.open_review(request,platform,payload)


from app.services import directory_chat
router.include_router(directory_chat.router)


from app.services import sdc_product_chat
router.include_router(sdc_product_chat.router)
