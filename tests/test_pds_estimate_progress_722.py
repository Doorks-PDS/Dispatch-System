"""Exercise multiple estimates through accepted email receipts and editable scope counts."""
import pytest
from fastapi import HTTPException
from app.routers.documents import EstimateTabs, read_estimate_tabs, save_estimate_tabs
from app.services.pds_estimate_progress import progress
from app.services import moses_pds_document_email as mail
from test_pds_document_followup_721 import setup_dispatch, send


def scenario(tmp_path, monkeypatch, status):
    req, store, job_id, first=setup_dispatch(tmp_path, monkeypatch, "estimate")
    store.update_job(job_id, {"status":status})
    docs=[]
    registry=req.app.state.documents_store
    registry.list_indexed_documents=lambda:list(docs)
    registry.list_documents=lambda:list(docs)
    rows=[{"id":f"estimate-slot-00{i}", "text":name} for i,name in enumerate(["Bar","Lobby","Patio"],1)]
    save_estimate_tabs(job_id,EstimateTabs(revision=0,tracked=True,rows=rows),req)
    for i, row in enumerate(rows):
        number=f"RE{80+i:05}"
        doc=dict(first,number=number,filename=number+".pdf",save_key=row["id"],created_at=store.get_job(job_id)["updated_at"])
        (registry.dir/doc["filename"]).write_bytes(b"%PDF-1.6\nexample "+number.encode())
        docs.append(doc)
    return req,store,job_id,rows,docs


def test_only_the_last_distinct_accepted_estimate_advances(tmp_path,monkeypatch):
    req,store,job_id,rows,docs=scenario(tmp_path,monkeypatch,"Quote")
    assert progress(req,job_id)["saved"]==3 and progress(req,job_id)["sent"]==0
    send(req,"estimate",docs[1])
    assert store.get_job(job_id)["status"]=="Quote"
    proposal=mail.propose(req,"estimate",docs[0]["number"],{"to":"office@example.test","cc":""})["proposal"]
    assert progress(req,job_id)["sent"]==1
    assert mail.decide(req,proposal["id"],True)["job_status"]=="Quote"
    assert send(req,"estimate",docs[2])["job_status"]=="Quote Sent"
    assert progress(req,job_id)["sent"]==3
    # Recorded resends and unrelated documents can never increase a slot count.
    receipts=mail._load(mail._file(req))
    assert progress(req,job_id,deliveries=receipts+receipts)["sent"]==3


def test_reducing_the_count_preserves_all_drafts_and_history(tmp_path,monkeypatch):
    req,store,job_id,rows,docs=scenario(tmp_path,monkeypatch,"Quote")
    send(req,"estimate",docs[0])
    for row in rows[1:]:row["included"]=False
    result=save_estimate_tabs(job_id,EstimateTabs(revision=1,rows=rows),req)
    assert result["progress"]["sent"]==result["progress"]["required"]==1
    assert store.get_job(job_id)["status"]=="Quote Sent"
    assert len(read_estimate_tabs(job_id,req)["rows"])==3
    rows[1]["included"]=True
    result=save_estimate_tabs(job_id,EstimateTabs(revision=2,rows=rows),req)
    assert result["progress"]["sent"]==1 and result["progress"]["required"]==2
    assert store.get_job(job_id)["status"]=="Quote"
    with pytest.raises(HTTPException) as stale:
        save_estimate_tabs(job_id,EstimateTabs(revision=1,rows=rows),req)
    assert stale.value.status_code==409


def test_combined_job_offers_invoice_only_after_final_estimate(tmp_path,monkeypatch):
    req,store,job_id,_,docs=scenario(tmp_path,monkeypatch,"Complete/Quote")
    from datetime import datetime,timezone
    for doc in docs:doc["created_at"]=datetime.now(timezone.utc).isoformat()
    for doc in docs[:2]:
        result=send(req,"estimate",doc)
        assert "followup_offer" not in result and result["job_status"]=="Complete/Quote"
    result=send(req,"estimate",docs[-1])
    assert result["followup_offer"]["kind"]=="estimate"


def test_moses_uses_existing_blank_slots_without_increasing_the_office_count(tmp_path,monkeypatch):
    from app.services.pds_estimate_progress import register_reviews
    req,store,job_id,doc=setup_dispatch(tmp_path,monkeypatch,"estimate")
    req.app.state.documents_store.list_indexed_documents=lambda:[]
    rows=[{"id":"blank-estimate-001"},{"id":"blank-estimate-002"}]
    save_estimate_tabs(job_id,EstimateTabs(revision=0,tracked=True,rows=rows),req)
    reviews=[dict(id="review-estimate-001",scope_title="Bar"),dict(id="review-estimate-002",scope_title="Patio")]
    register_reviews(req,job_id,reviews)
    register_reviews(req,job_id,reviews)
    plan=read_estimate_tabs(job_id,req)
    assert plan["progress"]["required"]==2
    assert [r["id"] for r in plan["rows"]]==[r["id"] for r in rows]
    assert [r["review_id"] for r in plan["rows"]]==[r["id"] for r in reviews]


def test_one_document_number_cannot_satisfy_two_slots(tmp_path, monkeypatch):
    req, store, job_id, rows, docs = scenario(tmp_path, monkeypatch, "Quote")
    send(req, "estimate", docs[0])
    docs[1]["number"] = docs[0]["number"]
    send(req, "estimate", docs[2])
    state = progress(req, job_id)
    assert (state["required"], state["saved"], state["sent"]) == (3, 2, 2)
    assert store.get_job(job_id)["status"] == "Quote"
