"""Review possible ad receipts while leaving the source, ledger and filing rules intact."""
import pytest
from test_meta_ad_review_814 import archive
from test_meta_ad_receipts_813 import BODY, SENDER, SUBJECT, ads, atlas, ctx, records, req, routes, store

FOOTER = 'This charge will appear on your credit card statement as FACEBK *ABC12345.'


@pytest.mark.parametrize('tail', [
    FOOTER, 'Your payment may appear on your bank statement as "META ADS *A12345"',
    'This transaction appears on your debit card statement as FACEBK*1234',
])
def test_specific_descriptor_in_a_verified_receipt(req,tail):
    receipt=BODY+'\n'+tail
    assert store(req,receipt)['state']=='Filed'
    assert store(req,receipt)['state']=='Linked expense'
    assert len(records(req))==1 and records(req)[0]['amount']=='25.00'


@pytest.mark.parametrize('extra', [
    'Do not file this', 'Was this charged twice?', 'Date paid: December 23, 2026',
    'You paid $49.00', 'Amount due: $50', 'Payment failed',
])
def test_footer_does_not_cancel_holds(req, extra):
    row=store(req,BODY+'\n'+FOOTER+'\n'+extra)
    assert row['state']=='Review' and not records(req)


@pytest.mark.parametrize('exception', ['Card statement', 'Bank statement',
    'This charge will appear on your card statement as UNKNOWN *AB1234.',
    'Can you send a receipt?', 'Please provide a copy of the receipt.'])
def test_no_general_statement_or_question_override(exception):
    assert ads.read(SUBJECT,BODY+'\n'+FOOTER+'\n'+exception,SENDER) is None


def test_manual_matches_keep_sources_and_types(req):
    archive(req,'relay')
    archive(req,'unclear',body='Please see your card statement for the details.')
    archive(req,'inquiry',subject='Can you send a Meta ads receipt?')
    archive(req,'unrelated',subject='Lunch appointment',body='Does tomorrow work?')
    archive(req,'modified',body='Please send an invoice',notes='Staff edit')
    archive(req,'closed')
    archive(req,'trash')
    with atlas.database(req) as db:
        db.execute("UPDATE tickets SET sender='mail@example.test' WHERE id='relay'")
        db.executemany('INSERT INTO inbox_folders VALUES (?,?)',[('closed','Reviewed'),('trash','Trash')])
        before=db.execute('SELECT * FROM tickets ORDER BY id').fetchall()
        assert not ads.suggestions(db)
    rows={r['id']:r for r in atlas.listing(req)['items']}
    assert {k for k,v in rows.items() if v.get('meta_check')}=={'relay','unclear','inquiry'}
    assert 'sender' in rows['relay']['meta_check'] and 'statement' in rows['unclear']['meta_check']
    assert 'request' in rows['inquiry']['meta_check']
    for key in ('relay','unclear','inquiry'):
        item=routes.mail_ticket(req,key)
        assert item['meta_check']==rows[key]['meta_check']
        assert item['kind']==rows[key]['kind']=='Inquiry'
        assert not any(item['fields'].get(k) for k in ('meta_ad_receipt','amount','reference','date'))
        assert not item.get('expense_matches')
    totals=ads.diagnostics(req.app.state.data_dir)
    assert totals['sender_check']==totals['statement_check']==totals['question_check']==1
    assert totals['unrecognized']==totals['subject_receipt']==3
    assert totals['paid_label']==totals['transaction_label']==totals['date_label']==2
    assert not records(req)
    with atlas.database(req) as db:
        assert db.execute('SELECT * FROM tickets ORDER BY id').fetchall()==before
