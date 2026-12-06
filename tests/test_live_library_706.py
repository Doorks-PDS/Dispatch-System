import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from fastapi import HTTPException
from app.routers import auth, doorks_assistant as router
from app.services import assistant_center as center, assistant_shortcuts as shortcuts, technical_bins as bins


def req(tmp,ws="pds",role="tech",uid="sample"):
    return NS(app=NS(state=NS(data_dir=tmp)),session={"active_platform":ws},
              state=NS(auth_user={"id":uid,"role":role},auth_role=role),client=NS(host="127.0.0.1"))


def catalog(tmp,parts):
    f=tmp/"parts_catalog.json";f.write_text(json.dumps({"items":parts}))


def test_live_parts_and_manuals_scoped_and_fresh(tmp_path):
    part=dict(id="demo",part_number="Q706-X",manufacturer="Sample Manufacturer",category="Door closers",description="Fixture closer")
    r=req(tmp_path);catalog(tmp_path,[part])
    row=bins.browse(r,q="Q706-X",kind="Catalog item")["items"][0]
    assert any(x["kind"]=="Parts list" for x in bins.browse(r,row["id"])["items"])
    assert bins.browse(r,q="IXIO",kind="Product")["total"]>0
    assert bins.browse(r,q="Schlage",kind="Document")["total"]>0
    assert bins.lookup(r,"Can you identify Q706-X?")["technical_bins"]
    assert "exact" in bins.lookup(r,"Where is the unknown Q706-Y closer?")["answer"]
    assert not bins.browse(req(tmp_path,"sdc","office_admin"),q="Q706-X",kind="Catalog item")["items"]
    catalog(tmp_path,[dict(part,category="Changed list")])
    assert any(x["title"]=="Changed list" for x in bins.browse(r,row["id"])["items"])
    catalog(tmp_path,[dict(part,catalog_archived=True)])
    with pytest.raises(HTTPException) as gone:bins.browse(r,row["id"])
    assert gone.value.status_code==404


def test_discoveries_lead_to_review_once(tmp_path):
    r=req(tmp_path,role="office_admin")
    catalog(tmp_path,[]);center.browse(r,"pds")
    catalog(tmp_path,[dict(id="id",manufacturer="QA",part_number="QA706",description="Test fixture",category="Hardware")])
    new=[x for x in center.browse(r,"pds")["pending"] if x["source"].startswith("Technical bin ")]
    assert len(new)==1
    saved=center.decide(r,"pds",new[0]["id"],True,center.Note(path=new[0]["path"],title="Fit observed",guidance="Check the revision"))
    assert center.browse(r,"pds",saved["bin"])["notes"][0]["technical_node"]==new[0]["source"].split()[-1]
    assert not [x for x in center.browse(r,"pds")["pending"] if x["source"].startswith("Technical bin ")]


def test_personal_teaching_and_followup(tmp_path,monkeypatch):
    r=req(tmp_path);msg=lambda t,h=[]:router.Message(message=t,history=h)
    assert "saved" in shortcuts.handle(r,msg("When I type estimate, Proposal Includes - {notes}"))["answer"]
    out=shortcuts.handle(r,msg("estimate\nReplace one arm."));assert out["answer"]=="Proposal Includes - Replace one arm."
    first=shortcuts.handle(r,msg("estimate"))["answer"]
    history=[dict(role="user",content="estimate"),dict(role="assistant",content=first)]
    assert shortcuts.handle(r,msg("Replace one arm.",history))["answer"].endswith("Replace one arm.")
    assert shortcuts.handle(req(tmp_path,uid="someone"),msg("estimate")) is None
    assert shortcuts.handle(req(tmp_path,"sdc","office_admin"),msg("estimate")) is None
    item=router.list_personal_shortcuts(r)["items"][0]
    with pytest.raises(HTTPException):shortcuts.save(r,shortcuts.Shortcut(trigger="estimate",instructions="Overwrite"))
    shortcuts.remove(r,item["trigger"],item["revision"])
    assert shortcuts.handle(r,msg("estimate")) is None


def test_reset_inbox_is_private_and_deduplicated(tmp_path):
    r=req(tmp_path)
    r.app.state.users_store=NS(get_by_username=lambda u: dict(id="abc",active=True) if u=="known" else None)
    def ask(name):return auth.notify_password_help(auth.ResetNotification(username=name),r)
    assert ask("known")==ask("unknown")==ask("known")
    with pytest.raises(HTTPException):auth.password_help_queue(r)
    r.state.auth_role="office_admin"
    assert [item["user_id"] for item in auth.password_help_queue(r)["items"]]==["abc"]
    from app.services import password_reset_requests as resets
    resets.resolve(r,"abc");assert not auth.password_help_queue(r)["items"]


def test_taught_format_uses_example_and_current_notes_only(tmp_path,monkeypatch):
    r=req(tmp_path,"sdc","office_admin")
    monkeypatch.setenv("OPENAI_API_KEY","fixture")
    lesson=shortcuts.save(r,shortcuts.Shortcut(trigger="field brief",instructions="Give the site, then the next action.",
                                               example="Site A. Next action: confirm delivery."))
    calls=[]
    def model(url,**kwargs):
        calls.append(kwargs["json"])
        return NS(raise_for_status=lambda:None,json=lambda:{"output":[{"content":[{"type":"output_text","text":"West lobby. Next action: measure the arm."}]}]})
    monkeypatch.setattr(shortcuts.httpx,"post",model)
    msg=router.Message(message="field brief\nWest lobby; need to measure arm.")
    assert shortcuts.handle(r,msg)["answer"].startswith("West lobby")
    actual=json.loads(calls[0]["input"])
    assert actual["style_example"]==lesson["example"] and "West lobby" in actual["current_notes"]
    assert "tools" not in calls[0] and calls[0]["store"] is False
    edit=shortcuts.handle(r,router.Message(message="Change my field brief shortcut to Site notes — {notes}"))
    assert "Updated" in edit["answer"]
    assert shortcuts.handle(r,msg)["answer"].startswith("Site notes — West lobby")
