"""Exercise the office card against temporary jobs, packet files, PDFs and a test-only transport."""
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.routers import moses_action_center as routes
from app.services import pds_materials_deposit, pds_moses_batch as board, pds_billing_outbox as outbox
from test_billing_outbox_809 import ready, approve
from test_board_estimate_812 import estimate, prepare, row, assert_pending
from test_invoice_card_808 import edit_packet
from test_pds_billing_board_725 import invoice
from test_pds_conversation_615 import ctx


def read(req, current):
    ticket = routes.BoardTicket(revision=current['revision'])
    return routes.quick_editor(current['kind'], current['job_id'], ticket, req)


def save(req, current, fields, checks=()):
    payload = routes.QuickEdit(revision=current['revision'], editor=fields, acknowledged=list(checks))
    return routes.save_quick_editor(current['kind'], current['job_id'], payload, req)['row']


def test_batch_source_options_are_explicit_per_invoice(invoice):
    req, job = invoice
    with pytest.raises(ValidationError):
        routes.BoardPrepare(revision='a'*64, use_field_notes='yes')
    with pytest.raises(HTTPException):
        board.prepare(req, 'invoice', job['id'], row(invoice)['revision'], use_field_notes=True)
    original = estimate(invoice)
    ticket = row(invoice)
    with pytest.raises(HTTPException):
        board.prepare(req, 'invoice', job['id'], ticket['revision'], original['number'], use_field_notes=True)
    payload = routes.BoardPrepare(revision=ticket['revision'], use_field_notes=True)
    draft = routes.prepare_ticket('invoice', job['id'], payload, req, personal=True)
    assert draft['independent_version'] == ticket['estimate_version']
    current = row(invoice)
    assert current['can_stage'] and not current['estimate_pending']
    assert 'source_estimate_number' not in draft['editor']
    assert draft['editor']['items'] != original['items']
    estimate(invoice, po_number='SECOND')
    assert_pending(invoice)
    with pytest.raises(HTTPException):
        read(req, row(invoice))
    with pytest.raises(HTTPException):
        save(req, current, {key:draft['editor'][key] for key in board.QUICK_FIELDS})
    assert prepare(invoice) == draft


def test_quick_edits_retain_link_and_metadata_through_one_delivery(ready):
    req, job, _, captured = ready
    case = req, job
    src = estimate(case)
    board.save(req,'invoice',job['id'],row(case)['revision'],{
        'source_estimate_number':src['number'],'terms':src['terms'],'po_number':src['po_number'],
        'items':src['items'],'tax_rate':src['tax_rate']},True)
    original = prepare(case)
    current = row(case)
    editor = read(req,current)['editor']
    assert set(editor) == set(board.QUICK_FIELDS)
    editor['work'] = 'Invoice Includes - Adjusted the entrance.'
    editor['items'][1]['qty'] = 2.5
    editor['items'].append(dict(code='SPR',description='Spring',catalog_part_id='spring-id',
                                kind='part',rate=14.50,qty=1,taxable=True))
    editor['terms'] = 'Net 60'
    updated = save(req,current,editor)
    assert updated['can_stage'] and updated['source_estimate_number']==src['number']
    assert updated['invoice_summary']['terms']=='Net 60'
    assert len(req.app.state.documents_store.list_indexed_documents()) == 1 and not captured
    packet = prepare(case)
    assert packet['save_key']==original['save_key']
    for key in ('customer_id','job_id','completed_by','po_number','source_estimate_number'):
        assert packet['editor'][key]==original['editor'][key]
    preview = outbox.review(req,'invoice',job['id'],'',updated['revision'])
    doc = req.app.state.documents_store.get_document(preview['filename'])
    assert all(doc[k]==v for k,v in editor.items()) and doc['source_estimate_number']==src['number']
    assert preview['totals']==updated['invoice_summary'] and not captured
    with pytest.raises(HTTPException):
        save(req,updated,editor)
    assert approve(req,preview)['sent']
    with pytest.raises(HTTPException):
        approve(req,preview)
    assert len(captured)==1 and captured[0][0]['to']=='ap@example.test'


def test_each_note_requires_review_while_ordinary_save_preserves_holds(invoice):
    req,job = invoice
    prepare(invoice)
    note='Confirm reported part and quantity · W-3'
    current = edit_packet(req,job,note)
    data = read(req,current)
    assert data['checks']==[note]
    fields = data['editor']
    fields['items'].append(dict(code='W-3',kind='part',description='New wheel',qty=2,rate=17,taxable=True))
    with pytest.raises(HTTPException):
        save(req,current,fields,['not the current note'])
    updated = save(req,current,fields)
    assert updated['issues']==[note] and not updated['can_stage']
    final = save(req,updated,fields,[note])
    assert final['can_stage'] and final['issues']==[]
    assert prepare(invoice)['confirmed_lines']==[note]
    assert not req.app.state.documents_store.list_indexed_documents()


@pytest.mark.parametrize('change', ['job','quote','defer','customer_terms','deposit','account','workspace'])
def test_open_editor_rejects_stale_fields_or_changed_authority(invoice, change):
    req, job = invoice
    src = estimate(invoice, terms='100% materials deposit') if change in ('deposit','quote') else None
    prepare(invoice,src['number'] if src else '')
    current = row(invoice)
    fields = read(req,current)['editor']
    fields['terms']='Net 15'
    if change=='job':
        req.app.state.calendar_store.update_job(job['id'],dict(description='Different scope'))
    elif change=='quote':
        req.app.state.documents_store.update_document(src['filename'],{'terms':'Net 90'})
    elif change=='defer':
        board.change_draft(req,'invoice',job['id'],current['revision'],'defer')
    elif change=='customer_terms':
        account = req.app.state.crm_store.list_customers()[0]
        req.app.state.crm_store.list_customers=lambda:[dict(account,payment_terms='Net 60')]
    elif change=='deposit':
        first=pds_materials_deposit.draft(req,src['number'])
        pds_materials_deposit.draft(req,src['number'],first['digest'])
    elif change=='account':
        req.state.auth_user={**req.state.auth_user, 'role':'tech'}
    elif change=='workspace':
        req.session['active_platform']='sdc'
    path = board.packet_path(req,job['id'],'invoice')
    before = path.read_bytes()
    with pytest.raises(HTTPException):
        read(req,current)
    with pytest.raises(HTTPException):
        save(req,current,fields)
    assert path.read_bytes()==before


def test_deposit_already_billed_blocks_readding_materials(invoice):
    req, job = invoice
    src=estimate(invoice,terms='100% materials deposit')
    first=pds_materials_deposit.draft(req,src['number'])
    pds_materials_deposit.draft(req,src['number'],first['digest'])
    original=prepare(invoice,src['number'])
    current=row(invoice)
    fields=read(req,current)['editor']
    assert len(fields['items'])==1
    fields['items'].append(src['items'][0])
    with pytest.raises(HTTPException,match='deposit'):
        save(req,current,fields)
    assert prepare(invoice)==original


@pytest.mark.parametrize('field,value',[
    ('rate',None),('rate',True),('qty',0),('qty',1e300),('description',' '),('taxable','no'),
    ('catalog_part_id',{}),('tax_rate',-1),('tax_rate',101),('tax_rate',False),('terms',''),
    ('work',' '),('source_estimate_number',''),('customer','New account'),('job_id','another-job'),
    ('items',[]),('items',[None]),('number','JS88710'),('send',True),('completed_by','Not the author'),
])
def test_unusable_charges_and_identity_overrides_cannot_replace_a_draft(invoice,field,value):
    req,job = invoice
    original=prepare(invoice)
    current=row(invoice)
    fields=read(req,current)['editor']
    target=fields['items'][0] if field in ('rate','qty','description','taxable','catalog_part_id') else fields
    target[field]=value
    with pytest.raises(HTTPException) as err:
        save(req,current,fields)
    assert err.value.status_code==422
    assert prepare(invoice)==original


def test_concurrent_editors_only_one_wins(invoice):
    req,_=invoice
    prepare(invoice)
    current=row(invoice)
    editor=read(req,current)['editor']
    def attempt(terms):
        try:
            return save(req,current,dict(editor,terms=terms))['invoice_summary']['terms']
        except HTTPException as exc:
            assert exc.status_code==409
    with ThreadPoolExecutor(2) as pool:
        winners = [v for v in pool.map(attempt,['Net 45','Net 90']) if v]
    assert winners==[prepare(invoice)['editor']['terms']]
    assert not req.app.state.documents_store.list_indexed_documents()
