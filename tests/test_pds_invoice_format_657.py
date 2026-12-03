import pytest
from app.services import pds_invoice_description as invoice


def field(notes, **values):
    return {'door_location':'Front entry', 'door_type':'Herculite Door', 'tech_notes':notes, **values}


def test_completed_crew_invoice_uses_one_opening_and_one_footer():
    first=field('Arrived on site got access, then took door off and statr e d removing rail and it started down pouring, moved everything inside and keep going till door was completed.', door_location='Front entry pair osli left door', status_update='Complete')
    second=field('Arrived onsite but got no response from contact until office was able to get a hold of someone. We had to coordinate a plan if it would rain to work be able to work in the lobby. We had to wait to get busy entrance closed off then took door off and set it in saw horses to take off top rain which was set in concrete. It took us time to take off rail and all the set concrete in the rail. Then we set up to stand door on even ground and set the door in the fresh rockite and aligned door in new position and cleaned up while it set. We cleaned up the door of the concrete and set the door back up and rested the door until we found good alignment with the side light and its pairing door. Job completed.', door_location='Main entry LSLI herc door', status_update='Complete')
    text=invoice.invoice_fallback({'completion_forms':[first,second]})
    assert text.startswith('Invoice Includes - Front entry, left Herculite door · Repair\n\nDescription\n')
    for expected in ('top rail','old setting cement','fresh Rockite','rehung','sidelight','other door in the pair'):
        assert expected in text
    assert text.count('JOB COMPLETE')==1 and text.endswith('***** JOB COMPLETE *****')
    assert 'down pouring' not in text and 'top rain' not in text


@pytest.mark.parametrize('status',['Dispatch','Scheduled','Quote','Parts on Order','Complete/Quote','Cancelled'])
def test_open_job_cannot_acquire_completion_stamp_from_earlier_form(status):
    text=invoice.invoice_fallback({'status':status,'completion_forms':[field('Installed a new closer. Job completed.', status_update='Complete')]})
    assert '· Installation' in text and 'JOB COMPLETE' not in text


def test_distinct_openings_and_outstanding_work():
    forms=[field('Replaced the top pivot.'),field('Tested the closer. Could not replace the arm. Will return to finish.',door_location='Rear entry')]
    text=invoice.invoice_fallback({'status':'Complete','completion_forms':forms})
    assert 'Front entry Herculite Door · Replacement' in text
    assert 'Rear entry Herculite Door · Inspection' in text
    assert 'JOB COMPLETE' not in text and 'Could not replace the arm.' in text


def test_verified_ai_cannot_change_heading_or_close_an_open_job(monkeypatch):
    def polish(*_):
        return 'Invoice Includes - invented title\n\nDescription\nAdjusted the closer.',True
    monkeypatch.setattr(invoice,'polished_copy',polish)
    for status,finished in [('Complete',True),('Dispatch',False)]:
        text,used=invoice.invoice_description({'status':status,'completion_forms':[field('Adjusted the closer.')]},lambda:None)
        assert used and text.startswith('Invoice Includes - Front entry Herculite Door · Adjustment')
        assert text.endswith(invoice.COMPLETION_MARKER)==finished
    assert invoice.invoice_fallback({'status':'Complete','completion_forms':[field('')]})==''


def test_accepted_documents_track_separate_recommendation_on_disk(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from app.services.calendar_store import CalendarStore
    from app.services import moses_pds_document_email as email, pds_quote_followup, pds_job_pages, pds_document_queue
    monkeypatch.setenv("DOORKS_DATA_DIR",str(tmp_path/"records"))
    store=CalendarStore(tmp_path)
    req=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(calendar_store=store)))
    job=store.create_job(dict(date='2026-12-03',kind='dispatch',status='Dispatch',customer='Fixture office'))
    ident=job['id']
    base={'job_id':ident,'job_number':job['job_number']}
    def sent(kind,number,**meta):
        return email._sync_sent_document_status(req,dict(base,kind=kind,number=number,filename=number+'.pdf',**meta))
    store.update_job(ident,{'completion_forms':[field('Repaired the entry closer.',additional_recommendations='Replace the separate rear door pivot.')]})
    assert sent('invoice','JS00022')=='Quote'
    flagged=store.get_job(ident)
    assert flagged['invoice_quote_followup']=='JS00022'
    assert pds_document_queue.eligible(dict(flagged,sent_quote_number='RE00001'),'estimate')
    rows=pds_job_pages.board_page(req,'Quote',1)['jobs']
    assert next(row for row in rows if row['id']==ident)['invoice_quote_followup']=='JS00022'
    assert sent('estimate','RE00023')=='Quote'  # unrelated proposal
    key=pds_quote_followup.scope(flagged)
    assert sent('estimate','RE00024',recommendation_key=key,covers_followup=True)=='Quote Sent'
    assert not store.get_job(ident)['invoice_quote_followup']
    assert sent('invoice','JS00025')=='Done'
    store.update_job(ident,{'completion_forms':[field('Repaired the entry closer.',additional_recommendations='Inspect the loading dock door.')]})
    assert sent('invoice','JS00026')=='Quote'


@pytest.mark.parametrize('note',['None','N9ne','N/A','No additional recommendations.','None at this time.','No further recommendations at this time.','No additional work recommended at this time.','—',''])
def test_empty_recommendations_do_not_reopen_billed_job(note):
    from app.services.pds_quote_followup import scope
    assert not scope({'status':'Complete','completion_forms':[field('Repaired pivot.',additional_recommendations=note)]})
