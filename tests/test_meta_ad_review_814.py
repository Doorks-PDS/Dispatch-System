"""Recheck only synthetic archived messages. No external delivery or production accounting."""
import json

import pytest

from test_meta_ad_receipts_813 import BODY, SENDER, SUBJECT, ads, atlas, ctx, records, req, routes, store


def archive(req,key,body=BODY,subject=SUBJECT,files=(),warnings=(),**extra):
    with atlas.database(req) as db:
        db.execute("""INSERT INTO tickets (id,source,received,subject,sender,original_sender,body,
                kind,fields,warnings,version) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (key,key,'2026-12-25',subject,SENDER,SENDER,body,'Inquiry',
                 json.dumps(dict(auto_intake='checked',direct_delivery=True,**extra)),json.dumps(warnings),2))
        db.executemany('INSERT INTO originals VALUES(?,?,?,?)',
                       [(key,i,name,raw) for i,(name,raw) in enumerate(files)])


@pytest.mark.parametrize('paid', [
    'Amount you paid: $25.00', 'You’ve been charged $25.00', 'Payment received: $25.00',
    'Payment status: Paid\nPayment amount: 25 USD', 'Payment completed\nTransaction amount: $25',
])
def test_known_payment_layouts(req,paid):
    body=BODY.replace('Invoice/Payment Date','Date of transaction').replace('Paid\n$25.00 USD',paid)
    body=body.replace('Transaction ID','Transaction reference number')
    entry=store(req,body)
    assert entry['state']=='Filed' and entry['fields']['amount']=='25.00'
    assert records(req)[0]['reference']=='54321-12345'


@pytest.mark.parametrize('text',['Payment amount: $25', 'Payment pending\nTransaction amount: $25',
                                  'Budget: $25', 'Transaction amount: $25'])
def test_unproven_charge_waits(req,text):
    row=store(req,BODY.replace('Paid\n$25.00 USD',text))
    assert row['state']=='Review' and not records(req)


def test_historical_clues_do_not_post_or_overwrite_user_decisions(req):
    raw=BODY.replace('Paid\n$25.00 USD','Budget: $25').replace('Transaction ID','Campaign ID')
    archive(req,'partial',raw)
    archive(req,'protected',notes='Office edited the description')
    archive(req,'complete')
    archive(req,'override')
    with atlas.database(req) as db:
        db.execute("INSERT INTO inbox_folders VALUES ('override','Inbox')")
    rows={r['id']:r for r in atlas.listing(req)['items']}
    assert rows['partial']['kind']=='Expense receipt'
    assert rows['partial']['meta_missing']==['amount','reference']
    assert rows['partial']['date']=='2026-12-24'
    assert 'transaction ID' in rows['partial']['auto_reason']
    assert rows['complete']['meta_review_ready'] and not rows['partial']['meta_review_ready']
    assert all(rows[k]['kind']=='Inquiry' for k in ['protected','override'])
    ticket=routes.mail_ticket(req,'partial')
    assert ticket['fields']['meta_missing']==['amount','reference']
    atlas.review(req,'partial',routes.MailReview(
        kind='Expense receipt',action='save',version=2,vendor='Chosen merchant',date='2026-12-20'))
    again=routes.mail_ticket(req,'partial')
    assert again['fields']['vendor']=='Chosen merchant' and again['fields']['date']=='2026-12-20'
    assert 'meta_missing' not in again['fields']
    assert not records(req)


def test_file_preview_is_lazy_single_and_never_books(req,monkeypatch):
    from app.routers import pds_moses_center as center
    file=('receipt.txt',BODY.encode())
    archive(req,'single','See attached',files=[file])
    archive(req,'unknown','See attached',files=[('file.bin',b'unknown')],warnings=['Check attachment'])
    archive(req,'multiple',files=[file,file])
    opened=[]
    original=center.read_attachment
    def track(name,*args):
        opened.append(name)
        return original(name,*args)
    monkeypatch.setattr(center,'read_attachment',track)
    stats=ads.diagnostics(req.app.state.data_dir)
    assert stats['recognized']==stats['has_attachment']==3
    assert stats['multiple_attachments']==stats['warnings']==1
    assert stats['missing_amount']==stats['missing_date']==stats['missing_reference']==2
    rows={r['id']:r for r in atlas.listing(req)['items']}
    assert all(r['kind']=='Expense receipt' and not r['meta_review_ready'] for r in rows.values())
    assert not opened
    assert 'attached original' in routes.mail_ticket(req,'unknown')['fields']['auto_reason']
    assert 'all attachments' in routes.mail_ticket(req,'multiple')['fields']['auto_reason']
    assert not opened
    fields=routes.mail_ticket(req,'single')['fields']
    assert opened==['receipt.txt'] and fields['meta_review_ready']
    assert fields['reference']=='54321-12345' and fields['amount']=='25.00'
    assert not records(req)
    with atlas.database(req) as db:
        assert db.execute("SELECT count(*) FROM tickets WHERE version=2 AND kind='Inquiry'").fetchone()[0]==3


def test_audit_is_bounded_integer_only_and_read_only(req):
    archive(req,'direct',subject='Receipt for your ads · Ad account ID: 87654321',
            body=BODY.replace('Meta Platforms, Inc.',''))
    archive(req,'question',subject='Can you send a Meta ads receipt?')
    archive(req,'note',notes='Sensitive office note')
    root=req.app.state.data_dir
    path=root/'business_workspaces/sdc/atlas_inbox.sqlite'
    before=path.read_bytes()
    results=ads.diagnostics(root)
    assert results['direct']==3 and results['ready_for_review']==results['recognized']==1
    assert results['unrecognized']==results['protected']==1 and results['truncated']==0
    assert all(type(x) is int for x in results.values())
    assert before==path.read_bytes()
    with atlas.database(req) as db:
        db.executemany("""INSERT INTO tickets (id,source,received,subject,sender,original_sender,body,
            kind,fields,warnings) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            [(str(i),str(i),'2026-12-25',SUBJECT,SENDER,SENDER,'','Inquiry','{}','[]') for i in range(110)])
    stats=ads.diagnostics(root)
    assert stats['candidates']==ads._AUDIT_LIMIT and stats['truncated']==1


def test_new_direct_receipt_preserves_hold_and_explains_missing_fields(req):
    new=store(req,BODY.replace('54321-12345','87654321'))
    assert new['state']=='Review'
    fields=routes.mail_ticket(req,new['id'])['fields']
    [row]=atlas.listing(req)['items']
    for item in (fields,row):
        assert item['meta_ad_receipt'] is True and item['meta_missing']==['reference']
        assert item['meta_review_ready'] is False and not item['reference']
        assert 'transaction ID' in item['auto_reason']
    assert not records(req)


def test_direct_amount_with_usd_column_and_competing_values(req):
    paid=BODY.replace('Paid\n$25.00 USD','Amount paid (USD)\n25.00')
    assert store(req,paid)['state']=='Filed'
    other=paid.replace('54321-12345','55555-4444')+'\nPayment status: Paid\nPayment amount: $13.00'
    assert store(req,other)['state']=='Review' and len(records(req))==1
