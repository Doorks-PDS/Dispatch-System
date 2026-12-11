import secrets
from io import BytesIO

import pytest
from fastapi import HTTPException
from reportlab.pdfgen.canvas import Canvas

from app.routers import documents, pds_moses_center as center
from app.services import pds_center_access as access
from test_pds_conversation_615 import ctx


@pytest.mark.parametrize("role", ["office", "office_admin"])
def test_center_uses_separate_masked_office_grant(ctx, monkeypatch, role):
    req, _ = ctx
    req.state.auth_role=role
    req.session.pop(access.SESSION_KEY,None)
    req.session["pds_office_report_user"]=req.state.auth_user["id"]
    req.session["accounting_pin_user"]=req.state.auth_user["id"]
    pin=str(1000+secrets.randbelow(9000))
    monkeypatch.setenv("PDS_MOSES_CENTER_PIN",pin)
    with pytest.raises(HTTPException):
        center.index(req)
    with pytest.raises(HTTPException):
        access.unlock(req,"incorrect")
    access.unlock(req,pin)
    assert center.index(req)["items"] == []
    req.state.auth_role="tech"
    with pytest.raises(HTTPException):
        access.unlock(req,pin)
    req.state.auth_role=role
    center.lock_center(req)
    assert not access.unlocked(req)


def test_work_order_layout_and_review(ctx):
    req,_=ctx
    raw=BytesIO()
    pdf=Canvas(raw)
    for y,label,value in [(745,"Job Site","28 Alder Way"),(690,"Description",""),(667,"","Front gate not locking when closing"),
                          (642,"Issue Details",""),(621,"Issue","Gate"),(602,"Property Notes","Internal access instructions")]:
        pdf.drawString(25,y,label)
        pdf.drawString(160 if label else 25,y,value)
    pdf.save()
    data=center.Input(subject="Work Order #871-2 for 28 Alder Way from Example Management",
                      body="Let me know when you can take a look.",sender="Office <office@example.test>")
    key=center.store(req,data,"fixture-wo",files=[("work-order.pdf",raw.getvalue())])
    item=center.index(req)["items"][0]
    assert item["scope"]=="Front gate not locking when closing"
    assert item["address"]=="28 Alder Way"
    assert item["work_order_reference"]=="871-2"
    assert center.work_order_fields(data.subject,"")["address"]=="28 Alder Way"
    assert center.attachment(req,item["files"][0]["id"],True).media_type=="application/pdf"
    source=center.document_source(req,case_id=key)
    assert source["items"][0]["files"][0]["name"]=="work-order.pdf"
    assert center.document_source(req,job_id="unrelated")["items"]==[]


def test_proposal_uses_requested_work_and_retains_conditions():
    scope="Hi team, could you please provide a quote to replace the closer only if adjustment fails?\nPlease call me today.\nThanks\nOffice Name"
    assert documents.proposal_from_intake(scope)=="Replace the closer only if adjustment fails."
    assert documents.proposal_from_intake("Front gate not locking when closing")=="Inspect the front gate to determine why it is not locking when closing."
