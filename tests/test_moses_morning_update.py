"""Manual updates are current, workspace-scoped snapshots, independent of daily delivery."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from app.routers import pds_moses_center as center
from test_business_centers_799 import seed
from test_inbound_actions_798 import req, ctx, deliver, actions


@pytest.fixture
def clock(req,monkeypatch):
    seed(req)
    class Clock(datetime):
        current=datetime(2026,12,17,13,tzinfo=timezone.utc)

        @classmethod
        def now(cls,tz=None):
            return cls.current.astimezone(tz)
    monkeypatch.setattr(center,'datetime',Clock)
    return Clock


def test_manual_update_before_after_cutoff(req,clock,monkeypatch):
    assert center.morning_review(req)=={'show':False}
    row=deliver(req,monkeypatch,'Order confirmation PO-201','Order confirmed.')
    waiting=deliver(req,monkeypatch,'Will call PO-201','All set for will call. Please confirm the size.')
    center.store(req,center.Input(sender='Office',subject='Manual inquiry',body='Need a quote'), 'manual-entry',auto_route=True)
    dbfile=req.app.state.data_dir/'moses_intake.sqlite3'
    before=dbfile.read_bytes()
    first=center.morning_update(req)
    assert first['completed']['groups'][0]['items'][0]['id']==row['id']
    assert first['received']['count']==2
    review,done=first['received']['items']
    assert review['id']==waiting['id'] and review['status']=='Needs review'
    assert done['id']==row['id'] and done['status']=='Handled by Moses'
    assert 'Please confirm' not in str(first)
    assert first['review_brief']['actions']
    assert center.morning_update(req)==first
    assert dbfile.read_bytes()==before
    clock.current+=timedelta(hours=4)
    automatic=center.morning_review(req)
    assert automatic['completed']['groups']==first['completed']['groups']
    assert center.morning_update(req)['completed']['groups']==first['completed']['groups']
    assert center.morning_review(req)=={'show':False}
    actions.undo(req,row['id'],row['version'],'Test')
    assert not center.morning_update(req)['completed']['groups']


def test_seven_day_update_preserves_daily_checkpoint(req,clock,monkeypatch):
    deliver(req,monkeypatch,'Will call PO-201','All set for will call.')
    clock.current+=timedelta(days=2)
    assert not center.morning_update(req)['received']['count']
    assert len(center.morning_update(req,7)['completed']['groups'])==1
    assert center.morning_update(req,7)['received']['count']==1
    clock.current+=timedelta(days=6)
    assert not center.morning_update(req,7)['completed']['groups']
    with pytest.raises(HTTPException) as error:
        center.morning_update(req,200)
    assert error.value.status_code==422


def test_no_write_if_new_workspace_and_admin_only(ctx):
    req,_=ctx
    dbfile=req.app.state.data_dir/'moses_intake.sqlite3'
    assert not center.morning_update(req)['received']['count']
    assert not dbfile.exists()
    for role,platform in [('tech','pds'),('office','pds'),('office_admin','sdc')]:
        req.state.auth_role=role
        req.session['active_platform']=platform
        with pytest.raises(HTTPException) as error:
            center.morning_update(req)
        assert error.value.status_code==403


@pytest.mark.parametrize('subject',[
    'Re: Payment reminder · QuickBooks invoice #8201',
    'Fwd: RE: Due today · QuickBooks invoice #8201',
    'Re: Past due · JS00093 · QuickBooks #8201',
])
def test_our_invoice_reminder_replies_go_to_receivables(req,clock,monkeypatch,subject):
    row=deliver(req,monkeypatch,subject,
        'Our AP team is processing this for payment.\nOn Monday Finance wrote:\nInvoice #8201, total due $82.10')
    assert row['kind']=='Invoice correspondence' and row['bill_number']=='8201'
    assert row['state']=='Review' and row['lane']=='Invoices' and not row['routing_pending']
    assert not any(row.get(k) for k in ('auto_filing','auto_intake','bill_id','payment_id'))
    brief=center.morning_update(req)
    assert brief['review_brief']['actions'][0]['name']=='Accounting items'
    assert not brief['completed']['groups']


def test_read_time_correction_respects_office_actions(req,clock,monkeypatch):
    import json
    data=deliver(req,monkeypatch,'Re: Payment reminder · QuickBooks invoice #8201',
                 'Your invoice #8201 is in our next payment run.')
    stale=dict(data,kind='Supplier bill',lane='Accounting',routing_pending=True,
               auto_reason='Check supplier and PO',auto_intake='checked')
    with center.database(req) as db:
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(stale),data['id']))
    item=center.index(req)['items'][0]
    assert item['kind']=='Invoice correspondence' and item['lane']=='Invoices'
    assert not item.get('auto_reason') and not item['routing_pending']
    assert center.morning_update(req)['received']['items'][0]['kind']=='Invoice correspondence'
    with center.database(req) as db:
        saved=json.loads(db.execute('SELECT data FROM cases WHERE id=?',(data['id'],)).fetchone()[0])
        assert saved['kind']=='Supplier bill'
    for history in [dict(bill_id='already-posted'),dict(history=[dict(action='Save review')])]:
        assert center.read_case(req,dict(stale,**history))['kind']=='Supplier bill'
    reviewed=center.review(req,item['id'],center.Decision(**dict(item,action='Save review')))
    assert reviewed['lane']=='Invoices' and reviewed['kind']=='Invoice correspondence'
