from datetime import date

import pytest
from fastapi import HTTPException

from app.routers import pds_personal_paperwork as work, timecards
from test_moses_dispatch_time_632 import office, as_drew
from test_moses_schedule_lookup_620 import dispatch
from test_pds_conversation_615 import Conversation, ctx


@pytest.mark.parametrize("role", ["office", "office_admin"])
def test_office_daily_forms_but_no_timecards(office, monkeypatch, role):
    req, job, other = office
    req.state.auth_role = role
    monkeypatch.setattr(work, "office_today", lambda: date(2026, 12, 3))
    store = req.app.state.calendar_store
    store.update_job(job["id"], {"assigned_employee_ids": ["j", "steven"]})
    lead = store.create_job(dict(kind="sales_lead", customer="Private Lead",
                                 job_number="1226-33", date="2026-12-02"))
    store.update_job(lead["id"], {"assigned_lead_id": "j"})
    store.update_job(other["id"], {"assigned_employee_ids": ["alfredo"]})
    fields = dict(date="2026-12-01", technician_name="Jason Office", door_type="Storefront Door",
                  time_in="08:00", time_out="09:00", recommendations="Replace closer")
    store.add_completion_form(lead["id"], fields)
    def due():
        return {(x["job_id"], x["form_kind"]) for x in work.reminders(req)["items"]}
    assert due() == {(job["id"], "completion"), (lead["id"], "recommendation")}
    with pytest.raises(HTTPException) as e:
        work.out_sick(work.Resolution(date=date(2026,12,2)), req)
    assert e.value.status_code == 403
    c = Conversation(req)
    prompt = c.send("Do my recommendation form for job #1226-33 on 2026-12-02")
    assert "type of door" in prompt, prompt
    c.send("Storefront Door")
    c.send("8:00 AM to 9:00 AM")
    c.send("Replace the closer.")
    assert "confirm" in c.send("One overhead closer.")
    assert "filed the recommendation form" in c.send("yes").lower()
    assert due() == {(job["id"], "completion")}
    work.did_not_visit(work.Resolution(job_id=job["id"],visit_id="primary",date=date(2026,12,2)), req)
    assert not due()
    req.state.auth_role="tech"
    req.state.auth_user={"id":"steven", "name":"Steven Carpenter"}
    assert {x["kind"] for x in work.reminders(req)["items"]} == {"timecard","form"}


@pytest.mark.parametrize("role", ["office", "office_admin"])
def test_office_timesheet_for_staff(office, role):
    req, _, _ = office
    req.state.auth_role=role
    c = Conversation(req)
    assert "Who worked the shift" in c.send("Enter my timecard for yesterday from 7 AM to 3 PM, no lunch")
    assert "Drew Hill" in c.send("Drew.")
    answer = c.send("Drew Hill")
    assert all(x in answer for x in ["Drew Hill","07:00","15:00","confirm"]), answer
    assert "Saved Drew Hill" in c.send("yes")
    row, = req.app.state.timecards_store.list()
    assert (row["employee_id"], row["entered_by_user_id"], row["entered_by_name"]) == ("d","u-j","Jason Office")
    assert not row["supervisor_approved"]
    for name in ("Jason Office", "nobody"):
        assert "confirm" not in Conversation(req).send(f"Enter a timecard for {name} today 7 AM to 4 PM, no lunch")
    c = Conversation(req)
    assert "Steven Carpenter" in c.send("Fill out Steve's timecard for today, 8 AM to 5 PM, no lunch")
    req.state.auth_role = "tech"
    req.state.auth_user["name"]="Drew Hill"
    assert "Saved" not in c.send("yes")
    assert len(req.app.state.timecards_store.list())==1


@pytest.mark.parametrize("role", ["office", "office_admin"])
def test_manual_office_entry_and_review(office, role, monkeypatch):
    req, _, _ = office
    req.state.auth_role = role
    req.app.state.employees_store.list()[0]["role"] = "lead"
    monkeypatch.setattr(work, "office_today", lambda: date(2026,12,3))
    assert set(p["role"] for p in timecards.timecard_staff(req)["staff"])=={"tech"}
    values = dict(date="2026-12-02", start_time="07:15", end_time="15:45")
    with pytest.raises(HTTPException):
        timecards.create_timecard(req,timecards.TimeCardCreate(technician_name="Jason Office",**values))
    item = timecards.create_timecard(req,timecards.TimeCardCreate(employee_id="d",**values))["item"]
    assert item["technician_name"]=="Drew Hill" and item["entered_by_user_id"]=="u-j"
    with pytest.raises(HTTPException):
        timecards.update_timecard(req,item["id"],timecards.TimeCardCreate(technician_name="Jason Office",**values))
    revised = timecards.update_timecard(req,item["id"],timecards.TimeCardCreate(technician_name="Drew Hill",supervisor_approved=True,**values))
    assert revised["item"]["supervisor_approved"]
    as_drew(req)
    req.state.auth_role = "lead"
    assert not [x for x in work.reminders(req)["items"] if x["kind"]=="timecard"]
    assert [r["id"] for r in timecards.list_timecards(req)["items"]]==[item["id"]]
    with pytest.raises(HTTPException):
        timecards.create_timecard(req,timecards.TimeCardCreate(employee_id="steven",**values))
    msg=Conversation(req).send("Enter a timecard for Steven Carpenter today, 7 AM to 4 PM, no lunch")
    assert "your own" in msg and "confirm" not in msg


def test_recipient_revalidated_after_review(office):
    req,_,_=office
    c=Conversation(req)
    m=c.send("File a timecard for Alfredo for today, 6 AM to 2 PM, no lunch")
    assert all(x in m for x in ("Alfredo Lemus", "06:00","14:00","confirm")),m
    next(e for e in req.app.state.employees_store.list() if e["id"]=="alfredo")["role"]="office"
    assert "Saved" not in c.send("yes")
    assert not req.app.state.timecards_store.list()


def as_hybrid(req):
    from app.services.pds_roles import effective_role
    as_drew(req)
    req.state.auth_user["role"] = "hybrid"
    req.state.auth_role = effective_role("hybrid")
    next(e for e in req.app.state.employees_store.list() if e["id"] == "d")["role"] = "hybrid"


def test_hybrid_shift_required_then_filed_by_moses(office, monkeypatch):
    req, _, _ = office
    monkeypatch.setattr(work, "office_today", lambda: date(2026, 12, 3))
    as_hybrid(req)
    assert [(x["kind"], x["date"]) for x in work.reminders(req)["items"] if x["kind"]=="timecard"] == [("timecard", "2026-12-02")]
    c = Conversation(req)
    assert "Drew Hill" in c.send("File my timecard for December 2, 7 AM to 3 PM, no lunch")
    assert "Saved Drew Hill" in c.send("yes")
    assert not any(t["kind"]=="timecard" for t in work.reminders(req)["items"])
    row, = timecards.list_timecards(req)["items"]
    assert (row["employee_id"], row["entered_by_user_id"]) == ("d", "u-d")
    with pytest.raises(HTTPException) as denial:
        timecards.create_timecard(req, timecards.TimeCardCreate(employee_id="alfredo", date="2026-12-02"))
    assert denial.value.status_code == 403


@pytest.mark.parametrize("role", ["office", "office_admin"])
def test_office_filing_for_hybrid_clears_workers_reminder(office, monkeypatch, role):
    req, _, _ = office
    as_hybrid(req)
    monkeypatch.setattr(work, "office_today", lambda: date(2026, 12, 3))
    assert work.reminders(req)["items"]
    req.state.auth_user = {"id": "u-j", "name": "Jason Office", "role": role}
    req.state.auth_role = role
    assert any(p["id"] == "d" and p["role"] == "tech" for p in timecards.timecard_staff(req)["staff"])
    card = timecards.create_timecard(req, timecards.TimeCardCreate(employee_id="d", date="2026-12-02",
                                      start_time="07:00", end_time="15:00"))["item"]
    assert card["employee_id"] == "d" and card["entered_by_user_id"] == "u-j"
    as_hybrid(req)
    assert not any(t["kind"]=="timecard" for t in work.reminders(req)["items"])


@pytest.mark.parametrize("role", ["tech", "lead", "hybrid", "office", "office_admin"])
def test_purchase_role_boundaries(office, role):
    from app.routers import pds_purchase_orders as po
    from app.services.pds_roles import effective_role
    req, _, _ = office
    req.state.auth_user["role"] = role
    req.state.auth_role = effective_role(role)
    data = po.POInput(data={"vendor": "Supplier", "status": "Draft", "quantity": "2"})
    if role in {"tech", "lead", "hybrid"}:
        with pytest.raises(HTTPException) as denial:
            po.create_order(data, req)
        assert denial.value.status_code == 403
        if role == "hybrid":
            from copy import copy
            admin = copy(req)
            admin.state = copy(req.state)
            admin.state.auth_user = {"id":"qa-office", "role":"office", "name":"Office User"}
            admin.state.auth_role = "office"
            rid = po.create_order(data, admin)["id"]
            for changes in ({"payment_status":"Paid"}, {"status":"Billed"}, {"status":"Ordered"}):
                with pytest.raises(HTTPException) as denial:
                    po.update_order(rid,po.POInput(data=changes),req)
                assert denial.value.status_code == 403
            with pytest.raises(HTTPException) as deletion:
                po.delete_purchase_order("pds", rid, req)
            assert deletion.value.status_code == 403
            po.update_order(rid,po.POInput(data={"status":"Ordered"}),admin)
            receipt = po.ReceiveInput(quantity=1, request_id="delivery-1")
            with pytest.raises(HTTPException) as denial:
                po.receive_po("pds", rid, receipt, req)
            assert denial.value.status_code == 403
            po.receive_po("pds", rid, receipt, admin)
            assert po.receive_po("pds", rid, receipt, admin)["duplicate"]
        return
    record = po.create_order(data, req)
    assert record["created_by_role"] == role
    rid = record["id"]
    assert po.update_order(rid, po.POInput(data={"status": "Ordered"}), req)["status"] == "Ordered"
    receipt = po.ReceiveInput(quantity=1, request_id="delivery-1")
    po.receive_po("pds", rid, receipt, req)
    assert po.receive_po("pds", rid, receipt, req)["duplicate"]


def test_moses_stock_po_requires_office_for_editor_and_prices(office):
    import json
    from app.routers import doorks_assistant as chat
    req, _, _ = office
    as_hybrid(req)
    suppliers = req.app.state.data_dir / "pds_suppliers"
    suppliers.mkdir(exist_ok=True)
    (suppliers/"records.json").write_text(json.dumps([{"id":"sl","name":"SecLock"}]))
    (req.app.state.data_dir/"parts_catalog.json").write_text(json.dumps({"items":[
        {"id":"a","part_number":"311S","description":"Concealed closer","supplier":"SecLock","supplier_cost":75}]}))
    prompt = "Create a purchase order for two 311S from SecLock for shop stock"
    reply = chat.chat(Conversation(req).payload(prompt), req)
    assert "75.00" not in str(reply) and not reply.get("navigation")
    assert "access" in reply["answer"].lower() or "office" in reply["answer"].lower()
    req.state.auth_user = {"id":"qa-office", "role":"office", "name":"Office User"}
    req.state.auth_role = "office"
    c = Conversation(req)
    summary = c.send(prompt)
    assert all(word in summary for word in ["confirm","SecLock","311S","75.00"]), summary
    handoff, = chat.chat(c.payload("yes"), req)["navigation"]
    assert handoff["target"] == "purchase_editor"
    assert handoff["editor"]["line_items"][0]["quantity"] == 2
    assert not (req.app.state.data_dir/"pds_purchase_orders"/"records.json").exists()


def test_directory_reads_preserve_role_changes(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from app.services.user_store import UsersStore
    monkeypatch.setenv("DOORKS_DATA_DIR", str(tmp_path))
    store = UsersStore(tmp_path)
    user = store.create_user(username="qa", name="QA", email="", role="lead", password="test-only", pin="1234")
    before = store.path.stat().st_mtime_ns
    assert store.get_by_id(user["id"])["role"] == "tech"
    assert store.path.stat().st_mtime_ns == before
    with ThreadPoolExecutor(max_workers=6) as pool:
        actions = [pool.submit(store.list_users) for _ in range(8)]
        actions.append(pool.submit(store.update_user, user["id"], role="hybrid"))
        actions.append(pool.submit(store.update_user, user["id"], email="updated@example.test"))
        for action in actions:
            action.result()
    record=store.get_by_id(user["id"])
    assert (record["role"],record["email"])==("tech","updated@example.test")


def test_supplier_email_rechecks_office_role_for_proposal_send_and_history(tmp_path, monkeypatch):
    from app.services import moses_po_delivery as delivery
    from test_moses_po_delivery import setup
    req, _, _ = setup(tmp_path, monkeypatch, "pds")
    req.state.auth_user = {"id": "d", "name": "Taylor", "role": "office", "email": "office@example.test"}
    req.state.auth_role = "office"
    transmissions = []
    def transmit(snapshot, pdf):
        transmissions.append(pdf)
        return "test-provider-id"
    monkeypatch.setattr(delivery, "_transmit", transmit)
    proposal = delivery.propose(req, "pds", "po1")["proposal"]
    assert proposal["to"] == "ap@vendor.example" and not transmissions
    req.state.auth_role = "lead"
    for role in ("lead", "hybrid"):
        req.state.auth_user["role"] = role
        for method, args in ((delivery.propose, ("po1",)), (delivery.history, ("po1",)),
                             (delivery.decide, (proposal["id"], True))):
            with pytest.raises(HTTPException) as denial:
                method(req, "pds", *args)
            assert denial.value.status_code == 403 and not transmissions
    req.state.auth_role = req.state.auth_user["role"] = "office"
    assert delivery.decide(req, "pds", proposal["id"], True)["sent"]
    assert len(transmissions)==1 and transmissions[0].startswith(b"%PDF")
    assert delivery.history(req, "pds", "po1")[0]["state"] == "sent"


@pytest.mark.parametrize("kind", ["dispatch", "sales_lead"])
def test_each_scheduled_crew_member_owes_their_own_form(office, monkeypatch, kind):
    req, job, _ = office
    monkeypatch.setattr(work, "office_today", lambda: date(2026, 12, 3))
    store = req.app.state.calendar_store
    store.update_job(job["id"], {"kind": kind, "assigned_employee_ids": ["j", "steven"]})
    def owes_form():
        return any(t.get("job_id") == job["id"] for t in work.reminders(req)["items"])
    assert owes_form()
    store.add_completion_form(job["id"], dict(date="2026-12-02", technician_name="Jason Office",
        door_type="Storefront Door", time_in="08:00", time_out="09:00",
        form_kind="recommendation" if kind == "sales_lead" else "completion"))
    assert not owes_form()
    req.state.auth_role = "tech"
    req.state.auth_user = {"id":"steven", "name":"Steven Carpenter"}
    assert owes_form()


@pytest.mark.parametrize("role", ["tech", "lead", "hybrid"])
def test_weekend_timecards_are_voluntary_and_friday_carries_to_monday(office, monkeypatch, role):
    req, _, _ = office
    as_drew(req)
    req.state.auth_role = role
    req.state.auth_user['role'] = role
    person = work.employee(req)[1]
    def reminders(day):
        monkeypatch.setattr(work, 'office_today', lambda: date(2026, 12, day))
        return {t['date'] for t in work.reminders(req)['items'] if t['kind']=='timecard'}
    assert '2026-12-03' in reminders(4)
    assert reminders(5) == reminders(6) == {'2026-12-03'}
    assert {'2026-12-05','2026-12-06'}.isdisjoint(reminders(7))
    assert '2026-12-04' in reminders(7)
    timecards.create_timecard(req,timecards.TimeCardCreate(
        employee_id=person['id'],technician_name=person['name'],date='2026-12-05',start_time='08:00',end_time='10:00'))
    assert any(r['date']=='2026-12-05' for r in req.app.state.timecards_store.list())


def test_overdue_visit_survives_reassignment_and_clears_on_matching_form(office,monkeypatch):
    from app.services import pds_visit_paperwork as forms
    req, _, _ = office
    as_drew(req)
    monkeypatch.setattr(work,"office_today",lambda:date(2026,12,6))
    monkeypatch.setattr(forms,"office_today",lambda:date(2026,12,6))
    store=req.app.state.calendar_store
    lead=store.create_job({"kind":"sales_lead","customer":"Old visit","date":"2026-11-12"})
    store.update_job(lead["id"],{"assigned_employee_ids":["d","alfredo"]})
    store.update_job(lead["id"],{"assigned_employee_ids":["alfredo"],"date":"2026-12-10"})
    def due():
        return [(r["date"],r["form_kind"]) for r in work.reminders(req)["items"] if r.get("job_id")==lead["id"]]
    assert due()==[("2026-11-12","recommendation")]
    data=store._load()
    saved=next(j for j in data["jobs"] if j["id"]==lead["id"])
    saved["recommendation_forms"]=[dict(form_date="2026-11-12",employee_id="alfredo",technician_name="Drew Hill")]
    store._save(data)
    assert due()==[("2026-11-12","recommendation")]
    saved["recommendation_forms"].append(dict(form_date="2026-11-12",employee_id="d",technician_name="Earlier display name"))
    store._save(data)
    assert due()==[]
