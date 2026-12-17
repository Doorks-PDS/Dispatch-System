"""Real local invoice, Desktop SOAP number lookup and two-step office reconciliation."""
import json
from types import SimpleNamespace

import pytest

from app.services import pds_quickbooks_bridge as qb, pds_qbwc as desktop
from app.services import pds_quickbooks_numbering as numbering, pds_desktop_posting as posting
from test_pds_desktop_matching_639 import (BASE, DAY, client, ready, begin, catalog, send, accept, close,
                                           element, response, link, desktop_status)


@pytest.fixture
def saved(client, ready, tmp_path):
    auth, local = ready
    catalog(client, auth)
    link(client, 'customers', local['id'])
    state = client.app.state
    number = state.documents_store.list_documents()[0]['number']
    job = state.calendar_store.list_jobs()[0]
    job['invoice_number'] = number
    state.calendar_store.path = tmp_path/'calendar.json'
    state.calendar_store.path.write_text(json.dumps({'jobs':[job]}))
    return SimpleNamespace(url=BASE+'/invoices/'+number+'/recovery',number=number,key='invoice:'+number,
                           auth=auth, app=client.app,scope=desktop_status(client)['company_scope'])


def submit(client, saved, action, reference='', **overrides):
    payload = dict(action=action, version=client.get(saved.url).json()['version'], reference=reference, confirm=True)
    return client.post(saved.url, json={**payload, **overrides})


def lookup(client, saved, ref, txn, **changes):
    result = submit(client, saved, 'check', ref)
    assert result.is_success, result.text
    ticket,_ = begin(client, saved.auth)
    rq = send(client, ticket)
    assert rq.tag == 'InvoiceQueryRq' and rq.findtext('RefNumber') == ref
    rs = response(rq)
    row = dict(TxnDate=DAY, CustomerRef={'ListID':'cu1'}, RefNumber=ref, TxnID=txn, Subtotal='100', SalesTaxTotal='7.75')
    element(rs,'InvoiceRet',{**row, **changes})
    progress = accept(client,ticket,rs)
    if progress == '90':
        # A second lookup also polls the original transaction's outstanding balance.
        query = send(client, ticket)
        assert query.tag == 'InvoiceQueryRq' and query.findtext('TxnID') == 'old'
        balance = response(query, statusSeverity='Info')
        element(balance, 'InvoiceRet', dict(row, TxnID='old', RefNumber='005', BalanceRemaining='107.75'))
        progress = accept(client, ticket, balance)
    assert progress == '100'
    close(client,ticket)
    return client.get(saved.url).json()


def linked(client, saved):
    info = lookup(client, saved, '005', 'old')
    assert info['matched'] and not info['quickbooks_number']
    result = submit(client, saved, 'confirm')
    assert result.is_success, result.text
    assert numbering._references(saved)[saved.key]['quickbooks_number'] == '005'


def test_relink_existing_keeps_previous_until_confirmed(client, saved):
    linked(client, saved)
    info = lookup(client, saved, '009', 'new')
    assert info['quickbooks_number']=='005' and info['matched']
    assert submit(client, saved, 'confirm', '008').status_code == 409
    assert submit(client, saved, 'confirm').is_success
    assert numbering._references(saved)[saved.key]['quickbooks_record_id']=='new'
    assert client.get(saved.url).json()['quickbooks_number']=='009'
    assert submit(client, saved, 'confirm').status_code == 409
    assert not desktop_status(client)['postings']
    assert client.get('/documents/download/'+saved.number+'.pdf').is_success


@pytest.mark.parametrize('invalid', [dict(Subtotal='1'), dict(SalesTaxTotal='7.74'), dict(TxnDate='2024-01-01'),
                                   dict(CustomerRef={'ListID':'other'}),dict(Memo='Doorks JS99999')])
def test_no_reassignment_on_mismatch(client, saved, invalid):
    linked(client, saved)
    assert not lookup(client, saved, '009', 'wrong', **invalid)['matched']
    assert submit(client, saved, 'confirm').status_code == 409
    assert numbering._references(saved)[saved.key]['quickbooks_record_id']=='old'


def test_remove_archives_receipt_and_retires_number(client, saved):
    linked(client, saved)
    state = saved.app.state
    post = dict(scope=saved.scope, state='created', reference='005', txn='old', kind='invoice', number=saved.number)
    qb._save(posting.journal(saved), dict(version=1, items={saved.key:post}))
    record = qb._load(desktop._path(saved))['items']
    record['portal_invoices']={'row':dict(number=saved.number,scope=saved.scope,txn='old',balance='107.75')}
    desktop._store(desktop._path(saved),record)
    assert client.delete('/documents/'+saved.number+'.pdf').status_code == 409
    assert submit(client, saved, 'remove', confirm=False).status_code == 409
    assert submit(client, saved, 'remove').is_success
    assert client.get(saved.url).status_code == 404
    assert saved.number in state.documents_store._load()['retired_invoice_numbers']
    assert json.loads(state.calendar_store.path.read_text())['jobs'][0]['invoice_number']==''
    assert saved.key not in numbering._references(saved)
    assert saved.key not in qb._load(posting.journal(saved))['items']
    profile = qb._load(desktop._path(saved))['items']
    assert not profile['portal_invoices'] and saved.key not in profile['number_checks']
    audit = qb._load(state.data_dir/'pds_invoice_corrections.json')['items']
    assert any(h['receipt']==post and h['action']=='remove' for h in audit.values())


def test_conflicting_copy_named_and_protected(client, saved):
    lookup(client, saved, '008', 'other')
    other = dict(scope=saved.scope,state='created',txn='other',reference='008', kind='invoice')
    qb._save(posting.journal(saved),dict(version=1,items={'invoice:JS99999':other}))
    assert 'JS99999' in client.get(saved.url).json()['conflict']
    assert submit(client, saved, 'confirm').status_code == 409
    assert not numbering._references(saved)


@pytest.mark.parametrize('reason', ['other_company','uncertain','issued','queued','paid','link','active'])
def test_protect_ambiguous_paid_or_in_flight(client, saved, reason):
    if reason in ('paid','link','active'):
        record = qb._load(desktop._path(saved))['items']
        record['portal_invoices']={'row':dict(number=saved.number, scope=saved.scope,
            balance='0.00' if reason=='paid' else '107.75', pay_url='example' if reason=='link' else '')}
        if reason=='active':
            record['number_checks']={saved.key:dict(state='queued',scope=saved.scope)}
        desktop._store(desktop._path(saved),record)
    else:
        item = dict(scope=saved.scope if reason!='other_company' else 'other', state=reason)
        qb._save(posting.journal(saved),dict(version=1,items={saved.key:item}))
    assert client.get(saved.url).json()['blocker']
    assert submit(client, saved, 'remove').status_code == 409
    assert submit(client, saved, 'check','123').status_code == 409
    assert saved.app.state.documents_store.get_document(saved.number+'.pdf')


def test_admin_version_and_workspace(client, saved):
    for headers in ({'office-role':'office'}, {'workspace':'sdc'}, {'office-role':'tech'}):
        assert client.get(saved.url,headers=headers).status_code == 403
    version = client.get(saved.url).json()['version']
    assert submit(client, saved,'check','012').is_success
    assert submit(client, saved,'remove',version=version).status_code == 409


def test_retired_copy_can_release_same_transaction_to_correct_job_invoice(client, saved):
    linked(client, saved)
    store=saved.app.state.documents_store
    old=store.get_document(saved.number+'.pdf')
    assert submit(client, saved, 'remove').is_success
    store.create_pdf('invoice', {k:old[k] for k in ('job_id','job_number','customer_id','customer','date','tax_rate','terms','items')})
    next_number=store.list_documents()[0]['number']
    assert next_number!=saved.number
    previous=saved.number
    saved.number=next_number
    saved.url=BASE+'/invoices/'+next_number+'/recovery'
    info=lookup(client, saved,'005','old',Memo='Doorks '+previous)
    assert info['matched'] and not info['conflict']
    assert submit(client, saved,'confirm').is_success
    assert list(numbering._references(saved))==['invoice:'+next_number]
