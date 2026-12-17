"""Exercise the dispatch board, editable request, and Desktop Item List workflows."""
import json
from pathlib import Path

import pytest
from fastapi import HTTPException
from app.routers import pds_personal_paperwork as work
from app.services import moses_personal_time as leave, pds_conversation_tasks as tasks, moses_work_list
from app.services.pds_visit_slot import primary_visit
from test_dispatch_desk_691 import office, dispatch, ctx
from test_moses_dispatch_board_637 import setup_day
from test_pds_desktop_matching_639 import BASE, client, ready, begin, close, accept, response, element, send
from test_pds_desktop_posting_640 import setup_post, poll, respond
from test_pds_desktop_masters_650 import checks


def test_ten_technicians_one_dictation(office, monkeypatch):
    c, store, _, _, sent = setup_day(office, monkeypatch)
    rows = c.r.app.state.employees_store.list()
    pairs = [("Richard Ebert", "Alfredo Lemus"), ("Caleb Lopez", "Erick Garcia"),
             ("Steven Carpenter", "Aurelio Valdez"), ("Drew Watson", "Morgan Field"),
             ("Taylor West", "Jordan East")]
    for name in ("Morgan Field", "Taylor West", "Jordan East"):
        rows.append(dict(id=name.split()[0].lower(), name=name, role="tech"))
    ids = {r["name"]:r["id"] for r in rows}
    commands, expected = [], []
    for i, (first, second) in enumerate(pairs):
        numbers = []
        for order in range(1,3):
            ticket = store.create_job(dict(customer=f"Fixture Site {i} {order}", kind="dispatch", date="2026-12-02",
                                           job_number=f"1226-{i*2+order+40}"))
            numbers.append(ticket["job_number"])
            expected.append((ticket["id"], [ids[first], ids[second]], str(order), i))
        commands.append(f"{first} and {second} are working together their first stop is #{numbers[0]} "
                        f"their note is use entrance {i+1} and then their second stop is #{numbers[1]}")
    answer = c.send("Let's build the schedule for tomorrow, " + " next crew ".join(commands))
    assert "10 visits · 10 technicians" in answer, answer
    assert all(not primary_visit(store.get_job(job))["employee_ids"] for job, *_ in expected)
    assert "Saved 10" in c.send("yes")
    for job, crew, order, i in expected:
        visit = primary_visit(store.get_job(job))
        assert visit["employee_ids"] == crew and visit["order"] == order
        assert visit.get("crew_note","") == (f"use entrance {i+1}" if order=="1" else "")
    assert not sent


def test_independent_followup():
    steps=moses_work_list.split("Set the schedule for tomorrow. First job for Richard is Irvine and once we're done with the board show which jobs need supplier quotes",tasks.intent)
    assert [k for k,_ in steps] == ["dispatch_board","supplier_quotes"]


def test_document_assignment_and_stale_status(office):
    req, job, _ = office
    store = req.app.state.calendar_store
    from test_pds_document_followup_721 import accept_handoff
    accept_handoff(store, job["id"], "invoice")
    command = work.DocumentWorkChange(kind="estimate", previous_owner="", previous_status="Quote", employee_id="alfredo")
    with pytest.raises(HTTPException) as error:
        work.change_document_work(job["id"], command, req)
    assert error.value.status_code == 422
    command = command.model_copy(update={"employee_id":"j"})
    assert work.change_document_work(job["id"], command, req)["ok"]
    current = store.get_job(job["id"])
    assert dict(work.document_work(current)) == {"estimate":"Jason Office"}
    with pytest.raises(HTTPException) as error:
        work.change_document_work(job["id"], command, req)
    assert error.value.status_code == 409
    status = work.DocumentWorkChange(kind="estimate", previous_owner="Jason Office", previous_status="Quote",status="Done")
    work.change_document_work(job["id"], status, req)
    assert not dict(work.document_work(store.get_job(job["id"])))
    req.state.auth_role="tech"
    with pytest.raises(HTTPException) as error:work.change_document_work(job["id"], command, req)
    assert error.value.status_code==403


def test_leave_draft(office):
    req, _, _ = office
    result = work.time_off_draft(work.LeaveDictation(text="Alfredo needs December 7 through December 9, use eight hours of PTO because family is visiting"),req)
    assert result["fields"]==dict(employee="Alfredo Lemus",start="2026-12-07",end="2026-12-09",use_pto=True,pto_hours=8,notes="family is visiting")
    req.state.auth_role="tech"
    result=work.time_off_draft(work.LeaveDictation(text="Tomorrow, don't use PTO"),req)
    assert result["fields"]["employee"]==req.state.auth_user["name"] and result["fields"]["use_pto"] is False
    assert not req.app.state.timeoff_store.list_items()
    assert "start" not in leave.leave_form_fields("December 7 and December 10",[])["fields"]


def read_empty_items(client, auth):
    assert client.post(BASE+"/items/read", json={"confirm":True}).is_success
    ticket,_=begin(client,auth)
    assert accept(client,ticket,response(send(client,ticket),iteratorRemainingCount="0",statusSeverity="Info"))=="100"
    close(client,ticket)


def complete_master(client, auth, entity, name):
    ticket, progress=begin(client,auth)
    assert progress=="90"
    assert respond(client,ticket,checks(poll(client,ticket)))=="80"
    add,=poll(client,ticket)
    assert add.tag==entity+"AddRq" and add[0].findtext("Name")==name
    rs=response(add,statusSeverity="Info")
    element(rs,entity+"Ret",dict(Name=name,ListID="new-item",IsActive="true"))
    assert accept(client,ticket,rs)=="100" and accept(client,ticket,rs)=="100"
    close(client,ticket)


@pytest.mark.parametrize("kind,flavor,entity",[("invoice","service","ItemService"),("supplier_po","part","ItemNonInventory"),("invoice","quote","ItemNonInventory")])
def test_document_line_creates_correct_item(client,ready,kind,flavor,entity):
    auth,_,url,_=setup_post(client,ready,kind)
    read_empty_items(client,auth)
    review=client.get(url).json()
    data=dict(token=review["token"],item_run=review["item_catalog"]["run"],index=0,item_type=flavor,
              name="Test Item",income_account="Sales",expense_account="COGS",confirm=True)
    assert client.post(url+"/create-item",json=data,headers={"office-role":"office"}).status_code==403
    assert client.post(url+"/create-item",json=dict(data,token="f"*64)).status_code==409
    for _ in range(2):
        queued=client.post(url+"/create-item",json=data)
        assert queued.json()=={"status":"queued"},queued.text
    complete_master(client,auth,entity,data["name"])
    assert client.get(url).json()["lines"][0]["match"]["id"]=="new-item"


def test_priced_supplier_quote_stays_quote(client,ready,tmp_path):
    from test_pds_desktop_matching_639 import catalog
    auth,_=ready
    catalog(client,auth)
    read_empty_items(client,auth)
    folder=Path(client.app.state.data_dir)/"pds_supplier_quotes"
    folder.mkdir(exist_ok=True)
    quote=dict(id="q17",supplier_name="Fixture",supplier_quote_number="X17",supplier_cost=55,
               description="Special order closer",status="quote_received")
    file=folder/"requests.json"
    file.write_text(json.dumps([quote,dict(quote,id="draft",status="draft")]))
    items=client.get(BASE+"/masters",params=dict(kind="parts",term="Quote X17")).json()["items"]
    row,=items
    assert row["id"]=="rfq-q17" and row["item_type"]=="quote"
    payload=dict(kind="parts",local=row["id"],name="QB fixture special",revision=row["revision"],confirm=True,
                 income_account="Sales",expense_account="COGS")
    assert client.post(BASE+"/masters",json=dict(payload,inventory=True,asset_account="Stock")).status_code==422
    result=client.post(BASE+"/masters",json=payload)
    assert result.json()=={"status":"queued"},result.text
    complete_master(client,auth,"ItemNonInventory",payload["name"])
    assert json.loads(file.read_text())[0]==quote
    assert client.get(BASE+"/masters",params=dict(kind="parts",term="Quote X17")).json()["items"][0]["status"]=="linked"
    from test_pds_desktop_matching_639 import prepare, link
    po_file=Path(client.app.state.data_dir)/"pds_purchase_orders"/"records.json"
    rows=json.loads(po_file.read_text())
    rows[0]["line_items"]=json.dumps([dict(item="Fixture Quote X17",quantity=1,rate=490)])
    po_file.write_text(json.dumps(rows))
    number=prepare(client,"supplier_po")
    link(client,"suppliers","s1")
    line=client.get(BASE+"/posting/supplier_po/"+number).json()["lines"][0]
    assert line["source_type"]=="quote" and line["match"]["name"]=="QB fixture special"
