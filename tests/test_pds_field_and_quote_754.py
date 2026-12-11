import pytest
from fastapi import HTTPException
from app.routers import documents as docs, pds_moses_center as center
from app.services.pds_crew_reminders import daily_stops
from test_pds_conversation_615 import ctx
from test_moses_schedule_lookup_620 import dispatch


def test_signoff_matches_typed_number_and_opens_from_job(ctx):
    req,job=ctx
    req.state.auth_user={'id':'u-d','name':'Drew Hill'}
    req.state.auth_role='tech'
    form=docs.SignoffCreate(job_number=' #1126–077 ',contact_name='Example signer')
    first=docs.create_signoff(req,form)['doc']
    second=docs.create_signoff(req,form)['doc']
    assert first['filename']!=second['filename'] and first['job_id']==job['id']
    ticket=req.app.state.calendar_store.get_job(job['id'])
    assert ticket['documents']['signoffs']==[first['filename'],second['filename']]
    assert [doc['filename'] for doc in docs.job_signoffs(job['id'],req)['items']]==[second['filename'],first['filename']]
    assert docs.may_view_signoff(req,second)
    with pytest.raises(HTTPException):docs.create_signoff(req,docs.SignoffCreate(job_number='UNKNOWN'))
    assert len(req.app.state.documents_store.list_indexed_documents())==2


def test_new_date_new_note_each_technician(dispatch):
    from app.services.pds_visit_slot import primary_visit
    req,job,_=dispatch
    store=req.app.state.calendar_store
    original=store.update_job(job['id'],dict(assigned_employee_ids=['steven','alfredo'],status='Scheduled',
        crew_note='Meet supplier Monday',technician_notes={'alfredo':'Pick up hinges'}))
    day='2026-12-09'
    store.save_visit(job['id'],'primary',dict(date=day,crew_note='Return for installation'),primary_visit(original),{})
    for tech in ['steven','alfredo']:
        stops=daily_stops(req,day)[tech]
        text=' '.join(s.text_line() for s in stops)
        assert 'Return for installation' in text and 'Monday' not in text and 'hinges' not in text
    assert store.get_job(job['id'])['visit_note_history'][-1]['crew_note']=='Meet supplier Monday'


def test_forwarded_quote_signature_site_and_photos(ctx):
    req,_=ctx
    body=('Sent from my phone\nFrom: Riley Trent <rt@example.test>\nSubject: Door pricing\n'
          'Hi Alex\nCan you please give us a quote on a new closet for this glass door at 819 Avenue of Research suite #210\n'
          'Please see pictures for reference\nThanks\nRiley Trent\nChief Engineer\nExample & Company\n'
          '19 Other Road, Suite 5\n(555) 010-1020\nrt@example.test\nOutlook for iOS\nConfidentiality notice')
    from PIL import Image
    from io import BytesIO
    buf=BytesIO();Image.new('RGB',(8,8)).save(buf,'JPEG')
    center.store(req,center.Input(sender='desk@example.test',subject='FW: Door',body=body),'fixture',
                 [('door.jpg',buf.getvalue())],auto_route=True)
    row,=center.index(req)['items']
    assert row['routing_pending'] and row['kind']=='Estimate request'
    assert row['address']=='819 Avenue of Research suite #210'
    assert (row['customer'],row['site_contact'],row['contact'])==('Example & Company','Riley Trent','rt@example.test')
    assert 'closet' in row['scope'] and 'Other Road' not in row['scope'] and 'pictures' not in row['scope']
    file,=row['files']
    preview=center.attachment(req,file['id'],preview=True)
    assert preview.media_type==file['photo_type']=='image/jpeg' and preview.body==buf.getvalue()
