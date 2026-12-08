from copy import deepcopy
import json

import pytest

from app.routers import documents
from test_pds_invoice_description_603 import http_client


@pytest.mark.parametrize("kind", ["invoice", "estimate"])
def test_selected_legacy_form_resolves_to_saved_notes(http_client, monkeypatch, kind):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    http_client.job["completion_forms"] = [
        {"id":"bay", "door_type":"Roll Up", "fieldNotes":
            "PM'd both shutters. We recommend replacing 2x guide rollers."},
        {"id":"elsewhere", "tech_notes":"Replaced the hinges.", "recommendations":"Repair the closer."},
    ]
    original = deepcopy(http_client.job)
    text = http_client.post("/documents/auto-description", json={
        "job_id":"job-1", "doc_type":kind, "completion_forms":[{"id":"bay"}]}).json()["description"]
    assert ("preventive maintenance" if kind=="invoice" else "we are proposing to replace 2x guide rollers.") in text.lower()
    assert ("guide rollers" if kind=="invoice" else "maintenance") not in text
    assert "hinges" not in text and "closer" not in text
    assert http_client.job == original


@pytest.mark.parametrize("kind", ["invoice", "estimate"])
@pytest.mark.parametrize("decision", ["YES", "NO", "outage"])
def test_unfamiliar_wording_requires_its_own_evidence(http_client, monkeypatch, kind, decision):
    monkeypatch.setenv("OPENAI_API_KEY","fixture")
    note = "Two turns on the torsion shaft." if kind=="invoice" else "New retainer at next visit."
    body = "Applied two turns to the torsion shaft." if kind=="invoice" else "Provide a new retainer at the next visit."
    replies = iter([json.dumps({"0":{"quote":note, "body":body}}),decision])
    def model(system, request):
        if decision == "outage":
            raise TimeoutError
        return next(replies)
    monkeypatch.setattr(documents, "call_openai_text", model)
    output = http_client.post("/documents/auto-description",json={
        "doc_type":kind, "completion_forms":[{"tech_notes":note,"door_type":"Roll Up"}]}).json()
    assert output["ai_used"] == (decision=="YES")
    if decision == "YES":
        assert body.lower() in output["description"].lower() and "\nDescription\n" not in output["description"]
    else:
        assert output["description"]=="" and output["office_review"]

@pytest.mark.parametrize("note", ["We wouldn't recommend replacing the motor.", "I don’t recommend replacing the motor.", "Reset the closer."])
def test_completed_or_discouraged_repairs_do_not_become_proposal_scope(note):
    assert documents.generate_description_from_data({"completion_forms":[{"tech_notes":note}]}) == ""


def test_dictation_invoices_work_and_proposes_only_future_repairs(http_client,monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY",raising=False)
    form={"door_location":"Loading entry","door_type":"Storefront Door",
          "tech_notes":"Called the office to check in. I was able to raise the door at the middle hinge. "
                       "I also tightened the loose fasteners. I was able to collect a gasket sample. "
                       "We recommend replacing 2x seals at the next visit.",
          "additional_recommendations":"Inspect the bottom track."}
    def generate(kind):
        return http_client.post("/documents/auto-description",json={
            "doc_type":kind, "status":"Parts on Order","completion_forms":[form]}).json()["description"]
    invoice, estimate=generate("invoice"),generate("estimate")
    assert invoice.startswith("Invoice Includes - Loading entry Storefront Door")
    assert all(action in invoice.lower() for action in ("raised the door","tightened the loose fasteners","collected a gasket sample"))
    assert all(term not in invoice for term in ("I was able", "Called the office","2x seals", "JOB COMPLETE"))
    assert estimate.startswith("Proposal Includes - Loading entry Storefront Door")
    assert "We are proposing to inspect the bottom track." in estimate and "Replace 2x seals" in estimate
    assert "gasket sample" not in estimate and "fasteners" not in estimate
