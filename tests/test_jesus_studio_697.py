import io
from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi import HTTPException
from PIL import Image
import pytest

from app.routers.doorks_assistant import Message, _reviewed_chat, saved_chat
from app.services import assistant_coaching as coaching, assistant_teaching as teaching
from app.services import jesus_studio as studio, jesus_terminal as term, jesus_vision as vision
from app.services.assistant_playbook import retrieve


@pytest.fixture
def req(tmp_path,monkeypatch):
    monkeypatch.setenv("DOORKS_ASSISTANT_OWNER_ID","owner")
    req=SimpleNamespace(session={"active_platform":"sdc"},state=SimpleNamespace(auth_user={"id":"owner"},auth_role="office_admin"),
                        app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path)))
    req.scope={"type":"http","app":req.app}
    return req


def test_natural_project_disambiguation_and_pinned_target(req,monkeypatch):
    monkeypatch.setenv("JESUS_CLIENT_REPOSITORIES",'{"shop":"owner/shop"}')
    def send(text,turn):
        req.state=SimpleNamespace(auth_user={"id":"owner"},auth_role="office_admin")
        return saved_chat(Message(message=text,saved_thread="a"*32,saved_turn=turn*32),req)
    pick=send("Build a dashboard for a new client","a")
    assert pick["choose_project"]
    proposed=send("shop","b")
    assert "owner/shop" in proposed["answer"] and "Start Codex review"==proposed["assistant_review"]["label"]
    calls=[]
    monkeypatch.setattr(teaching,"dispatch",lambda token,row:calls.append(row.copy()))
    monkeypatch.setenv("JESUS_GITHUB_ACTIONS_TOKEN","test")
    monkeypatch.setenv("JESUS_CLIENT_REPOSITORIES",'{"shop":"owner/other"}')
    with pytest.raises(HTTPException) as changed:
        send(proposed["assistant_review"]["approve"],"c")
    assert changed.value.status_code==409 and not calls
    monkeypatch.setenv("JESUS_CLIENT_REPOSITORIES",'{"shop":"owner/shop"}')
    send(proposed["assistant_review"]["approve"],"d")
    assert len(calls)==1 and calls[0]["repo"]=="owner/shop"


def test_staff_correction_is_a_signal_not_a_global_lesson(req):
    req.session["active_platform"]="pds"
    req.state.auth_role="tech"
    msg=Message(message="No, I meant the second job for Private Customer",task_context={"turn":"d"*32,"thread":"c"*32})
    coaching.observe(req,msg);coaching.observe(req,msg)
    path=req.app.state.data_dir/"assistant_teaching"/"feedback-pds.json"
    assert "Private Customer" not in path.read_text()
    assert not teaching.active_lessons(req,"pds") and coaching.suggestions(req)==[]
    req.session["active_platform"]="sdc";req.state.auth_role="office_admin"
    assert coaching.suggestions(req)[0]["count"]==1
    assert "Job selection" in _reviewed_chat(Message(message="What is Moses getting wrong?"),req)["answer"]


def test_open_work_read_and_natural_lasting_preference(req):
    req.app.state.calendar_store=SimpleNamespace(list_jobs=lambda:[{"kind":"dispatch","status":"Dispatch","job_number":"1226-01","customer":"Example"}])
    assert "1226-01" in _reviewed_chat(Message(message="Show me the PDS Open Work bin"),req)["answer"]
    req.session["active_platform"]="pds"
    proposed=_reviewed_chat(Message(message="Next time, group invoices by visit date."),req)
    assert not teaching.active_lessons(req,"pds")
    _reviewed_chat(Message(message=proposed["assistant_review"]["approve"]),req)
    assert teaching.active_lessons(req,"pds")==["Next time, group invoices by visit date."]


@pytest.mark.parametrize(("platform","prompt","topic"),[
    ("pds","How do I identify a parallel arm closer?","Door closer"),
    ("pds","What should I record for a Herculite glass door?","Glass and storefront"),
    ("pds","Help me document a multi-trip invoice","Estimates and completed"),
    ("pds","What should I collect for an ADA review?","Accessible entrance"),
    ("sdc","I want to build a personalized client app","Design a client"),
    ("sdc","Check my Twilio integration","Connect provider"),
])
def test_guide_retrieval(platform,prompt,topic):
    assert retrieve(platform,prompt)[0]["topic"].startswith(topic)


def test_release_requires_owner_current_sha_and_passing_tests(req,monkeypatch):
    sha="a"*40
    pr=dict(state="open",base={"ref":"main"},head={"repo":{"full_name":teaching.REPO},"sha":sha,"ref":"jesus/review-22-1"},draft=False,mergeable_state="clean")
    calls=[];runs=[]
    def fake(repo,path,**args):
        calls.append((path,args))
        if args.get("method")=="PUT":return {"merged":True,"sha":"new"}
        if "/runs?" in path:return {"workflow_runs":runs}
        return pr
    monkeypatch.setattr(term,"github",fake)
    for revision in ("b"*40,sha):
        with pytest.raises(HTTPException):
            term.run(req,"doorks","release 42 "+revision)
    assert all(args.get("method")!="PUT" for _,args in calls)
    runs.append({"display_title":"Jesus tests "+sha,"conclusion":"success"})
    assert "confirmed merge" in term.run(req,"doorks","release 42 "+sha)
    assert calls[-1][1]["payload"]=={"sha":sha}
    req.session["active_platform"]="pds"
    with pytest.raises(HTTPException):
        term.run(req,"doorks","git log")


def test_image_payload_decodes_and_model_receipt_is_required(req,monkeypatch):
    out=io.BytesIO();Image.new("RGB",(30,30),"red").save(out,"PNG")
    with pytest.raises(HTTPException):
        vision.inspect(req,b"not a picture","Read this")
    monkeypatch.setenv("OPENAI_API_KEY","qa")
    response=MagicMock()
    response.json.return_value={"output":[{"content":[{"type":"output_text","text":"Red square."}]}]}
    post=MagicMock(return_value=response);monkeypatch.setattr(vision.httpx,"post",post)
    assert vision.inspect(req,out.getvalue(),"What shape?")=="Red square."
    payload=post.call_args.kwargs["json"]
    assert payload["input"][0]["content"][1]["image_url"].startswith("data:image/png;base64,") and not payload["store"]
    response.json.return_value={"output":[]}
    with pytest.raises(HTTPException):
        vision.inspect(req,out.getvalue(),"Read this")


def test_provider_checks_require_owner(req,monkeypatch):
    monkeypatch.delenv("TWILIO_ACCOUNT_SID",raising=False)
    assert "unconfigured" in studio.receipt(req,"twilio")
    req.state.auth_user={"id":"staff"}
    with pytest.raises(HTTPException):
        studio.receipt(req,"twilio")


def test_conflicting_workspace_prompts_then_resumes_in_same_chat(req):
    def send(text,turn):
        req.state=SimpleNamespace(auth_user={"id":"owner"},auth_role="office_admin")
        return saved_chat(Message(message=text,saved_thread="f"*32,saved_turn=turn*32),req)
    first=send("Redesign the Atlas dashboard for Jesus. Not for Jesus.","1")
    card=first["clarification"]
    assert card["choices"]==["Jesus in SDC only","Moses in PDS only","Both assistants"]
    assert not teaching.rows(teaching.location(req,"sdc"))
    continued=send("Answer "+card["id"]+" option 1","2")
    assert "Jesus in SDC only" in continued["answer"] and "Target:" in continued["answer"]
    assert len(teaching.rows(teaching.location(req,"sdc")))==1
    with pytest.raises(HTTPException):
        send("Answer "+card["id"]+" option 2","3")


def test_pds_ambiguous_day_and_cancel_preserve_schedule(req):
    req.session["active_platform"]="pds";req.state.auth_role="lead"
    ctx={"thread":"4"*32,"turn":"6"*32}
    result=_reviewed_chat(Message(message="Schedule the crew Monday, wait not Monday.",task_context=ctx),req)
    assert result["clarification"]["choices"][0]=="Monday"
    ctx["turn"]="7"*32
    assert "left the schedule" in _reviewed_chat(Message(message="Keep it unscheduled",task_context=ctx),req)["answer"]


@pytest.mark.parametrize("brief,kind",[("Generate an image of a walnut storefront","image"),("Draft a paused Meta campaign: Atlas summer demo","campaign")])
def test_marketing_review_only_one_submission(req,monkeypatch,brief,kind):
    from app.services import jesus_marketing as m
    monkeypatch.setenv("JESUS_META_AD_ACCOUNT","123");monkeypatch.setenv("JESUS_META_GRAPH_VERSION","v27.0")
    monkeypatch.setenv("JESUS_META_TOKEN","qa");monkeypatch.setenv("HF_KEY","fake")
    result=MagicMock();result.json.return_value={"request_id":"job123","id":"435"}
    post=MagicMock(return_value=result);monkeypatch.setattr(m.httpx,"post",post)
    preview=_reviewed_chat(Message(message=brief),req)
    assert not post.called
    cmd=preview["assistant_review"]["approve"]
    m.marketing(req,cmd);m.marketing(req,cmd)
    assert post.call_count==1
    body=post.call_args.kwargs["json"]
    assert body.get("status")=="PAUSED" if kind=="campaign" else body["batch_size"]==1


def test_opt_in_one_approval_release(req,monkeypatch):
    calls=[]
    monkeypatch.setenv("JESUS_GITHUB_ACTIONS_TOKEN","test")
    monkeypatch.setattr(teaching,"dispatch",lambda t,row:calls.append(dict(row)))
    draft=_reviewed_chat(Message(message="Fix the Atlas dashboard"),req)
    assert "release" not in draft["assistant_review"]
    key=draft["assistant_review"]["approve"].split()[-1]
    with pytest.raises(HTTPException):
        teaching.handle(req,"approve build and release "+key)
    monkeypatch.setenv("JESUS_AUTO_RELEASE_PROJECTS","doorks")
    proposed=_reviewed_chat(Message(message="Fix the Atlas dashboard"),req)
    teaching.handle(req,proposed["assistant_review"]["release"])
    teaching.handle(req,proposed["assistant_review"]["release"])
    assert len(calls)==1 and calls[0]["release_after_tests"]


def test_local_image_transcription_reads_a_real_job_folder(req,monkeypatch):
    import shutil
    from PIL import ImageDraw,ImageFont
    if not shutil.which("tesseract"):
        pytest.skip("local OCR is optional")
    monkeypatch.delenv("OPENAI_API_KEY",raising=False)
    image=Image.new("RGB",(660,120),"white")
    ImageDraw.Draw(image).text((18,20),"JOB 1226-24",font=ImageFont.load_default(size=64),fill="black")
    out=io.BytesIO();image.save(out,format="PNG")
    text=vision.inspect(req,out.getvalue(),"Read this job number.")
    assert "1226-24" in text and "local OCR" in text



def test_repeat_confirmed_workspace_choices_rank_future_questions(req):
    from app.services.assistant_clarify import preference_path,remember_preference,preferred_order
    path=preference_path(req.app.state.data_dir,"sdc","owner")
    choices=["Jesus in SDC only","Moses in PDS only","Both assistants"]
    remember_preference(path,"workspace",choices[1],"one")
    remember_preference(path,"workspace",choices[1],"one")
    assert preferred_order(path,"workspace",choices)==choices
    remember_preference(path,"workspace",choices[1],"two")
    assert preferred_order(path,"workspace",choices)[0]==choices[1]
    assert preferred_order(preference_path(req.app.state.data_dir,"sdc","other"),"workspace",choices)==choices
