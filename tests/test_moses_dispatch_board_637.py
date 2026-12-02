from app.routers import doorks_assistant as chat
from app.services import moses_dispatch_board as board, pds_conversation_tasks as tasks, moses_work_list
from app.services.pds_visit_slot import primary_visit
from test_pds_office_634 import make_schedule, message
from test_moses_dispatch_time_632 import office
from test_moses_schedule_lookup_620 import dispatch
from test_pds_conversation_615 import Conversation, ctx

BRIEF=("Okay, um, let's set the schedule for tomorrow and send out the reminder emails. "
       "Job number one for Richard and Alfredo is #1126-67. Richard meet at the shop. "
       "Alfredo go straight to the jobsite. Their second stop is Tri-City. Crew note: Check in at reception.")


def setup_day(office,mp):
    req,one,two,people,sent=make_schedule(office,mp)
    store=req.app.state.calendar_store
    for row,day in [(one,"2026-12-04"),(two,"2026-12-02")]:
        store.update_job(row["id"],dict(date=day,assigned_employee_ids=[],assigned_technician_ids=[],assigned_lead_id="",
                                        published_stop_order="",published_visit_time=""))
    return Conversation(req),store,one,two,sent


def test_dispatch_board_end_to_end(office,monkeypatch):
    c,store,one,two,sent=setup_day(office,monkeypatch)
    r,_=message(c,BRIEF)
    assert r.get("task_decision",{}).get("approve")=="Yes, save schedule",r
    assert all(t in r["answer"] for t in ("2026-12-04 to 2026-12-02","Richard Ebert","Alfredo Lemus","First job","Second job","Check in at reception"))
    assert not primary_visit(store.get_job(one["id"]))["employee_ids"] and not sent
    ready,turn=message(c,"yes")
    assert ready.get("task_decision",{}).get("approve")=="Yes, send schedules", ready
    assert chat.chat(turn,c.r)==ready and not sent
    for order,row in enumerate([one,two],1):
        saved=primary_visit(store.get_job(row["id"]))
        assert saved["date"]=="2026-12-02" and saved["order"]==str(order) and saved["employee_ids"]==["rich","alfredo"]
    texts={p["employee"]:p["text"] for p in ready["crew_previews"]}
    assert "meet at the shop" in texts["Richard Ebert"] and "go straight" not in texts["Richard Ebert"]
    assert "go straight" in texts["Alfredo Lemus"] and "meet at the shop" not in texts["Alfredo Lemus"]
    assert all("Check in at reception" in s for s in texts.values())
    done,turn=message(c,"yes")
    assert len(sent)==2 and chat.chat(turn,c.r)==done and len(sent)==2


def test_concurrent_edit_blocks_whole_board(office,monkeypatch):
    c,store,one,two,sent=setup_day(office,monkeypatch)
    assert message(c,BRIEF)[0].get("task_decision")
    store.update_job(two["id"],{"published_stop_order":"3","assigned_employee_ids":["caleb"]})
    r=c.send("yes")
    assert "changed" in r and not primary_visit(store.get_job(one["id"]))["employee_ids"] and not sent
    assert "Previous crew: Caleb" in c.send("review the board")
    c.send("cancel")
    assert not primary_visit(store.get_job(one["id"]))["employee_ids"]


def test_conversational_corrections_and_aliases(office,monkeypatch):
    c,store,one,two,sent=setup_day(office,monkeypatch)
    r=c.send("Hey Moses, um, let's set the the freaking schedule for tomorrow. "
             "Second job—actually, first job for Tech A and Tech B is #1126-67. Tech A meet at the shop.")
    assert "Tech A" in r,r
    r=c.send("Tech A is Richard and Tech B is Alfredo")
    assert "First job" in r and "Richard Ebert: meet at the shop" in r,r
    r=c.send("Actually, make it the third stop")
    assert "Third job" in r,r
    assert "Saved 1" in c.send("yes") and not sent
    assert primary_visit(store.get_job(one["id"]))["order"]=="3"


def test_editable_board_with_an_unclear_phrase(office,monkeypatch):
    c,store,one,two,sent=setup_day(office,monkeypatch)
    assert "Which job" in c.send("Let's build tomorrow's schedule.")
    reply=c.send("First job for Richard is Tri-City. Waffle tumble jumble. Second job for Alfredo is #1126-67.")
    assert "rephrase" in reply,reply
    reply=c.send("skip this instruction")
    assert "First job" in reply and "Second job" in reply,reply
    assert not sent


def test_field_user_cannot_build(office):
    req,_,_=office
    req.state.auth_role="tech"
    assert "office access" in Conversation(req).send(BRIEF).lower()


def test_queue_recognizes_accounting_lookups():
    steps=moses_work_list.split("Change this job description to check the closer and separately show which jobs need supplier quotes",tasks.intent)
    assert [kind for kind,_ in steps]==["ticket_detail","supplier_quotes"]


def test_board_first_then_clarify_job_number_and_change_selected_row(office,monkeypatch):
    c,store,one,two,sent=setup_day(office,monkeypatch)
    msg="Let's build tomorrow's schedule. First job for Alfredo is Irvine. Second job for Richard is Tri-City."
    res,_=message(c,msg)
    assert "Which visit for Irvine" in res["answer"],res
    res,_=message(c,"#1126-67")
    assert "Save the schedule" in res["answer"]
    res,_=message(c,"Actually, third stop")
    assert "Which job" in res["answer"] and len(res["task_choices"])>=2
    res,_=message(c,"2")
    assert "Third job" in res["answer"] and "First job" in res["answer"]
    c.send("cancel")
    assert not primary_visit(store.get_job(one["id"]))["employee_ids"] and not sent


def test_collision_and_approved_time_off_are_reviewed(office,monkeypatch):
    c,store,one,two,sent=setup_day(office,monkeypatch)
    store.update_job(two["id"],dict(assigned_employee_ids=["rich"],published_stop_order="1"))
    timeoff=c.r.app.state.timeoff_store
    monkeypatch.setattr(timeoff,'list_items',lambda **kw:[dict(employee_name="Richard Ebert",start_date="2026-12-02",end_date="2026-12-02")])
    res,_=message(c,"Set tomorrow's schedule. First job for Richard is #1126-67 at 7 am.")
    assert "Check overlap" in res["answer"] and "Approved time off: Richard" in res["answer"] and "07:00" in res["answer"],res
    store.update_job(two["id"],dict(published_stop_order="2"))
    assert "changed" in c.send("um, yes")
    assert primary_visit(store.get_job(one["id"]))["date"]=="2026-12-04" and not sent


def test_only_named_recipients_cannot_send_to_whole_team(office,monkeypatch):
    c,store,one,two,sent=setup_day(office,monkeypatch)
    res,_=message(c,"Build tomorrow's schedule. First job for Richard and Alfredo is Tri-City. Send the reminders to Richard only.")
    assert "Select the individual recipients" in res["answer"],res
    res,_=message(c,"yes")
    assert "Customize" in res["answer"] and not res.get("task_decision")
    c.send("yes")
    assert not sent


def test_unmatched_detail_never_enters_approved_plan(office,monkeypatch):
    c,store,one,two,sent=setup_day(office,monkeypatch)
    reply,_=message(c,"Build tomorrow's schedule. First job for Richard is Tri-City #1126-67.")
    assert not reply.get("task_decision") and "couldn’t find" in reply['answer']
    assert not sent and not primary_visit(store.get_job(one["id"]))["employee_ids"]


def test_compound_office_change_and_supplier_lookup(office):
    req,one,_=office
    c=Conversation(req,one["id"])
    res,_=message(c,"Uh, change this job description to check the door closer and separately show which jobs need supplier quotes")
    assert res.get("task_decision") and "Still queued" in res["answer"],res
    res,_=message(c,"um, yes")
    assert req.app.state.calendar_store.get_job(one["id"])["job_notes"]=="check the door closer"
    res,_=message(c,"next task")
    assert res.get("navigation") and res["navigation"][0]["target"]=="supplier_quotes",res


def test_language_interpreter_must_ground_crew_and_stop(monkeypatch):
    words="Have Richard handle Tri-City as his second job"
    data=dict(site="Tri-City",crew=["Richard"],slot="second job")
    monkeypatch.setattr(board,"language_fields",lambda *_:data)
    assert board.semantic_line(words)["order"]=="2"
    data["crew"]=["Steve"]
    assert board.semantic_line(words) is None


def test_cancel_after_save_preserves_calendar_without_delivery(office,monkeypatch):
    c,store,one,two,sent=setup_day(office,monkeypatch)
    assert message(c,BRIEF)[0].get("task_decision")
    assert message(c,"yes")[0]["crew_previews"]
    c.send("cancel")
    assert primary_visit(store.get_job(one["id"]))["employee_ids"]==["rich","alfredo"] and not sent
