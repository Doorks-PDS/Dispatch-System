from decimal import Decimal
from types import SimpleNamespace as NS
import sqlite3

import pytest
from fastapi import HTTPException
from app.routers import doorks_assistant as chat, pricing
from app.services import pds_desktop_posting as posting, pds_tax_report as tax
from app.services.pricing_store import PricingStore
from app.services.pds_tax_cities import city_for, REVIEW
from test_pds_document_activity_609 import ctx
from test_pds_data_center_631 import source
from test_assistant_field_705 import req


def test_review_and_register_city_preserves_issued_totals(ctx,monkeypatch):
    monkeypatch.setenv("DOORKS_DATA_DIR",str(ctx.directory))
    req=ctx.request
    req.app.state.pricing_store=PricingStore(ctx.directory)
    for i,site in enumerate(("100 Sample Rd, SAN DIEGO", "200 Example Rd, Sample Heights, CA", "")):
        doc,_=source(ctx,"invoice","JS00"+str(i),True)
        doc.update(service_address=site,address="",job_id="",job_number="",tax_rate=7.75+i)
    ctx.save()
    before=tax.report(req,period="all")
    unresolved=[r for r in before["rows"] if r["city"]==REVIEW]
    assert len(unresolved)==2
    assert len([c for c in before["cities"] if c["city"]==REVIEW])==1
    assert any(r["city"]=="San Diego" for r in before["rows"])
    row=next(r for r in unresolved if r["city_hint"])
    edit=pricing.JobsiteTaxReview(record=row["city_review_id"],city="Sample Heights",rate=8.125)
    pricing.resolve_jobsite_tax(edit,req)
    assert pricing.resolve_jobsite_tax(edit,req)["ok"]
    after=tax.report(req,period="all")
    assert after["totals"]==before["totals"]
    assert any(r["city"]=="Sample Heights" and Decimal(r["rate"])==Decimal("8.75") for r in after["rows"])
    assert sum(c["city"]=="Sample Heights" for c in pricing.get_pricing(req)["tax_cities"])==1
    assert "reviewed_jobsite_cities" not in pricing.get_pricing(req)
    missing=next(r for r in after["rows"] if r["city"]==REVIEW)
    fix=pricing.JobsiteTaxReview(record=missing["city_review_id"],city="San Diego")
    req.session.pop("pds_office_report_user")
    with pytest.raises(HTTPException) as e: pricing.resolve_jobsite_tax(fix,req)
    assert e.value.status_code==403


@pytest.mark.parametrize("addr,expected",[
    ("100 Main Street San Diego CA","San Diego"),("100 Main St, Encinitas","Encinitas"),
    ("Pala, CA","Pala"),("100 Main St, Suite 1, Rancho Cucamonga, CA","Rancho Cucamonga"),
    ("100 San Diego Ave",REVIEW),("",REVIEW)])
def test_city_evidence(addr,expected):
    assert city_for(addr,{"san diego":"San Diego","encinitas":"Encinitas"})==expected


def test_named_tax_item_requires_verified_company_run_name_and_rate(monkeypatch):
    db=sqlite3.connect(":memory:")
    db.row_factory=sqlite3.Row
    db.execute("create table desktop_items(run,id,name,category,tax_rate)")
    db.executemany("insert into desktop_items values (?,?,?,?,?)",[
        ("r","other","Other district","tax","7.75"),("r","usual","Sales Tax","tax","7.750"),
        ("old","wrong","Sales Tax","tax","7.75")])
    monkeypatch.setattr(posting.items,"status",lambda _:{"run":"r"})
    def candidate(rate):
        return posting.preferred_sales_tax(db,{},"invoice",dict(lines=[dict(taxable=True)],tax_rate=rate))
    assert candidate("7.75")["id"]=="usual"
    assert candidate("8.25") is None
    db.execute("update desktop_items set tax_rate='8.25' where id='usual'")
    assert candidate("7.75") is None
    db.close()


@pytest.mark.parametrize("workspace,role",[("pds","tech"),("pds","lead"),("sdc","office_admin")])
def test_manual_conversation(tmp_path,workspace,role):
    r=req(tmp_path,workspace,role)
    def ask(text,history=None):
        return chat._reviewed_chat(chat.Message(message=text,history=history or []),r)["answer"]
    first="Help me relearn this Stanley MC-521"
    clarification=ask(first)
    assert "generation" in clarification
    answer=ask("PRO, on a slider",[dict(role="user",content=first),dict(role="assistant",content=clarification)])
    assert "Restart FIS" in answer and "#page=5" in answer
    assert "#page=13" in ask("Initial setup on an original Stanley MC521 swing door")
    closer="The overhead concealed closer slams at the latch"
    follow=ask(closer)
    assert "stamped" in follow
    assert "valve B" in ask("RTS 88",[dict(role="user",content=closer),dict(role="assistant",content=follow)])
    assert "suffix" in ask("Which replacement motor fits an MC521?")


def test_field_followup_keeps_generation_and_door_motion(tmp_path):
    r=req(tmp_path)
    history=[]
    for message in ("Help me FIS this Stanley MC521","PRO","sliding"):
        answer=chat._reviewed_chat(chat.Message(message=message,history=history),r)["answer"]
        history.extend([{"role":"user","content":message},{"role":"assistant","content":answer}])
    assert "#page=5" in answer


def test_business_settings_keep_fractional_rate():
    from pathlib import Path
    from app.services.workspace_asset import workspace_script
    bundle=workspace_script(Path(__file__).resolve().parents[1]/"static/app.js").decode()
    assert 'SALES_TAX_OPTIONS.map(x => `${x.city} | ${String(Number(x.rate || 0))}`)' in bundle
