"""An exception is one task, an outstanding sync is a wait and a linked payment is not new income."""
from datetime import datetime, timezone, timedelta
import json
import sqlite3

import pytest

from app.routers import pds_moses_center as center
from app.services.pds_morning_activity import completed
from app.services.pds_morning_brief import summarize
from test_inbound_actions_798 import req, ctx, deliver, RECEIPT


def test_flags_are_individually_visible_without_exposing_text_in_speech():
    hold=dict(state='Review',kind='Supplier bill',thread_key='shared',routing_pending=True,auto_reason='Sensitive details')
    rows=[dict(hold,id='a'),dict(hold,id='b'),dict(hold,id='reviewed',inbox_folder='Reviewed'),
          dict(hold,id='qc',auto_intake='waiting'),dict(hold,id='trash',state='Trash'),
          dict(hold,id='approved',state='Approved'),dict(hold,id='a')]
    brief=summarize(rows)
    assert brief['assignments']=={'a':'Flagged messages','b':'Flagged messages'}
    assert brief['spoken']=='Review 2 flagged messages.'
    assert brief['pending']==0


@pytest.mark.parametrize('collection,field,caption',[
    ('expenses','expense_id','Receipt'),('bills','bill_id','Supplier bill'),('statements','statement_id','Statement')])
def test_forward_and_repeated_link_count_one_ledger_record(collection,field,caption):
    now=datetime.now(timezone.utc)
    with sqlite3.connect(':memory:') as db:
        db.execute('CREATE TABLE cases(data TEXT)')
        for case,created in [('original', True),('linked',False),('reversed',True),('stale',True),('manual',True)]:
            action=('Filed' if created else 'Linked existing')+' accounting record'
            receipt=dict(collection=collection,record='r1',created=created)
            if case=='manual':
                receipt.update(approved_by='Reviewer',record='r2')
            row=dict(id=case,state='Approved',subject=case,auto_filing=receipt,
                     history=[dict(actor='Moses',action=action,at=now.isoformat())])
            if case!='reversed':
                row[field]='wrong' if case=='stale' else receipt['record']
            db.execute('INSERT INTO cases VALUES (?)',(json.dumps(row),))
        result=completed(db,now-timedelta(days=1),now)
        group,=result['groups']
        assert group['label']==caption
        assert [r['id'] for r in group['items']]==['original']


def test_manual_update_exceptions_and_completed_receipt(req,monkeypatch):
    req.session['active_platform']='pds'
    saved=deliver(req,monkeypatch,'FW: Your receipt',RECEIPT)
    assert saved['auto_filing']['collection']=='expenses'
    for source,title,fields in [
        ('problem','Verify charge',dict(kind='Payment inquiry',payment_confirmation=dict(amount='28.23'),auto_reason='Verify amount.')),
        ('waiting','Vendor bill',dict(kind='Supplier bill',auto_intake='waiting',auto_reason='Awaiting order.')),
        ('settled','Matched notice',dict(kind='Payment inquiry',state='Approved',routing_pending=False,payment_id='p1',
            auto_filing=dict(collection='payments',record='p1',created=False),
            history=[dict(actor='Moses',action='Linked existing accounting record',at=datetime.now(timezone.utc).isoformat())]))]:
        center.store(req,center.Input(sender='office@example.test',subject=title,body='Check the attachment.'),
                     source,auto_route=True,mail=dict(mail_to=['moses@example.test']))
        with center.database(req) as db:
            item=json.loads(db.execute('SELECT data FROM cases WHERE source=?',(source,)).fetchone()[0])
            item.update(fields)
            db.execute('UPDATE cases SET data=? WHERE source=?',(json.dumps(item),source))
    result=center.morning_update(req)
    assert result['ready_work']['Flagged messages'][0]['description']=='Verify amount.'
    assert [a['title'] for a in result['waiting_for_sync']]==['Vendor bill']
    assert {g['label'] for g in result['completed']['groups']}=={'Payment confirmation matched','Receipt'}
    assert result['review_brief']['spoken']=='Review 1 flagged message.'
    assert result['received']['count']==4
