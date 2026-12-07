import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from app.services import jesus_files as files, jesus_reels as reels
from app.services import assistant_teaching as teaching, assistant_coaching as coaching
from app.routers.doorks_assistant import Message
from test_jesus_studio_697 import req


def test_file_revision_and_review(req):
    first=files.save(req,"doorks","src/calendar.js","first","")["revision"]
    message=Message(message=f"Review project file doorks {first} src/calendar.js")
    review=coaching.conversational(req,message)
    assert "first" in review["answer"]
    files.save(req,"doorks","src/calendar.js","second",first)
    assert teaching.rows(teaching.location(req,"sdc"))[0]["draft"]["content"]=="first"
    for fn in [lambda:files.save(req,"doorks","src/calendar.js","lost",first),
               lambda:coaching.conversational(req,message)]:
        with pytest.raises(HTTPException) as err: fn()
        assert err.value.status_code==409
    assert files.files(req,"doorks")=={"files":["src/calendar.js"]}


@pytest.mark.parametrize("role",["tech","lead","hybrid","office","office_admin"])
def test_pds_boundaries(req,role):
    req.state.auth_role=role
    req.session["active_platform"]="pds"
    with pytest.raises(HTTPException): files.files(req,"doorks")
    msg=Message(message="Show improvement bin")
    if role=="office_admin":
        assert "No PDS" in coaching.conversational(req,msg)["answer"]
    else:
        with pytest.raises(HTTPException): coaching.conversational(req,msg)


@pytest.mark.parametrize("name",["../file",".env","/secrets","a//b"])
def test_invalid_path(req,name):
    with pytest.raises(HTTPException): files.save(req,"doorks",name,"","")


def form(req,fields,values):
    thread,turn="a"*32,"b"*32
    folder=reels.root(req)
    folder.mkdir(parents=True,exist_ok=True)
    (folder/(thread+".json")).write_text(json.dumps({"turns":[{"id":turn,"studio_form":{"fields":fields,"values":values}}]}))
    req.state.jesus_thread=thread
    return thread,turn


def test_reel_render(req):
    t,u=form(req,reels.PLANNER,["Atlas","Dispatchers","Open the work order","Review the crew","See the schedule","Link in bio"])
    path=reels.preview(req,t,u)
    assert b"ftyp" in path.read_bytes()[:32] and path.stat().st_size>1000
    assert reels.preview(req,t,u)==path


def test_reel_schedule(req,monkeypatch):
    t,u=form(req,reels.PUBLISH,["atlas","Instagram","https://example.com/mock.mp4","Caption","2099-06-01 07:00"])
    monkeypatch.setenv("JESUS_METRICOOL_USER_ID","123")
    monkeypatch.setenv("JESUS_METRICOOL_BRANDS",'{"atlas":"45"}')
    monkeypatch.setenv("JESUS_METRICOOL_TOKEN","mock")
    send=Mock(return_value=SimpleNamespace(raise_for_status=lambda:None,json=lambda:{"data":{"id":887}}))
    monkeypatch.setattr(reels.httpx,"post",send)
    with pytest.raises(HTTPException): reels.publish(req,f"Schedule reel {t} {u}")
    assert "brand 45" in reels.publish(req,f"Review reel {t} {u}")
    assert "accepted" in reels.publish(req,req.state.assistant_review["approve"])
    assert "accepted" in reels.publish(req,f"Schedule reel {t} {u}")
    assert send.call_count==1 and send.call_args.kwargs["json"]["autoPublish"]


def test_experiment_to_review(req):
    from app.services.jesus_forms import EXPERIMENT
    t,u=form(req,EXPERIMENT,["Can a crew be moved together?","Two edits","Keep the crew pair","Move both together","Synthetic fixture retained both names"])
    result=coaching.conversational(req,Message(message=f"Review experiment {t} {u}"))
    assert "Synthetic fixture" in result["answer"] and req.state.assistant_review["label"]=="Start Codex review"


def test_setup_guide_hides_secret(req,monkeypatch):
    monkeypatch.setenv("JESUS_METRICOOL_TOKEN","never-render-this-token")
    answer=coaching.conversational(req,Message(message="Help me connect Metricool"))["answer"]
    assert "never-render-this-token" not in answer and "ATLAS_METRICOOL_TOKEN · present" in answer and "blogId" in answer


def test_notebook_can_record_result_later(req):
    from app.services.jesus_forms import EXPERIMENT, complete
    initial=["Crew selection","Two turns","Keep crew together","Synthetic test",""]
    t,u=form(req,EXPERIMENT,initial)
    completed=initial[:-1]+["Both technicians retained"]
    assert complete(req,t,u,completed,initial)["studio_form"]["values"]==completed
    with pytest.raises(HTTPException):
        complete(req,t,u,initial[:-1]+["Stale edit"],initial)
