"""RFQ draft, recipient choice and approval with isolated mail transport."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from uuid import uuid4

from fastapi import HTTPException, UploadFile
import pytest

from app.routers import pds_supplier_quotes as mail
from app.services import moses_email_transport as transport, pds_business_mail as business
from test_moses_555_supplier_pricing_flow import req


@pytest.fixture
def office(tmp_path,monkeypatch):
    request=req(tmp_path)
    request.state.auth_user["email"]="desk@company.test"
    root=tmp_path/"pds_suppliers"
    root.mkdir()
    vendor=dict(id="door",name="Example Vendor",email="primary@vendor.test",
                contact_emails="east@vendor.test; west@vendor.test")
    file=root/"records.json"
    file.write_text(json.dumps([vendor]))
    outgoing=[]
    monkeypatch.setenv("MOSES_EMAIL_PROVIDER","resend")
    monkeypatch.setattr(transport,'ready',lambda sender:None)
    monkeypatch.setattr(transport,'send_resend',lambda message,**kw:outgoing.append(message) or "mock-accepted")
    return request,file,outgoing


def values(address,**fields):
    return mail.QuoteDraft(supplier_id="door",recipient_email=address,description="Please quote one frame.",**fields)


def approve(req,preview):
    return mail.send_supplier_request(preview["quote_id"],mail.SendDecision(approve=True,preview_key=preview["preview_key"]),req)


@pytest.mark.parametrize("recipient",["east@vendor.test","west@vendor.test","other+project@vendor.test","primary@vendor.test","desk@company.test"])
def test_recipient_specific_send_with_preview(office,recipient):
    request,file,out=office
    original=file.read_bytes()
    row=mail.create_quote(values(recipient,job_number="internal"),request)["item"]
    ident=row["id"]
    assert not out and row["supplier_email"]=="primary@vendor.test"
    assert row["recipient_email"]==recipient
    preview=mail.preview_supplier_email(ident,request)
    assert preview["to"]==recipient and "internal" not in preview["text"]
    assert preview["cc"]==([] if recipient=="desk@company.test" else ["desk@company.test"])
    with pytest.raises(HTTPException):
        mail.send_supplier_request(ident,mail.SendDecision(approve=True),request)
    assert not out
    def send(n):
        try:
            return approve(request,preview)["item"]["status"]
        except HTTPException as e:
            return e.status_code
    with ThreadPoolExecutor(4) as pool:
        results=list(pool.map(send,range(4)))
    assert results.count("awaiting_supplier")==1 and results.count(409)==3
    assert len(out)==1 and out[0]["to"]==recipient and out[0]["cc"]==preview["cc"]
    assert "attachments" not in out[0]
    assert file.read_bytes()==original
    sent=mail.list_quotes(request)["items"][0]
    assert sent["sent_to"]==recipient and sent["sent_cc"]==preview["cc"] and sent["sent_body"]==preview["text"]


@pytest.mark.parametrize("change",["subject","attachment","vendor","staff","identity","recipient"])
def test_change_after_preview_requires_fresh_review(office,change):
    request,file,out=office
    row=mail.create_quote(values("east@vendor.test"),request)["item"]
    ident=row["id"]
    preview=mail.preview_supplier_email(ident,request)
    if change=="attachment":
        attachment=UploadFile(filename="frame.pdf",file=BytesIO(b"%PDF-1.4 example"))
        asyncio.run(mail.upload_quote_attachment(ident,request,attachment,purpose="request"))
    elif change=="vendor":
        file.write_text(file.read_text().replace("primary","changed"))
    elif change=="staff":
        request.state.auth_user["email"]="alternate@company.test"
    elif change=="identity":
        request.state.auth_user["id"]="staff-2"
    else:
        update=values("other@vendor.test" if change=="recipient" else "east@vendor.test",email_subject="Updated")
        mail.edit_quote_draft(ident,update,request)
    with pytest.raises(HTTPException) as exc:
        approve(request,preview)
    assert exc.value.status_code==409 and not out
    assert approve(request,mail.preview_supplier_email(ident,request))["sent"]
    assert len(out)==1


def test_blank_to_may_save_but_never_falls_back_to_supplier(office):
    request,_,out=office
    draft=mail.create_quote(values(""),request)["item"]
    preview=mail.preview_supplier_email(draft["id"],request)
    assert not preview["to"] and not preview["send_ready"]
    with pytest.raises(HTTPException):
        approve(request,preview)
    change=values("changed@vendor.test",expected_update=draft["updated_at"])
    mail.edit_quote_draft(draft["id"],change,request)
    with pytest.raises(HTTPException):
        mail.edit_quote_draft(draft["id"],change,request)
    assert not out
    ready=mail.preview_supplier_email(draft["id"],request)
    assert approve(request,ready)["sent"] and out[0]["to"]=="changed@vendor.test"


@pytest.mark.parametrize("addr",["x","missing@","a@@a.test","one@v.test,two@v.test","one@a.test;two@b.test","hi <other@vendor.test>","one@v.test\r\nCc: two@v.test"])
def test_exactly_one_mailbox(office,addr):
    request,_,out=office
    with pytest.raises(HTTPException):mail.create_quote(values(addr),request)
    assert not out and not mail.list_quotes(request)["items"]


def test_template_only_adds_staff_and_non_supplier_policy_intact(office):
    request,_,out=office
    ident=uuid4().hex
    row=business.save(request,ident,business.Draft(to="one@v.test",subject="Request",body="Send pricing",supplier_request=True))
    assert row["cc"]==["desk@company.test"]
    row=business.save(request,ident,business.Draft(version=row["version"],to="one@v.test",subject="Revised",body="Send pricing"))
    assert row["cc"]==["desk@company.test"]
    assert not out
    business.submit(request,ident,row["version"])
    assert out[0]["cc"]==["desk@company.test"]
