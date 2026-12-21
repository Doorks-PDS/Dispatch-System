"""Verify two-way customer correspondence with no changes to sales records."""
import pytest
from fastapi import HTTPException
from app.routers import pds_moses_center as center,sdc_accounting as routes,sdc_order_documents as orders, workspaces
from app.services import sdc_mail_intake as inbox
from test_pds_conversation_615 import ctx
from test_sdc_atlas_inbox_772 import req


def seed(req,mode):
    customer=dict(id='customer',email='owner@example.test',name='Example')
    order=dict(id='order',ref='SD-321',customer_id='customer',status='In production')
    other=dict(order,id='other',ref='SD-322')
    if mode=='numeric street':order['ref']='321'
    if mode=='duplicate reference':other['ref']=order['ref']
    if mode=='duplicate id':other['id']=order['id']
    if mode=='different address':order['customer_email']='different@example.test'
    customers=[customer,dict(customer,id='duplicate')] if mode=='duplicate contact' else [customer]
    path=workspaces.location(req,'sdc','orders')
    workspaces.save(path,[order,other])
    workspaces.save(workspaces.location(req,'sdc','customers'),customers)
    return path


@pytest.mark.parametrize('mode',[
    'forward','direct','unverified','unknown order','different address','duplicate contact',
    'duplicate reference','duplicate id','conflicting subject','wrong sender','spoof','trash','no reference','numeric street',
])
def test_atlas_and_order_recheck_authorization_in_both_directions(req,mode):
    path=seed(req,mode)
    before=path.read_bytes()
    body='Please update us on order SD-321.'
    sender='owner@example.test' if mode!='wrong sender' else 'stranger@example.test'
    subject='Shipping status'
    if mode=='no reference':body='Any updates?'
    if mode=='numeric street':body='Any updates for 321 Example Way?'
    if mode=='unknown order':body='Where is order SD-333?'
    if mode=='conflicting subject':subject='Order SD-322'
    if mode in ('forward','spoof'):
        body='From: Owner <owner@example.test>\nSubject: Shipping status\n\n'+body
        subject='Fwd: '+subject
        sender='office@example.test' if mode=='forward' else 'other@example.test'
    ident=inbox.ingest(req,'source',center.Input(subject=subject,body=body,sender=sender),[],[],
                       automatic=True if mode=='forward' else False if mode=='unverified' else 'direct')
    if mode=='trash':inbox.file_ticket(req,ident,'Trash',1)
    ticket=routes.mail_ticket(req,ident)
    found=mode in ('forward','direct')
    assert ticket.get('customer_order')==(dict(id='order',number='SD-321') if found else None)
    if mode!='duplicate id':
        linked=orders.ticket('order',req)['atlas_messages']
        assert [r['id'] for r in linked]==([ident] if found else [])
        assert orders.ticket('other',req)['atlas_messages']==[]
    assert path.read_bytes()==before
    with inbox.database(req) as db:
        assert not db.execute('SELECT 1 FROM replies').fetchone()
    req.state.auth_role='office'
    with pytest.raises(HTTPException) as error:orders.ticket('order',req)
    assert error.value.status_code==403
    req.state.auth_role='office_admin'
    req.session['active_platform']='pds'
    with pytest.raises(HTTPException) as error:routes.mail_ticket(req,ident)
    assert error.value.status_code==403
