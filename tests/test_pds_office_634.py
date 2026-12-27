import csv
import io
from pathlib import Path

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from pypdf import PdfReader
from app.routers import accounting_ledger as ledger, receipts, doorks_assistant as chat, pds_van_stock as vans
from app.routers.documents import DocCreate
from app.services import moses_chat_files as files, pds_tax_report as tax
from test_moses_dispatch_time_632 import office
from test_moses_schedule_lookup_620 import dispatch
from test_pds_document_activity_609 import ctx as report_ctx
from test_pds_conversation_615 import ctx, Conversation


def message(c,text,file=""):
    payload=c.payload(text)
    payload.task_context.attachment_id=file
    result=chat.chat(payload,c.r)
    c.version=result["task_version"]
    return result,payload


@pytest.mark.parametrize("first", [True,False])
def test_pair_both_orders(office,first):
    req,job,other=office
    c=Conversation(req,other["id"])
    edit="update the job description for the Irvine Company job tomorrow to Repair the track and adjust the closer"
    photo="upload an image"
    reply,_=message(c," and ".join([photo,edit] if first else [edit,photo]))
    assert reply["upload_prompt"] and reply["task_decision"] and job["job_number"] in reply["answer"],reply
    uploaded=files.save(req,c.thread,"site.pdf",b"%PDF-1.4\n%%EOF")
    reply,_=message(c,"Attach this file",uploaded["id"])
    assert reply["task_decision"] and not req.app.state.calendar_store.get_job(job["id"]).get("attachments")
    reply,_=message(c,"yes")
    assert "Attach site.pdf" in reply["answer"] and reply["updated_dispatch"]["id"]==job["id"],reply
    reply,payload=message(c,"yes")
    assert "Both tasks are complete" in reply["answer"]
    assert chat.chat(payload,req)==reply
    fresh=req.app.state.calendar_store.get_job(job["id"])
    assert len(fresh["attachments"])==1 and "adjust the closer" in (fresh.get("description") or fresh["job_notes"])
    assert not req.app.state.calendar_store.get_job(other["id"]).get("attachments")


def test_pair_deferred_file_cancel(office):
    req,job,_=office
    c=Conversation(req,job["id"])
    msg="Attach a photo to this job and change this job description to Verify the pivot"
    reply,_=message(c,msg)
    assert reply.get("task_decision"),reply
    reply,_=message(c,"yes")
    assert reply["upload_prompt"] and "Updated" in reply["answer"]
    assert "Canceled" in c.send("cancel")
    assert not req.app.state.calendar_store.get_job(job["id"]).get("attachments")


def test_bill_protected_replay_and_export(office):
    req,_,_=office
    c=Conversation(req)
    assert "PIN" in c.send("Upload a supplier bill")
    req.session["accounting_pin_user"]=req.state.auth_user["id"]
    initial,_=message(c,"Upload a supplier bill from SecLock, bill #SL-77, total $210.50, date 2026-12-01")
    assert initial["upload_prompt"],initial
    blob=b"%PDF-1.4\n%%EOF"
    meta=files.save(req,c.thread,"bill.pdf",blob)
    review,_=message(c,"Attach this file",meta["id"])
    assert "$210.50" in review["answer"] and not ledger.load(ledger.path(req,"pds","bills"))
    saved,payload=message(c,"yes")
    assert "Balance recorded as open" in saved["answer"],saved
    assert chat.chat(payload,req)==saved
    row,=ledger.load(ledger.path(req,"pds","bills"))
    assert Path(ledger.bill_original(row["id"],req).path).read_bytes()==blob
    assert not ledger.load(ledger.path(req,"pds","payments"))
    export,_=message(c,"Export supplier bills for December 2026 as CSV")
    assert export["csv_download"].startswith("/accounting-ledger/pds/bills/export.csv?")
    exported=list(csv.DictReader(io.StringIO(ledger.bills_csv(req,month="2026-12").body.decode())))
    assert [(r["supplier"],r["amount"]) for r in exported]==[("SecLock","210.50")]
    req.session.pop("accounting_pin_user")
    for fn in (lambda:ledger.bill_original(row["id"],req),lambda:ledger.bills_csv(req)):
        with pytest.raises(HTTPException) as error:fn()
        assert error.value.status_code==403


def test_receipt_scope_fail_closed(office):
    req,_,_=office
    for role,workspace,uid,pin,allowed in [
        ("", "pds","u","u",False),("office","pds","u","x",False),("office","sdc","u","u",False),
        ("office","pds","u","u",True),("lead","pds","u","",True),("tech","pds","","",False)]:
        req.state.auth_role=role;req.state.auth_user={"id":uid}
        req.session.update(active_platform=workspace,accounting_pin_user=pin)
        if allowed:
            assert receipts.receipt_scope(req)==(None if role=="office" else uid)
        else:
            with pytest.raises(HTTPException):receipts.receipt_scope(req)


def test_document_snapshot_pdf_and_exemptions(office):
    req,job,_=office
    crm=req.app.state.crm_store
    account=crm.create_customer(dict(company_name="Buyer",address="Service address",billing_address="AP Mailstop"))
    assert crm.update_customer(account["id"],{"payment_terms":"Net 30"})["billing_address"]=="AP Mailstop"
    with pytest.raises(ValidationError):DocCreate(tax_rate=8,tax_exemption="tribal")
    for key in ("tribal","government",""):
        doc=DocCreate(customer="Buyer",service_address="100 Main St, Vista, CA 92084",ship_to="AP Mailstop",
                      reference="Quote reference 188",tax_rate=0,tax_exemption=key,date="2026-12-02",
                      work="Replace closer",items=[dict(qty=1,rate=125,taxable=True,description="Closer")])
        store=req.app.state.documents_store
        row=store.create_pdf("estimate",doc.model_dump())
        assert tax.tax_details(row,job)["tax_exemption"]==key
        words=PdfReader(str(store.dir/row["filename"])).pages[0].extract_text()
        assert words.count("Reference:")==1 and "Quote reference 188" in words and "AP Mailstop" in words



def make_schedule(office,monkeypatch):
    from app.services import pds_crew_reminders as crew
    req,job,other=office
    store=req.app.state.calendar_store
    people={"steven":"Steven Carpenter","alfredo":"Alfredo Lemus","rich":"Richard Ebert",
            "caleb":"Caleb Lopez","erick":"Erick Garcia","aurelio":"Aurelio Valdez","drew2":"Drew Watson"}
    existing={p["id"] for p in req.app.state.employees_store.list()}
    req.app.state.employees_store.list().extend(dict(id=k,name=v,role="tech") for k,v in people.items() if k not in existing)
    store.update_job(job["id"],{"assigned_employee_ids":["steven","alfredo","rich","caleb"],"published_stop_order":"1"})
    store.update_job(other["id"],{"assigned_employee_ids":["erick","aurelio","drew2","caleb"],"published_stop_order":"2"})
    monkeypatch.setattr(crew,"contacts",lambda _: {k:dict(name=v,email=k+"@example.test",sms="555"+str(i)) for i,(k,v) in enumerate(people.items())})
    monkeypatch.setattr(crew,"channel_ready",lambda *_:"")
    out=[]
    monkeypatch.setattr(crew,"submit",lambda *args:out.append(args) or "test-id-"+str(len(out)))
    return req,job,other,people,out


def test_seven_techs_review_notes_then_send_once(office,monkeypatch):
    req,job,other,people,out=make_schedule(office,monkeypatch)
    c=Conversation(req)
    preview,_=message(c,"I'm getting ready to send tomorrow’s reminder emails. Steve and Alfredo both meet at the shop. "
                      "Richard picks up parts from SecLock. Erick and Aurelio meet at the supplier. "
                      "Caleb meets Richard at the Irvine Company first job. Drew Watson goes straight to the site at 7 a.m.")
    assert preview.get("task_decision",{}).get("approve")=="Yes, save notes",preview
    assert "SecLock" in preview["answer"] and len(out)==0
    store=req.app.state.calendar_store
    assert not store.get_job(job["id"]).get("technician_notes")
    send_review,first_turn=message(c,"yes")
    assert "Visit notes saved" in send_review["answer"] and send_review["task_decision"]["approve"]=="Yes, send schedules",send_review
    assert chat.chat(first_turn,req)==send_review and len(out)==0
    previews={p["employee"]:p["text"] for p in send_review["crew_previews"]}
    assert "SecLock" in previews["Richard Ebert"] and all("SecLock" not in v for k,v in previews.items() if k!="Richard Ebert")
    assert "7 am" in previews["Drew Watson"].lower() and "meet at the shop" in previews["Alfredo Lemus"]
    assert "meets Richard" in previews["Caleb Lopez"] and "meets Richard" not in previews["Richard Ebert"]
    assert set(store.get_job(job["id"])["technician_notes"])=={"caleb","rich","steven","alfredo"}
    assert set(store.get_job(other["id"])["technician_notes"])=={"erick","aurelio","drew2"}
    result,last_turn=message(c,"yes")
    assert len(out)==7 and all(args[3]["text"]==previews[people[args[1].split("@")[0]]] for args in out)
    assert chat.chat(last_turn,req)==result and len(out)==7


def test_notes_ambiguous_stop_edit_conflict_and_cancel(office,monkeypatch):
    req,job,other,_,out=make_schedule(office,monkeypatch)
    c=Conversation(req)
    question,_=message(c,"Add quick notes for tomorrow’s crew. Richard meet at the shop and Caleb pick up the order.")
    assert "Which stop" in question["answer"] and len(question["task_choices"])>=2,question
    reply,_=message(c,"2")
    assert "Yes, save notes"==reply["task_decision"]["approve"] and other["customer"] in reply["answer"]
    store=req.app.state.calendar_store
    store.update_job(other["id"],{"technician_notes":{"caleb":"Existing note from office"}})
    assert "changed" in c.send("yes") and not store.get_job(job["id"]).get("technician_notes") and not out
    c.send("cancel")
    msg="Prepare tomorrow's email and text reminders. Alfredo meet at the shop."
    c.send(msg); reviewed,_=message(c,"yes")
    assert {"email","sms"}=={r["channel"] for r in reviewed["crew_previews"]}
    c.send("cancel")
    assert not out and "shop" in store.get_job(job["id"])["technician_notes"]["alfredo"]


def test_personal_notes_unknown_person_and_stale_send(office,monkeypatch):
    req,job,_,_,sent=make_schedule(office,monkeypatch)
    c=Conversation(req)
    r,_=message(c,"Prepare tomorrow’s reminders. Tech one go straight to the site at 7 AM.")
    assert "Who is assigned" in r["answer"] and not r.get("task_decision")
    r,_=message(c,"Steven Carpenter")
    assert r["task_decision"]["approve"]=="Yes, save notes"
    c.send("yes")
    req.app.state.calendar_store.update_job(job["id"],{"technician_notes":{"steven":"Office revision"}})
    assert "changed" in c.send("yes") and not sent
    req.state.auth_role="tech"
    assert "office access" in Conversation(req).send("Prepare tomorrow's reminders. Alfredo meet at the shop.").lower()



def test_reception_call_to_reviewed_dispatch(office):
    req,_,_=office
    c=Conversation(req)
    before=len(req.app.state.calendar_store.list_jobs())
    asked,_=message(c,"Log a service call. Customer: Valley Clinic, caller: Kim Wu, callback: 760-555-0100, issue: rear door drags")
    assert "jobsite" in asked["answer"] and not asked.get("task_decision")
    preview,_=message(c,"100 New Way, Vista, CA")
    assert "rear door drags" in preview["answer"] and preview["task_decision"]["approve"]=="Yes, create ticket"
    assert len(req.app.state.calendar_store.list_jobs())==before
    result,turn=message(c,"yes")
    assert result["navigation"][0]["target"]=="job"
    job=req.app.state.calendar_store.get_job(result["navigation"][0]["job_id"])
    assert job["contact"]=="Kim Wu" and job["phone"]=="760-555-0100" and job["status"]=="Dispatch"
    assert not job.get("assigned_employee_ids") and not job.get("scheduled_time")
    assert chat.chat(turn,req)==result and len(req.app.state.calendar_store.list_jobs())==before+1
    req.state.auth_role="tech"
    req.state.auth_user["role"] = "tech"
    assert "customer name" in Conversation(req).send("Log a service call").lower()
    assert len(req.app.state.calendar_store.list_jobs()) == before + 1


def test_legacy_and_personal_receipt_files(office):
    import json
    req,_,_=office
    req.query_params={}
    owner=req.state.auth_user["id"]
    base,index=receipts._paths(req)
    entries=[dict(id=str(i),stored_file=f"{i}.pdf",filename="r.pdf",uploaded_by_id=uid)
             for i,uid in enumerate([owner,"someone-else",""])]
    index.write_text(json.dumps(entries))
    for r in entries:(base/r["stored_file"]).write_bytes(b"%PDF")
    req.state.auth_role="lead"
    assert [r["id"] for r in receipts.list_receipts(req)["items"]]==["0"]
    for key in ("0","1","2"):
        with pytest.raises(HTTPException):receipts.get_receipt_file(req,key)
    req.state.auth_role="office"
    with pytest.raises(HTTPException):receipts.list_receipts(req)
    req.session["accounting_pin_user"]=owner
    assert len(receipts.list_receipts(req)["items"])==3
    assert receipts.get_receipt_file(req,"2").headers["cache-control"]=="private, no-store"


def test_two_exemptions_and_unclassified_zero_are_distinct(report_ctx):
    from test_pds_data_center_631 import source
    for index,kind in enumerate(("tribal","government","")):
        doc,_=source(report_ctx,"invoice",f"JS0010{index}",True)
        doc.update(tax_rate=0,tax_exemption=kind)
    report_ctx.save()
    result=tax.report(report_ctx.request,period="all")
    assert {r["tax_exemption"] for r in result["cities"]}=={"tribal","government",""}
    assert result["totals"]["exempt_sales"]=="200.00" and result["totals"]["taxable"]=="100.00"
    assert {r["tax_exemption"] for r in csv.DictReader(io.StringIO(tax.export(result)))}=={"tribal","government",""}


def test_van_export_running_balance_date_and_worker_scope(office,monkeypatch):
    req,_,_=office
    monkeypatch.setattr(vans,"_parts",lambda _:{"p":{"part_number":"311S"}})
    monkeypatch.setattr(vans,"_people",lambda _:{"alfredo":{"name":"Alfredo Lemus"},"steven":{"name":"Steven Carpenter"}})
    data=vans._initial()
    data["events"]=[dict(id=str(i),part_id="p",employee_id=who,delta=qty,quantity=abs(qty),movement="load",created_at=day)
                    for i,(who,qty,day) in enumerate([("alfredo",3,"2026-11-20"),("steven",8,"2026-12-01"),("alfredo",2,"2026-12-02")])]
    vans._write(vans._path(req),data)
    c=Conversation(req)
    result,_=message(c,"Export van stock movements for December 2026 as a CSV")
    assert result["csv_download"].startswith("/pds-van-stock/movements.csv?")
    req.state.auth_user={"id":"alfredo","name":"Alfredo Lemus"}
    req.state.auth_role="tech"
    rows=list(csv.DictReader(io.StringIO(vans.movements_csv(req,month="2026-12").body.decode())))
    assert len(rows)==1 and rows[0]["quantity_before"]=="3" and rows[0]["quantity_after"]=="5"


def test_conversational_notes_keep_speaker_words_and_request_missing_visit(office,monkeypatch):
    from app.services import pds_conversation_tasks as tasks, moses_reminder_notes as notes
    request,job,_,_,sent=make_schedule(office,monkeypatch)
    line="For Richard the plan is first thing at SecLock, then on to the job."
    data={"name":"Richard","note":"first thing at SecLock, then on to the job","evidence":line}
    monkeypatch.setattr(tasks,"language_fields",lambda *_: {"directions":[data]})
    c=Conversation(request)
    prepared,_=message(c,"Prepare tomorrow's reminder emails. "+line)
    assert prepared["task_decision"]["approve"]=="Yes, save notes" and "Richard Ebert" in prepared["answer"]
    assert data["note"] in prepared["answer"] and not sent
    data["note"]="actually pick up cash instead"
    assert not notes.spoken_directions(line)
