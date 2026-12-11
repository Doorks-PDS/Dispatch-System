from uuid import uuid4

from app.routers import doorks_assistant as chat
from test_pds_conversation_615 import ctx, Conversation
from test_moses_schedule_lookup_620 import dispatch
from test_pds_quick_reminders_624 import office, BASE, DAY, VISIT


def job(store, name, day, number):
    return store.create_job(dict(customer=name, date=day, kind="dispatch", job_number=number))


def test_spoken_moves_keep_crew_and_time_and_archive_prior_instructions(dispatch):
    req, _, _ = dispatch
    store = req.app.state.calendar_store
    coffee = job(store, "S3 Coffee", "2026-12-01", "1226-31")
    store.update_job(coffee["id"], dict(assigned_lead_id="steven", assigned_technician_ids=["alfredo"],
                     published_stop_order="2", published_visit_time="09:30", crew_note="Collect material",
                     technician_notes={"alfredo": "Bring the ladder"}))
    hotel = job(store, "InterContinental San Diego", "2026-11-30", "0926-8")
    ret = str(uuid4())
    store.save_visit(hotel["id"], ret, dict(date="2026-12-02", employee_ids=["alfredo"],
                     order="1", time="07:45", crew_note="Loading dock"), None, {})
    c = Conversation(req)
    preview = c.send("Can you move the S3 coffee job that's on today's date to tomorrow?")
    assert all(x in preview for x in ("S3 Coffee", "2026-12-01 → 2026-12-02", "Steven Carpenter", "Second job", "9:30 AM", "confirm"))
    assert store.get_job(coffee["id"])["date"] == "2026-12-01"
    assert "Moved S3 Coffee" in c.send("Yes.")
    saved = store.get_job(coffee["id"])
    assert saved["assigned_lead_id"] == "steven" and saved["assigned_technician_ids"] == ["alfredo"]
    assert saved["date"] == "2026-12-02" and not saved["crew_note"]
    assert not saved["technician_notes"]
    assert saved["visit_note_history"][-1]["technician_notes"]["alfredo"]=="Bring the ladder"
    preview = c.send("Move the intercontinental job that's on tomorrow's date to next Monday, December 7th.")
    assert "2026-12-02 → 2026-12-07" in preview and "First job · 7:45 AM" in preview
    confirmation = c.payload("yes")
    assert chat.chat(confirmation, req) == chat.chat(confirmation, req)
    saved = store.get_job(hotel["id"])
    assert saved["date"] == "2026-11-30"
    assert [v["date"] for v in saved["schedule_visits"]] == ["2026-12-07"]
    assert not saved["schedule_visits"][0].get("crew_note")
    assert saved["visit_note_history"][-1]["crew_note"]=="Loading dock"


def test_target_correction_and_switch_do_not_use_destination_candidates(dispatch):
    req,irvine,_=dispatch
    c=Conversation(req)
    assert "currently on" in c.send("Move the Irvine job to Friday")
    assert "2026-12-02 → 2026-12-04" in c.send("Tomorrow.")
    assert "2026-12-02 → 2026-12-07" in c.send("Schedule it for Monday, December 7th.")
    reply=c.send("Move the Tri-City job on tomorrow's date to next Monday, December 8th.")
    assert "What new date" in reply and "Tri-City" in reply and "confirm" not in reply
    assert "2026-12-02 → 2026-12-08" in c.send("Tuesday December 8th.")
    assert "Canceled" in c.send("cancel")
    assert req.app.state.calendar_store.get_job(irvine["id"])["date"] == "2026-12-02"


def test_ambiguous_and_stale_move(dispatch):
    req,_,_=dispatch
    store=req.app.state.calendar_store
    a=job(store,"S3 Coffee","2026-12-01","1226-31")
    b=job(store,"S3 Coffee","2026-12-01","1226-32")
    c=Conversation(req)
    options=c.send("Move the S3 Coffee job from today to tomorrow")
    assert all(x in options for x in ("Which visit on 2026-12-01","1226-31","1226-32"))
    assert "Irvine" not in options and "confirm" not in c.send("yes")
    assert "1226-32" in c.send("option 2")
    store.update_job(b["id"],{"published_stop_order":"3"})
    assert "changed" in c.send("yes")
    assert all(store.get_job(j["id"])["date"]=="2026-12-01" for j in [a,b])


def test_no_cross_site_move_and_access(dispatch):
    req,irvine,_=dispatch
    c=Conversation(req)
    assert "couldn’t find" in c.send("Move the Missing Site visit from tomorrow to Friday")
    assert "confirm" not in c.send("yes")
    req.state.auth_role="tech"
    reply=Conversation(req).send("Reschedule the Irvine job tomorrow to Friday")
    assert "access" in reply.lower() or "office" in reply.lower()
    assert req.app.state.calendar_store.get_job(irvine["id"])["date"]=="2026-12-02"


def test_move_preserves_unpublished_plan(dispatch):
    req,irvine,_=dispatch
    store=req.app.state.calendar_store
    store.update_job(irvine["id"],dict(assignment_tentative=True, scheduled_date="2026-12-15",
                     planned_employee_ids=["alfredo"],scheduled_time="14:15",published_visit_time="08:30"))
    c=Conversation(req)
    assert "confirm" in c.send("Move the Irvine job from tomorrow to Friday")
    assert "Moved" in c.send("yes")
    saved=store.get_job(irvine["id"])
    assert saved["date"]=="2026-12-04" and saved["assignment_tentative"]
    assert saved["scheduled_date"]=="2026-12-15" and saved["scheduled_time"]=="14:15"
    assert saved["planned_employee_ids"]==["alfredo"] and saved["published_visit_time"]=="08:30"


def test_help_with_named_estimate(dispatch):
    req,_,_=dispatch
    c=Conversation(req)
    message="Help me with an estimate to furnish and install a new 311 overhead concealed door closer for Saddleback Design Company."
    response=chat.chat(c.payload(message),req)
    assert response["standalone_estimate"]=={"customer":"Saddleback Design Company",
            "scope":"furnish and install a new 311 overhead concealed door closer"}


def test_personal_daily_delivery_and_empty_notes(office):
    client,req,jobs,sent=office
    jobs.append(dict(id="second",date=DAY,job_number="1226-6",customer="Amazon",
                     assigned_employee_ids=["Drew"],published_stop_order="2"))
    jobs[0]["published_stop_order"]="1"
    shared="Richard, pick up <hinges>. Alfredo, go to the site."
    jobs[0]["crew_note"]=shared
    payload=dict(day=DAY,channels=["email","sms"])
    assert not sent
    report=client.post(BASE+"reminder-preview",json=payload).json()
    result=client.post(BASE+"remind",json={**payload,"fingerprint":report["fingerprint"]})
    assert result.status_code==200 and len(sent)==4
    for channel,address,_,body in sent:
        text=body["text"] if channel=="email" else body
        assert text.count(shared)==1 and text.count("Notes:")==1
        if "Amazon" in text:
            assert text.index(shared)<text.index("Amazon") and "Call dispatch." in text
        else:
            assert "Check the loading dock." in text
        if channel=="email":
            assert body["html"].count("<strong>Notes</strong>")==1 and "&lt;hinges&gt;" in body["html"]
    assert all(r["status"]=="Already submitted" for r in client.post(BASE+"remind",json=payload).json()["results"])


def test_ticket_quick_message_stays_inside_its_stop(office):
    client,_,jobs,sent=office
    jobs[0].update(published_stop_order="2",customer="Cushman & Wakefield")
    jobs.append(dict(id="other",date=DAY,customer="Amazon",job_number="1226-6",
                     assigned_employee_ids=["Drew"],published_stop_order="1"))
    payload=dict(day=DAY,channels=["email","sms"],recipient_ids=["Drew"],quick_message="Grab hinges",**VISIT)
    reply=client.post(BASE+"remind",json=payload)
    assert reply.status_code==200 and len(sent)==2
    for channel,_,_,body in sent:
        text=body["text"] if channel=="email" else body
        assert text.count("Cushman & Wakefield")==1
        assert text.index("Amazon") < text.index("Cushman & Wakefield") < text.index("Notes: Grab hinges")
