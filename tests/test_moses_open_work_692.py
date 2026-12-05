"""Exercise spoken ticket selection and calendar visibility through the office workflows."""
import pytest
from app.routers import pds_calendar_queue as queue
from app.services.pds_job_pages import calendar_days
from app.services.pds_visit_slot import primary_visit
from test_dispatch_desk_691 import office, dispatch, ctx
from test_moses_dispatch_board_637 import setup_day
from test_pds_office_634 import message


@pytest.fixture
def alex(office,monkeypatch):
    chat,store,*_=setup_day(office,monkeypatch)
    tickets=[]
    for i,(kind,status,site,description) in enumerate([
        ("dispatch","Dispatch","4040 Town Center Dr","North entrance closer leaks"),
        ("dispatch","Parts on Order","4040 Town Center Drive","South entrance operator"),
        ("sales_lead","Sales Lead","4210 Town Center Dr","New glass survey"),
        ("dispatch","Scheduled","4040 Town Center Dr","Loading dock inspection")]):
        job=store.create_job(dict(customer="Alexandria Properties",address=site,kind=kind,status=status,
                                  description=description,job_number=f"1226-{i+61}",date="2026-12-04"))
        tickets.append(job)
    store.update_job(tickets[1]["id"],dict(completion_forms=[dict(date="2026-11-27",tech_notes="Measured the header")]))
    store.update_job(tickets[3]["id"],dict(assigned_employee_ids=["rich"],published_stop_order="2",published_visit_time="10:30"))
    return chat,store,tickets


def test_choose_spoken_address_decline_first_then_book(alex):
    c,store,rows=alex
    response,_=message(c,"Hey Moses, grab the Alexandria job for 40-40 Town Center Drive")
    assert len(response["task_choices"])==3,response
    assert "Measured the header" in response["answer"] and "Loading dock" in response["answer"]
    assert "4210" not in response["answer"]
    assert "Which day" in c.send("Oh yeah, it's the first one")
    retry=c.send("No, that's not it. Is there another one?")
    assert rows[0]["job_number"] not in retry and rows[1]["job_number"] in retry,retry
    assert "Which day" in c.send("the first one")
    assert "Who should work" in c.send("Put it on tomorrow")
    proposal,_=message(c,"Richard and Alfredo, first stop")
    assert "From Open Work" in proposal["answer"] and "Alfredo" in proposal["answer"],proposal
    assert proposal["task_decision"]
    assert store.get_job(rows[1]["id"])["status"]=="Parts on Order"
    assert "Saved 1" in c.send("yes")
    result=store.get_job(rows[1]["id"])
    assert primary_visit(result)["employee_ids"]==["rich","alfredo"]
    assert result["status"]=="Scheduled" and result["date"]=="2026-12-02"
    assert result["completion_forms"] and store.get_job(rows[0]["id"])["status"]=="Dispatch"


def test_distinct_move_preserves_existing_crew_and_slot(alex):
    c,store,rows=alex
    message(c,"Get the Alexandria ticket at 4040 Town Center Dr")
    assert rows[3]["job_number"] in c.send("third one")
    proposal,_=message(c,"move it to tomorrow")
    assert "Richard Ebert" in proposal["answer"] and "10:30" in proposal["answer"]
    assert "Saved 1" in c.send("yes")
    actual=primary_visit(store.get_job(rows[3]["id"]))
    assert [actual[k] for k in ("date","order","time","employee_ids")]==["2026-12-02","2","10:30",["rich"]]


def test_calendar_and_bin_agree_including_return_visits_and_leads(alex):
    c,store,rows=alex
    store.save_visit(rows[1]["id"],"return",dict(date="2026-12-07",employee_ids=["rich"],order="1",time=""),None,"office")
    def ids(day):
        return [(j["id"],j["visit_id"]) for j in calendar_days(c.r).get(day,[])]
    assert [r["id"] for r in rows if (r["id"],"primary") in ids("2026-12-04")]==[rows[3]["id"]]
    assert (rows[1]["id"],"return") in ids("2026-12-07")
    assert {r["id"] for r in queue.queue_items(c.r)}.issuperset(r["id"] for r in rows[:3])
    reply=c.send("Get the Alexandria sales lead at 4210 Town Center Dr")
    assert "New glass survey" in reply and "Sales lead" in reply
    reply=c.send("Schedule it tomorrow with Alfredo")
    assert "Open stop order" in reply and "Alfredo" in reply,reply
    assert "Saved 1" in c.send("yes")
    assert (rows[2]["id"],"primary") in ids("2026-12-02")
    assert rows[2]["id"] not in [r["id"] for r in queue.queue_items(c.r)]
    assert store.get_job(rows[2]["id"])["kind"]=="sales_lead"


def test_wrong_address_stale_choice_and_permission(alex):
    c,store,rows=alex
    assert "couldn’t find" in c.send("Find the Alexandria job at 5050 Town Center Dr")
    c.send("Alexandria at 4040 Town Center Dr")
    store.update_job(rows[0]["id"],dict(description="Changed scope"))
    reply=c.send("first one")
    assert "changed" in reply and not primary_visit(store.get_job(rows[0]["id"]))["employee_ids"],reply
    c.send("cancel")
    c.r.state.auth_role="tech"
    result=c.send("Get the Alexandria job at 4040 Town Center Drive")
    assert "office access" in result.lower() and "South entrance" not in result


def test_route_order_never_partially_updates_or_moves_another_crew(alex):
    from fastapi import HTTPException
    from app.routers.pds_scheduling import RouteOrder, route_order
    c,store,rows=alex
    for n,job in enumerate(rows[:3],1):
        store.update_job(job["id"],dict(status="Scheduled",assigned_employee_ids=["rich"] if n!=3 else ["alfredo"],
                                        assignment_tentative=False,published_visit_time=f"0{n+6}:00",published_stop_order=str(n)))
    command=RouteOrder(day="2026-12-04",origin=(rows[1]["id"],"primary"),destination=(rows[0]["id"],"primary"))
    result=route_order(command,c.r)
    assert result["stops"][0]["number"]==rows[1]["job_number"]
    assert primary_visit(store.get_job(rows[0]["id"]))["order"]=="1"
    with pytest.raises(HTTPException):
        route_order(command.model_copy(update={"destination":(rows[2]["id"],"primary")}),c.r)
    store.update_job(rows[0]["id"],{"crew_note":"New door code in office"})
    with pytest.raises(HTTPException):
        route_order(command.model_copy(update={"approval":result["digest"]}),c.r)
    approved=command.model_copy(update={"approval":route_order(command,c.r)["digest"]})
    assert route_order(approved,c.r)["saved"]
    actual=primary_visit(store.get_job(rows[1]["id"]))
    assert (actual["order"],actual["time"],actual["employee_ids"])==("1","08:00",["rich"])
    assert primary_visit(store.get_job(rows[2]["id"]))["order"]=="3"
    c.r.state.auth_role="tech"
    with pytest.raises(HTTPException):
        route_order(command,c.r)


def test_linked_workspaces_respect_role_and_request(office):
    from fastapi import HTTPException
    from app.services.moses_workspaces import requested, spec, VIEWS
    from app.routers.doorks_assistant import chat_workspace
    req,*_=office
    assert "job-log" in VIEWS and requested("open the job log","office")["workspace_card"]["key"]=="job-log"
    assert requested("Show me the parts list in chat","office")["workspace_card"]["key"]=="parts"
    assert requested("Open the invoices for the customer at 4040 Town Center Drive","office") is None
    with pytest.raises(HTTPException):
        spec("quickbooks","office")
    req.session["active_platform"]="sdc"
    with pytest.raises(HTTPException):
        chat_workspace("invoices",req)


def test_non_visit_dates_and_canceled_tickets_do_not_appear_on_schedule(alex):
    c,store,rows=alex
    for row,status in zip(rows[:2],["Quote","Cancelled"]):
        store.update_job(row["id"],{"status":status})
    keys={j["id"] for j in calendar_days(c.r).get("2026-12-04",[])}
    assert not {r["id"] for r in rows[:2]} & keys
