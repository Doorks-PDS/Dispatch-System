from datetime import date, datetime

import pytest
from fastapi import HTTPException

from app.routers import doorks_assistant as chat, pds_moses_center as center
from app.services import moses_schedule_lookup as schedule, pds_moses_batch as board, pds_mail_signature as signature, sdc_operations
from test_pds_conversation_615 import Conversation, ctx
from test_pds_billing_board_725 import invoice


def say(conversation, message):
    result = chat._reviewed_chat(conversation.payload(message), conversation.r)
    conversation.version = result.get("task_version",conversation.version)
    return result


def test_field_schedule_paperwork_and_next_stop(ctx, monkeypatch):
    req,job = ctx
    req.state.auth_user = {"id":"u-d","name":"Drew Hill"}
    req.state.auth_role = "tech"
    monkeypatch.setattr(schedule,"office_today",lambda:date(2026,11,30))
    store = req.app.state.calendar_store
    store.update_job(job["id"], {"stop_order":"1"})
    second = store.create_job({"customer":"Later stop","kind":"dispatch","date":"2026-11-30"})
    store.update_job(second["id"],{"assigned_employee_ids":["d"],"status":"Scheduled"})
    store.create_job({"customer":"Another crew","kind":"dispatch","date":"2026-11-30"})
    c=Conversation(req)
    today=say(c,"What's my schedule look like today?")
    assert [r["customer"] for r in today["schedule_card"]["visits"]] == ["Example Co","Later stop"]
    form=say(c,"I just completed my first job. I need to do my completion paperwork. I arrived at 8 AM and checked out at 9 AM. I adjusted the storefront door closer. What's my next job?")
    assert form.get("paperwork_with_schedule"),form
    assert "parts" in form["answer"].lower() and not store.get_job(job["id"]).get("completion_forms")
    review=say(c,"No parts used.")
    assert job["job_number"] in review["answer"] and "08:00" in review["answer"] and "09:00" in review["answer"] and "adjusted" in review["answer"].lower(),review
    receipt=say(c,"yes")
    saved=store.get_job(job["id"])
    assert len(saved["completion_forms"])==1 and saved["status"]=="Complete",receipt
    assert not store.get_job(second["id"]).get("completion_forms")
    result=say(c,"What's my next job?")
    assert "Later stop" in str(result["schedule_card"]) and "Another crew" not in str(result)


def test_four_personal_estimates_and_supplier_hold(invoice):
    req,existing=invoice
    store=req.app.state.calendar_store
    jobs=[]
    for i in range(5):
        job=store.create_job({"customer":f"Account {i}","kind":"dispatch","date":"2026-12-07"})
        store.update_job(job["id"],{"status":"Quote","quote_assigned_to":"Jason Office" if i<4 else "Drew Hill"})
        store.add_completion_form(job["id"],{"form_kind":"completion","technician_name":"Field A","date":"2026-12-07","door_type":"Other","time_in":"08:00","time_out":"09:00",
            "recommendations":"Replace the hollow metal door and frame." if i==3 else "Adjust the door closer.","parts_required":"None"})
        jobs.append(job)
    c=Conversation(req)
    today=say(c,"What's my to-do list today?")
    assert "4 estimates" in today["answer"] and "Account 4" not in today["answer"],today
    assert "contains 4" in say(c,"Draft those three estimates")["answer"]
    response=say(c,"Go ahead and put those four estimates into a draft.")
    assert response["answer"].count("Draft prepared")==4 and "Account 4" not in response["answer"],response
    assert "Supplier pricing" in response["answer"] and "hollow metal" in response["answer"].lower()
    assert response["navigation"][0]["target"]=="personal_draft_board"
    assert not req.app.state.documents_store.list_indexed_documents()
    assert all(board.packet_path(req,j["id"],"estimate").exists() for j in jobs[:4])
    assert not board.packet_path(req,jobs[4]["id"],"estimate").exists()
    assert say(c,"Draft those four estimates")["answer"].count("Existing draft")==4


def test_center_thread_search_update_route_replay_and_roles(ctx,monkeypatch):
    req,_=ctx
    ident=center.store(req,center.Input(sender="office@example.test",subject="FW: East gate service",body="Please fix the closer."),"forward1",auto_route=True)
    c=Conversation(req)
    brief=say(c,"Search Moses Center for East gate")
    assert brief["navigation"][0]["case_id"]==ident
    case=say(c,"Open the first inquiry")
    assert "jobsite address" in case["answer"]
    assert "18 Test Way" in say(c,"Set the jobsite address to 18 Test Way")["answer"]
    assert "Robin" in say(c,"Set the site contact to Robin")["answer"]
    payload=c.payload("Approve the suggested routing")
    routed=chat._reviewed_chat(payload,req)
    assert routed==chat._reviewed_chat(payload,req) and "Routing approved" in routed["answer"]
    assert "draft ready" in say(c,"Draft a reply for this inquiry")["answer"]
    assert center.index(req)["items"][0]["my_reply"]["status"]=="draft"
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):return datetime(2026,12,11,8,0,tzinfo=tz)
    monkeypatch.setattr(center,"datetime",Clock)
    review=center.morning_review(req)
    assert review["tickets"][0]=={"id":ident,"lane":"Reception","subject":"FW: East gate service"}
    assert review["replies"]==1 and center.morning_review(req)=={"show":False}
    for role in ("office","lead","hybrid","tech"):
        req.state.auth_role=role
        with pytest.raises(HTTPException) as ex:say(c,"Show my Moses inbox")
        assert ex.value.status_code==403
        if role=='office':
            assert center.morning_review(req)=={'show':False}
        else:
            with pytest.raises(HTTPException):center.morning_review(req)


def test_legacy_disclosure_is_replaced_in_both_formats():
    old="(Reply here to Moses, the AI assistant Jason Brewster built and our office monitors, or email invoice@prioritydoors.com to reach our team directly.)"
    msg={"from":"moses@prioritydoors.com","text":"Thank you,\nPriority Door Systems\n\n"+old,
         "html":'<p>Thank you</p><p data-pds-moses-disclosure="1">'+old+'</p>'}
    signature.apply(msg)
    for key in ("text","html"):
        assert "Jason Brewster" not in msg[key] and msg[key].count("our owner Jason")==1 and "invoice@prioritydoors.com" in msg[key]


def test_atlas_followup_focus(ctx,monkeypatch):
    req,_=ctx
    req.session["active_platform"]="sdc"
    monkeypatch.setattr(sdc_operations.ws,"listing",lambda p,k,r:{"items":[] if k=="orders" else [
        {"company":"Due company","status":"New","next_follow_up":"2020-01-01"},
        {"company":"Later company","status":"New","next_follow_up":"2099-01-01"},
        {"company":"Closed company","status":"Won","next_follow_up":"2020-01-01"}]})
    result=chat._reviewed_chat(chat.Message(message="Who should I follow up with today?"),req)
    assert "Due company" in result["answer"] and "Later company" not in result["answer"] and "Closed company" not in result["answer"]
    assert result["navigation"][0]["target"]=="sdc_sales_report"


def test_chat_intake_requires_source_fields_and_explicit_job_approval(ctx):
    req,_=ctx
    ident=center.store(req,center.Input(sender="Office <office@example.test>",subject="FW: Work order",body="Please repair the door closer."),"forward2",auto_route=True)
    c=Conversation(req)
    say(c,"Search Moses Center for work order")
    say(c,"Approve the suggested routing")
    missing=say(c,"Create a job from this inquiry")
    assert "jobsite address" in missing["answer"] and "on-site contact" in missing["answer"]
    say(c,"Set the customer name to East Property")
    say(c,"Set the jobsite address to 12 Example Avenue")
    say(c,"No on-site contact")
    review=say(c,"Prepare a dispatch from this inquiry")
    assert "12 Example Avenue" in review["answer"] and review["read_only"] and "None provided" in review["answer"]
    assert not center.index(req)["items"][0]["job_id"]
    receipt=say(c,"Confirm create dispatch")
    created=center.index(req)["items"][0]
    assert created["id"]==ident and created["job_id"] and not receipt["read_only"]
    assert any(n.get("job_id")==created["job_id"] for n in receipt["navigation"])
    assert len([j for j in req.app.state.calendar_store.list_jobs() if j.get("reception_intake_id")=="center-"+ident])==1


@pytest.mark.parametrize("suffix",["csv","tsv","xlsx","docx","eml","html","md","txt","pdf"])
def test_forwarded_documents_keep_original_and_extract_intake(ctx,suffix):
    from io import BytesIO
    from zipfile import ZipFile
    from email.message import EmailMessage
    from openpyxl import Workbook
    from test_dispatch_files_708 import pdf
    req,_=ctx
    values=[("Customer","Plaza"),("Jobsite address","18 Example Way"),("Site contact","Lee"),("Requested work","Repair closer")]
    lines=[k+": "+v for k,v in values]
    if suffix in ("csv","tsv"):
        separator="," if suffix=="csv" else "\t"
        raw="\n".join(separator.join(row) for row in values).encode()
    elif suffix=="xlsx":
        stream=BytesIO();book=Workbook()
        book.active.append([k for k,_ in values]);book.active.append([v for _,v in values]);book.save(stream)
        raw=stream.getvalue()
    elif suffix=="docx":
        stream=BytesIO()
        with ZipFile(stream,"w") as doc:
            doc.writestr("word/document.xml","<document>"+"".join("<p><t>"+line+"</t></p>" for line in lines)+"</document>")
        raw=stream.getvalue()
    elif suffix=="eml":
        msg=EmailMessage();msg["From"]="manager@example.test";msg["Subject"]="Work order";msg.set_content("\n".join(lines));raw=msg.as_bytes()
    elif suffix=="html":
        raw="".join("<p>"+line+"</p>" for line in lines).encode()
    elif suffix=="pdf":
        raw=pdf(lines)
    else:
        raw="\n".join(lines).encode()
    ident=center.store(req,center.Input(sender="office@example.test",subject="FW: Work order",body="Please see attachment."),
        "forward-doc",[("request."+suffix,raw)],auto_route=True)
    item,=center.index(req)["items"]
    assert (item["id"],item["customer"],item["address"],item["site_contact"],item["scope"])==(ident,"Plaza","18 Example Way","Lee","Repair closer")
    with center.database(req) as db:
        assert db.execute("SELECT content FROM files WHERE case_id=?",(ident,)).fetchone()[0]==raw


def test_unreadable_original_requests_missing_details(ctx):
    req,_=ctx
    center.store(req,center.Input(sender="office@example.test",subject="FW: Work order",body="Please see attachment."),
                 "unreadable",[("unreadable.pdf",b"%PDF-broken"),("other.bin",b"unrecognized")],auto_route=True)
    item,=center.index(req)["items"]
    assert len(item["files"])==2 and item["warnings"] and not item["job_id"]
    assert {"requested work","jobsite address","on-site contact name"} <= set(center.missing_details(item))
