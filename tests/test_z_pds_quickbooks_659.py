"""Office handoffs with isolated Doorks records and a simulated Desktop connector."""
import hashlib
import json
import sqlite3
from types import SimpleNamespace

import pytest

from app.services import pds_desktop_directory as directory
from test_pds_billing_import_651 import read_names
from test_pds_desktop_matching_639 import (BASE, DAY, accept, begin, catalog, client, close, desktop_status,
                                           element, link, prepare, ready, response, send)
from test_pds_desktop_posting_640 import check_replies, poll, respond, setup_post


def test_existing_database_migrates_without_changing_links(tmp_path):
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path)))
    with sqlite3.connect(directory.database(request)) as db:
        db.execute("CREATE TABLE links(company,kind,local,remote,actor,approved,PRIMARY KEY(company,kind,local),UNIQUE(company,kind,remote))")
        db.executemany("INSERT INTO links VALUES(?,?,?,?,?,?)", [
            ('PDS', 'customers', 'campus', 'payer', 'office', 'yesterday'),
            ('PDS', 'parts', 'closer', 'part-id', 'office', 'yesterday'),
        ])
    with directory.connection(request) as db:
        assert tuple(db.execute("SELECT * FROM links WHERE kind='customers'").fetchone()) == (
            'PDS', 'customers', 'campus', 'payer', 'office', 'yesterday')
        db.execute("INSERT INTO links VALUES('PDS','customers','fire','payer','admin','today')")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO links VALUES('PDS','parts','gasket','part-id','admin','today')")
    with directory.connection(request) as reopened:
        assert reopened.execute("SELECT count(*) FROM links").fetchone()[0] == 3


def test_two_departments_can_share_change_and_remove_their_payer(client, ready):
    auth, primary = ready
    read_names(client, auth)
    crm = client.app.state.crm_store
    department = crm.create_customer({'company_name':'Fire Department', 'email':'chief@example.test',
                                      'invoice_email':'fire-ap@example.test', 'address':'21 Station Road'})
    path = BASE+'/directory/customers'
    run = desktop_status(client)['directory']['run']
    def save(local, remote, previous='', share=False):
        return client.post(path+'/link', json=dict(local=local['id'], name=local['company_name'],
                           previous=previous, remote=remote, run=run, shared_billing=share))
    assert save(primary, 'c-pds').is_success
    assert save(department, 'c-pds').status_code == 409
    assert save(department, 'c-pds', share=True).is_success
    assert save(department, 'c-pds', share=True).is_success
    customers = {r['id']:r for r in crm.list_customers()}
    assert all(customers[department['id']][k] == department[k] for k in ('email','invoice_email','address'))
    plan = client.post(BASE+'/billing/preview', json={'source':'desktop'}).json()
    assert {r['id'] for r in plan['items'] if r['match']['how']=='Shared billing account'} == {primary['id'], department['id']}
    assert plan['unmatched_desktop'] == 1
    assert save(department, 'c-unlinked', 'c-pds').is_success
    remove = dict(local=department['id'], run=run, remote='c-pds')
    assert client.post(path+'/unlink', json=remove).status_code == 409
    remove['remote']='c-unlinked'
    assert client.post(path+'/unlink', json=remove, headers={'office-role':'tech'}).status_code == 403
    assert client.post(path+'/unlink',json=remove).is_success
    assert client.get(path, params={'local':primary['id']}).json()['linked_id'] == 'c-pds'
    assert client.get(path, params={'local':department['id']}).json()['linked_id'] == ''


def test_batch_prepares_issued_invoice_and_po_and_remains_idempotent(client, ready, tmp_path):
    auth, local = ready
    base = '/pds-quickbooks/'
    job = client.app.state.calendar_store.list_jobs()[0]
    invoice = client.app.state.documents_store.list_documents()[0]
    pdf = client.app.state.documents_store.dir / invoice['filename']
    snapshot = dict(kind='invoice',number=invoice['number'],job_id=job['id'],job_number=job['job_number'],
                    source_pdf_sha256=hashlib.sha256(pdf.read_bytes()).hexdigest())
    (tmp_path/'moses_pds_document_delivery_actions.json').write_text(json.dumps([dict(state='sent',snapshot=snapshot)]))
    scope = desktop_status(client)['company_scope']
    docs=[]
    for kind, url, key in [('invoice','invoices','invoices'),('supplier_po','purchase-orders','purchase_orders')]:
        row=client.get(base+url).json()[key][0]
        docs.append(dict(kind=kind, number=row['number'], fingerprint=row['fingerprint']))
    payload=dict(documents=docs, confirm=True, company_scope=scope)
    def submit(**updates):
        return client.post(base+'prepare-batch',json={**payload,**updates})
    assert submit(confirm=False).status_code == 422
    assert submit(company_scope='f'*64).status_code == 409
    assert client.post(base+'prepare-batch',json=payload,headers={'office-role':'tech'}).status_code==403
    result=submit(documents=[dict(docs[0],fingerprint='0'*64),*docs]).json()
    assert [r['result'] for r in result['documents']]==['Source changed since preview','Prepared','Prepared']
    assert not result['pushed_to_quickbooks'] and not desktop_status(client)['postings']
    assert [r['result'] for r in submit().json()['documents']]==['Already prepared','Already prepared']
    (tmp_path/'moses_pds_document_delivery_actions.json').write_text('[]')
    row=client.get(base+'invoices').json()['invoices'][0]
    assert submit(documents=[dict(docs[0],fingerprint=row['fingerprint'])]).json()['documents'][0]['result']=='Requires individual review'


@pytest.mark.parametrize('kind', ['invoice','supplier_po'])
def test_desktop_add_contains_ticket_and_estimate_references(client,ready,kind):
    job=client.app.state.calendar_store.list_jobs()[0]
    job.update(po_number='CUSTOMER-PO-44', sent_quote_number='RE00200')
    auth, number, url, payload=setup_post(client,ready,kind)
    assert client.post(url,json=payload).is_success
    ticket,_=begin(client,auth)
    assert respond(client,ticket,check_replies(poll(client,ticket)))=='95'
    doc = poll(client,ticket)[0][0]
    memo = doc.findtext('Memo')
    if kind == 'supplier_po':
        assert all(value in memo for value in (number,job['job_number'],'Ticket estimate RE00200','Customer PO CUSTOMER-PO-44'))
    else:
        assert memo == "Doorks " + number
    assert doc.findtext('Other' if kind=='invoice' else 'Other1')==job['job_number']
    assert doc.find('RefNumber') is None
    if kind=='invoice':
        assert doc.findtext('PONumber')=='CUSTOMER-PO-44'
    else:
        assert doc.findtext('Other2')==number and doc.find('PONumber') is None


def test_remapping_blocks_an_already_queued_invoice_before_add(client,ready):
    auth,local=ready
    _, number, url, payload=setup_post(client,ready,'invoice')
    assert client.post(url,json=payload).is_success
    run=desktop_status(client)['directory']['run']
    assert client.post(BASE+'/directory/customers/unlink',json=dict(local=local['id'],remote='cu1',run=run)).is_success
    ticket,_=begin(client,auth)
    assert poll(client,ticket) is None
    assert desktop_status(client)['postings']['invoice:'+number]['state']=='blocked'


def test_source_estimate_is_bound_to_the_invoice_job_and_survives_edits(client,ready):
    _, local = ready
    store = client.app.state.documents_store
    common = dict(job_id='job-1', job_number='1226-01', customer=local['company_name'], customer_id=local['id'],
                  items=[dict(description='Closer', qty=1, rate=35)])
    source = store.create_pdf('estimate', dict(common, number='RE00200'))
    same = dict(common, source_estimate_number=source['number'])
    assert client.post('/documents/invoice', json=dict(same, job_id='other-job')).status_code == 409
    assert client.post('/documents/invoice', json=dict(same, customer='Other payer')).status_code == 409
    result = client.post('/documents/invoice', json=same)
    assert result.is_success, result.text
    name = result.json()['doc']['filename']
    assert store.get_document(name)['source_estimate_number'] == source['number']
    saved = client.put('/documents/'+name,json=dict(common, type='invoice', work='Door repaired'))
    assert saved.is_success and store.get_document(name)['source_estimate_number'] == source['number']

def test_shared_payer_lookup_disambiguates_sibling_invoice_with_same_total(client,ready):
    auth, first = ready
    catalog(client,auth)
    target = link(client,'customers',first['id'])
    other = client.app.state.crm_store.create_customer(dict(company_name='Other department'))
    assert client.post(BASE+'/directory/customers/link',json=dict(target,local=other['id'],name=other['company_name'],shared_billing=True)).is_success
    number = prepare(client,'invoice')
    path = BASE+'/numbers/invoice/'+number
    fields = dict(TxnDate=DAY,CustomerRef={'ListID':'cu1'},Subtotal='100',SalesTaxTotal='7.75')
    def lookup(include_correct):
        check = client.post(path+'/check',json={}).json()
        ticket,_ = begin(client,auth)
        query = send(client,ticket)
        assert 'Memo' in [n.text for n in query.findall('IncludeRetElement')]
        reply = response(query)
        element(reply,'InvoiceRet',dict(fields,RefNumber='8601',TxnID='sibling',Memo='Doorks '+number+'1 | Job 10'))
        if include_correct:
            element(reply,'InvoiceRet',dict(fields,RefNumber='8602',TxnID='ours',Memo='Doorks '+number+' | Job 12'))
        assert accept(client,ticket,reply)=='100'
        close(client,ticket)
        return client.post(path+'/confirm',json={'check_id':check['id']})
    assert lookup(False).status_code == 409
    assert lookup(True).json() == {'number':'8602'}
