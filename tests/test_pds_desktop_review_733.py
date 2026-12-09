import json
import pytest
from app.services import pds_quickbooks_bridge as bridge
from test_pds_desktop_posting_640 import BASE, client, ready, setup_post


def test_job_supplies_invoice_reference_fields():
    refs = bridge.desktop_references({'job_number':'1226-3','po_number':'Customer-23'},
                                     {'po_number':'Stale-1','work_order':'Other'}, invoice=True)
    assert refs['job'] == '1226-3'
    assert refs['customer_po'] == 'Customer-23'


@pytest.mark.parametrize('kind',['invoice','supplier_po'])
def test_inline_review_replaces_only_unposted_handoffs(client, ready, tmp_path, kind):
    _, number, posting_url, posting_body = setup_post(client, ready, kind)
    file = tmp_path / ('pds_quickbooks_invoice_handoff.json' if kind=='invoice' else 'pds_quickbooks_po_handoff.json')
    ledger = json.loads(file.read_text())
    fingerprint = ledger['items'][number]['fingerprint']
    ledger['items'][number]['fingerprint'] = 'a'*64
    file.write_text(json.dumps(ledger))
    review = BASE+'/handoffs/'+kind+'/'+number+'/review'
    payload = dict(confirm=True, previous='a'*64, version=fingerprint)
    assert client.post(review,json=dict(payload,version='b'*64)).status_code == 409
    assert client.post(review,json=payload).is_success
    assert client.post(review,json=payload).status_code == 409
    assert json.loads(file.read_text())['items'][number]['previous_reviews'][0]['fingerprint'] == 'a'*64
    assert client.post(posting_url,json=posting_body).is_success
    assert 'Desktop posting' in client.post(review,json=payload).json()['detail']


def test_blocked_first_invoice_does_not_end_the_connector_run(client,ready,tmp_path):
    from test_pds_desktop_posting_640 import begin, poll
    auth, number, url, payload = setup_post(client, ready, 'invoice')
    assert client.post(url,json=payload).is_success
    journal = tmp_path/'pds_desktop_posting.json'
    ledger = json.loads(journal.read_text())
    key = 'invoice:'+number
    stale = dict(ledger['items'][key], number='JS00999',id='stale')
    ledger['items'] = {'invoice:JS00999':stale, key:ledger['items'][key]}
    journal.write_text(json.dumps(ledger))
    ticket, progress = begin(client, auth)
    assert progress == '90'
    assert poll(client,ticket)[0].tag == 'InvoiceQueryRq'
    assert json.loads(journal.read_text())['items']['invoice:JS00999']['state'] == 'blocked'
