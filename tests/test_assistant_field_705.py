from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from fastapi import HTTPException
from app.services import assistant_routes, jesus_quick_files, jesus_files, pds_reference_watch as watch
from app.routers.pds_technical_library import staff_manual


def req(tmp_path, platform="pds", role="tech", uid="field"):
    return NS(session={"active_platform":platform}, state=NS(auth_user={"id":uid},auth_role=role),
              app=NS(state=NS(data_dir=tmp_path,pds_technical_seed=str(Path(__file__).resolve().parents[1]/"app/resources"))))


def test_code_uses_matched_pdf_page(tmp_path):
    r=req(tmp_path)
    answer=assistant_routes.answer(r,"pds","What does code b1 on a Stanley MC five twenty-one sliding door mean?")
    assert "encoder error" in answer and "#page=12" in answer
    assert "two characters" in assistant_routes.answer(r,"pds","What's the error code on my MC521?")
    assert "could not verify" in assistant_routes.answer(r,"pds","MC521 sliding door code Z9")
    assert assistant_routes.answer(r,"pds","Email the MC521 code b1 on the sliding door to Bill") is None


def test_directory_dedupe_due_and_failure(tmp_path):
    calls=[]
    def load(url):
        calls.append(url)
        return '<a href="/manual.pdf#page=1">Manual</a><a href="/manual.pdf">PDF</a><a href="https://unrelated.example/x.pdf">other</a>'
    first=watch.scan(tmp_path,100,load)
    assert len(calls)==8 and len(first["items"])==3
    assert watch.scan(tmp_path,101,load)==first and len(calls)==8
    retry=watch.scan(tmp_path,100+watch.WEEK,lambda _: "")
    assert retry["items"]==first["items"] and not retry["checked"]
    assert watch.search(tmp_path,"Command Access")["total"]==1


def test_private_file_workflow(tmp_path,monkeypatch):
    monkeypatch.delenv("DOORKS_ASSISTANT_OWNER_ID",raising=False)
    r=req(tmp_path,"sdc","office_admin")
    text='Build a printable form for Opening handoff with site, opening ID and technician'
    assert "drafts/" in jesus_quick_files.draft(r,text)
    jesus_quick_files.draft(r,text)
    files=jesus_files.files(r,"doorks")["files"]
    assert len(files)==1 and "opening ID" in jesus_files.files(r,"doorks",files[0])["content"]
    assert not jesus_files.files(req(tmp_path,"sdc","office_admin","other"),"doorks")["files"]
    with pytest.raises(HTTPException):
        jesus_files.files(req(tmp_path),"doorks")


def test_printed_guides_for_staff(tmp_path):
    for role in ("tech","lead","office","hybrid"):
        file=staff_manual(role,req(tmp_path))
        assert Path(file.path).read_bytes().startswith(b"%PDF-")
    with pytest.raises(HTTPException):
        staff_manual("tech",req(tmp_path,"sdc","office_admin"))
