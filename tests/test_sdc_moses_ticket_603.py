"""Moses reads authoritative SDC order links without mutating business records."""
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.routers.doorks_assistant import Message, _execute_sdc_tool, chat


def request(tmp_path, platform='sdc', role='office_admin'):
    return SimpleNamespace(
        state=SimpleNamespace(auth_user={'id':'admin'}, auth_role=role),
        session={'active_platform':platform},
        app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path)))


def test_exact_ticket_context_keeps_documents_and_amount_unknowns(tmp_path):
    folder=tmp_path/'business_workspaces'/'sdc'
    folder.mkdir(parents=True)
    (folder/'orders.json').write_text(json.dumps([
        {'id':'order-a','ref':'A-100','customer':'Oak House','item':'Rattan door','status':'Open'},
        {'id':'order-b','ref':'B-100','customer':'Oak House','item':'Second door','status':'Shipped'}]))
    (folder/'estimates_invoices.json').write_text(json.dumps([
        {'id':'invoice-a','document_type':'Invoice','document_number':'INV-00001','source_order_id':'order-a','total':'120.00'},
        {'id':'invoice-b','document_type':'Invoice','document_number':'INV-00002','source_order_id':'order-b','total':'900.00'}]))
    before={str(p):p.read_bytes() for p in tmp_path.rglob('*.json')}
    context=_execute_sdc_tool(request(tmp_path),'get_order_ticket_context',{'order_id':'order-a'})
    assert context['read_only'] and context['workspace']=='sdc'
    assert [row['id'] for row in context['documents']]==['invoice-a']
    assert context['document_counts']['invoice']==1
    assert 'payment received' in ' '.join(context['review_items'])
    for order_id, included, excluded in [('order-a','INV-00001','INV-00002'), ('order-b','INV-00002','INV-00001')]:
        question = f'Review saved SDC order Oak House (exact order ID: {order_id}). Identify missing information.'
        result = chat(Message(message=question),request(tmp_path))
        assert result['read_only'] and included in result['answer'] and excluded not in result['answer']
        assert 'Unverified' in result['answer'] and 'Oak House' in result['answer']
    missing = chat(Message(message='Review saved SDC order A-100 (exact order ID: missing).'),request(tmp_path))
    assert "couldn't find" in missing["answer"] and "INV-" not in missing["answer"]
    assert before=={str(p):p.read_bytes() for p in tmp_path.rglob('*.json')}


@pytest.mark.parametrize('platform,role',[('pds','office_admin'),('doorks','office_admin'),('sdc','tech'),('sdc','office')])
def test_order_context_does_not_bypass_workspace_or_role(tmp_path,platform,role):
    with pytest.raises(HTTPException) as error:
        _execute_sdc_tool(request(tmp_path,platform,role),'get_order_ticket_context',{'order_id':'order-a'})
    assert error.value.status_code==403
    assert not list(tmp_path.rglob('*.json'))


def test_ambiguous_or_missing_identifier_is_not_guessed(tmp_path):
    req=request(tmp_path)
    for args in ({'query':'Oak House'},{'order_id':'a','platform':'pds'},{'order_id':3},{'order_id':''}):
        assert 'error' in _execute_sdc_tool(req,'get_order_ticket_context',args)
    with pytest.raises(HTTPException) as error:
        _execute_sdc_tool(req,'get_order_ticket_context',{'order_id':'missing'})
    assert error.value.status_code==404
