import pytest
from app.services import pds_invoice_description as invoice


def field(notes, **values):
    return {'door_location':'Front entry', 'door_type':'Herculite Door', 'tech_notes':notes, **values}


def test_completed_crew_invoice_uses_one_opening_and_one_footer():
    first=field('Arrived on site got access, then took door off and statr e d removing rail and it started down pouring, moved everything inside and keep going till door was completed.', door_location='Front entry pair osli left door', status_update='Complete')
    second=field('Arrived onsite but got no response from contact until office was able to get a hold of someone. We had to coordinate a plan if it would rain to work be able to work in the lobby. We had to wait to get busy entrance closed off then took door off and set it in saw horses to take off top rain which was set in concrete. It took us time to take off rail and all the set concrete in the rail. Then we set up to stand door on even ground and set the door in the fresh rockite and aligned door in new position and cleaned up while it set. We cleaned up the door of the concrete and set the door back up and rested the door until we found good alignment with the side light and its pairing door. Job completed.', door_location='Main entry LSLI herc door', status_update='Complete')
    text=invoice.invoice_fallback({'completion_forms':[first,second]})
    assert text.startswith('Invoice Includes - Front entry, left Herculite door Repairs\n\n')
    for expected in ('top rail','old setting cement','fresh Rockite','rehung','sidelight','other door in the pair'):
        assert expected in text
    assert text.count('JOB COMPLETE')==1 and text.endswith('***** JOB COMPLETE *****')
    assert 'down pouring' not in text and 'top rain' not in text


@pytest.mark.parametrize('status',['Dispatch','Scheduled','Quote','Parts on Order','Cancelled'])
def test_open_job_cannot_acquire_completion_stamp_from_earlier_form(status):
    text=invoice.invoice_fallback({'status':status,'completion_forms':[field('Installed a new closer. Job completed.', status_update='Complete')]})
    assert ' Installation' in text and 'JOB COMPLETE' not in text


def test_distinct_openings_and_outstanding_work():
    forms=[field('Replaced the top pivot.'),field('Tested the closer. Could not replace the arm. Will return to finish.',door_location='Rear entry')]
    text=invoice.invoice_fallback({'status':'Complete','completion_forms':forms})
    assert text.startswith('Invoice Includes - Herculite Door Replacement\n\n')
    assert 'Front entry Herculite Door: Replaced the top pivot.' in text
    assert 'Rear entry Herculite Door: Tested the closer.' in text
    assert 'JOB COMPLETE' not in text and 'Could not replace the arm.' in text


def test_verified_ai_cannot_change_heading_or_close_an_open_job(monkeypatch):
    def polish(*_):
        return 'Invoice Includes - invented title\n\nAdjusted the closer.',True
    monkeypatch.setattr(invoice,'polished_copy',polish)
    for status,finished in [('Complete',True),('Dispatch',False)]:
        text,used=invoice.invoice_description({'status':status,'completion_forms':[field('Adjusted the closer.')]},lambda:None)
        assert used and text.startswith('Invoice Includes - Front entry Herculite Door Adjustment')
        assert text.endswith(invoice.COMPLETION_MARKER)==finished
    assert invoice.invoice_fallback({'status':'Complete','completion_forms':[field('')]})==''


@pytest.mark.parametrize("status", ["Complete", "Quote", "Done", "Complete/Quote"])
def test_standalone_jobs_have_no_automatic_second_document(tmp_path, status, monkeypatch):
    from types import SimpleNamespace
    from app.services.calendar_store import CalendarStore
    from app.services.moses_pds_document_email import _sync_sent_document_status
    from app.services.pds_quote_followup import pending_documents

    monkeypatch.setenv("DOORKS_DATA_DIR", str(tmp_path/"records"))
    store = CalendarStore(tmp_path)
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(calendar_store=store,data_dir=tmp_path)))
    job = store.create_job(dict(kind="dispatch", date="2026-02-02", customer="Test facility", status=status))
    form = field("Repaired the closer.", additional_recommendations="Replace the rear pivot.")
    store.update_job(job["id"], {"status":status, "completion_forms":[form], "invoice_quote_followup":"old"})
    def send(kind, number):
        return _sync_sent_document_status(req, {"job_id":job["id"], "job_number":job["job_number"],
                                                "kind":kind, "number":number})
    assert not pending_documents(store.get_job(job["id"]))
    assert send("estimate","RE00080") == status
    assert send("invoice","JS00050") == ("Complete/Quote" if status == "Complete/Quote" else "Done")
    saved = store.get_job(job["id"])
    assert saved["completion_forms"][0]["additional_recommendations"] == form["additional_recommendations"]
    assert not pending_documents(saved)

@pytest.mark.parametrize("job", [
    {"status":"Quote", "cq_invoice_sent":"JS00050"},
    {"status":"Complete", "cq_estimate_sent":"RE00080"},
    {"status":"Complete/Quote", "invoice_quote_followup":"JS00050"},
])
def test_historical_followup_markers_do_not_require_a_document(job):
    from app.services.pds_quote_followup import pending_documents
    assert not pending_documents(job)
