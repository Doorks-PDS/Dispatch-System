"""Regression cases for the customer-facing work scope and AP review."""
from app.routers import documents
from app.services.pds_invoice_description import invoice_description

def front_entry():
    common = dict(door_type='Herculite Door', form_date='2026-12-02', time_in='09:00', time_out='13:30')
    return dict(doc_type='invoice', status='Complete', completion_forms=[
        dict(common, technician_name='Tech One', door_location='Front entry pair osli left door',
             tech_notes='Arrived on site got access, then took door off and statr e d removing rail and it started down pouring, moved everything inside and keep going till door was completed.',
             parts_used='1 rockite and shimes and lube', additional_recommendations='N9ne'),
        dict(common, technician_name='Tech Two', door_location='Main entry LSLI herc door',
             tech_notes='Arrived onsite but got no response from contact until office was able to get a hold of someone. We had to coordinate a plan if it would rain to work be able to work in the lobby. We had to wait to get busy entrance closed off then took door off and set it in saw horses to take off top rain which was set in concrete. It took us time to take off rail and all the set concrete in the rail. Then we set up to stand door on even ground and set the door in the fresh rockite and aligned door in new position and cleaned up while it set. We cleaned up the door of the concrete and set the door back up and rested the door until we found good alignment with the side light and its pairing door. Job completed.',
             additional_recommendations='None')])

def proposal():
    return dict(doc_type='estimate',completion_forms=[
        dict(door_location='Main entrance', door_type='Automatic door',
             tech_notes='Adjusted the sweep and tested the automatic door.',
             additional_recommendations='None.'),
        dict(door_location='Rear staff entrance', door_type='Storefront door',
             recommendations='Recommend replacing (1x) leaking surface-mounted closer. Adjust sweep and latch speeds after installation.')])

def test_repair_and_proposal_use_separate_field_evidence():
    text = invoice_description(front_entry())[0]
    assert 'had to wait' not in text.lower() and text.count('Invoice Includes -') == 1
    for detail in ('top rail','old setting cement','fresh Rockite','sidelight','other door in the pair'):
        assert detail in text
    assert text.endswith('***** JOB COMPLETE *****')
    assert 'tested' not in text.lower() and 'rain' not in text.lower()
    text = documents.generate_description_from_data(proposal())
    assert 'Rear staff entrance' in text and 'replace (1x) leaking' in text.lower()
    assert 'Main entrance' not in text and 'tested' not in text.lower()
    assert '1-3 weeks' in text

def test_unknown_scope_stays_blank_and_failures_remain():
    vague=dict(doc_type='estimate',completion_forms=[dict(door_location='Lobby',recommendations='N9ne')])
    assert not documents.generate_description_from_data(vague).strip()
    failed=dict(doc_type='invoice',completion_forms=[dict(door_location='Rear entry',door_type='Automatic door',
        tech_notes='Arrived onsite. Inspected the operator. It failed to open fully. Could not complete the repair.')])
    text=invoice_description(failed)[0]
    assert 'failed to open fully' in text and 'Could not complete' in text and 'JOB COMPLETE' not in text

from fastapi import HTTPException
import pytest
from app.services.crm_store import CRMStore
from app.services import moses_pds_document_email as delivery
from test_moses_document_email_format_608 import make_context


def test_invoice_customer_confirmation_is_scoped_and_handles_an_empty_mailbox(make_context, tmp_path, monkeypatch):
    monkeypatch.setenv('DOORKS_DATA_DIR', str(tmp_path/'records'))
    ctx = make_context('invoice')
    crm = ctx.request.app.state.crm_store = CRMStore(tmp_path)
    account = crm.create_customer({'company_name':ctx.doc['customer'], 'invoice_cc':'billing-copy@example.test'})
    customer_id = ctx.job['customer_id'] = account['id']
    ctx.job['contact_email'] = ''
    def review():
        return delivery.preview(ctx.request, 'invoice', ctx.number)
    assert review()['to_recipients'] == []
    assert review()['billing_review']['can_save']
    assert not review()['billing_review']['confirmed']
    def save(identifier, email, expected=''):
        return delivery.confirm_billing(ctx.request, ctx.number, identifier, email, expected)
    with pytest.raises(HTTPException) as other:
        save('another-customer','ap@example.test')
    assert other.value.status_code == 409
    save(customer_id,'ap@example.test')
    assert review()['billing_review']['confirmed']
    assert 'billing-copy@example.test' in review()['cc_recipients']
    with pytest.raises(HTTPException) as stale:
        save(customer_id,'stale@example.test')
    assert stale.value.status_code == 409
    ctx.job['invoice_email'] = 'one-site@example.test'
    site = review()
    assert site['to_recipients'] == ['one-site@example.test']
    assert not site['billing_review']['confirmed'] and not site['billing_review']['can_save']
    with pytest.raises(HTTPException) as restricted:
        save(customer_id,'one-site@example.test','ap@example.test')
    assert restricted.value.status_code == 409
    ctx.request.state.auth_role = 'tech'
    with pytest.raises(HTTPException) as denied:
        save(customer_id,'new@example.test','ap@example.test')
    assert denied.value.status_code == 403
    assert crm.list_customers()[-1]['invoice_email'] == 'ap@example.test'
