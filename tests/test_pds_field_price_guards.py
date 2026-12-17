"""Field access checks at API and saved-mail boundaries, including role changes."""
from datetime import date
import json
from uuid import uuid4

from fastapi import HTTPException
import pytest

from app.routers import addresses, employees, pds_office_reports as reports, pds_qbwc
from app.services import moses_pds_document_email as delivery, pds_address_tax as tax
from app.services import pds_business_mail as mail, pds_mail_workspace as workspace
from app.services import pds_quickbooks_bridge as qb
from app.services import pds_center_access as center
from app.services.pds_roles import effective_role
from test_pds_conversation_615 import ctx


def change_role(req, account, effective=None):
    req.state.auth_user['role'] = account
    req.state.auth_role = effective or effective_role(account)


def forbidden(call, *args, **kwargs):
    with pytest.raises(HTTPException) as error:
        call(*args, **kwargs)
    assert error.value.status_code == 403


@pytest.mark.parametrize('role', ['admin', 'lead', 'tech', 'hybrid', 'field', 'unknown'])
def test_field_cannot_fetch_tax_or_quickbooks_even_after_office_pin(ctx, role, monkeypatch):
    req, _ = ctx
    req.session['pds_office_report_user'] = req.state.auth_user['id']
    req.session['accounting_pin_user'] = req.state.auth_user['id']
    monkeypatch.setattr(tax, 'lookup', lambda *_: pytest.fail('Unauthorized tax lookup'))
    for effective in (effective_role(role), 'office_admin'):
        change_role(req, role, effective)
        forbidden(addresses.pds_service_tax, addresses.ServiceTaxLookup(address='450 N St'), req)
        forbidden(reports.sales_tax, req, month='2026-12')
        forbidden(reports.sales_tax_csv, req, month='2026-12')
        forbidden(pds_qbwc.receivables_tax, req)
        forbidden(pds_qbwc.estimate_headers, req)
        forbidden(qb._admin, req)
        forbidden(center.require, req)


@pytest.mark.parametrize('active', [False, True])
def test_roster_preserves_assignment_without_imported_payroll(ctx, active):
    req, _ = ctx
    req.app.state.require_key = lambda key, request: request.state.auth_role
    req.app.state.employees_store.list()[0].update(
        payroll={'salary': 7777}, hourly_rate=88, scheduling_profile={'cost': 80})
    def employee():
        return next(item for item in employees.list_employees(req, None, active)['items'] if item['id'] == 'd')

    assert employee()['hourly_rate'] == 88
    for role in ('tech', 'lead', 'hybrid'):
        change_role(req, role)
        row = employee()
        assert row['name'] == 'Drew Hill' and row['login_user_id'] == 'u-d'
        assert not {'payroll', 'hourly_rate', 'scheduling_profile'}.intersection(row)


@pytest.mark.parametrize('role', ['lead', 'hybrid'])
def test_field_mail_omits_financial_messages_even_for_former_sender(ctx, role):
    req, _ = ctx
    actor = req.state.auth_user['id']
    day = date(2026, 7, 31)
    at = '2026-07-31T16:00:00Z'
    mail.folder(req).mkdir(parents=True)
    def stored(**extra):
        ident = uuid4().hex
        row = dict(id=ident, subject='Visit follow-up', to=[], cc=[], status='submitted',
                   updated_at=at, version=1, sent_by=actor, **extra)
        mail.path_for(req, ident).write_text(json.dumps(row))
        return ident

    regular = stored(body='Please confirm the two panels.')
    restricted = [stored(invoice_reminder={'number': 'JS99000'}), stored(estimate_file='quote.pdf'),
                  stored(body='Balance due $123.55'), stored(sent_text='Charge: 500')]
    delivery._save(delivery._file(req), [dict(
        requested_by=actor, decided_by=actor, completed_at=at, state='sent',
        snapshot=dict(kind='estimate', text='Total $579', subject='Estimate'))])
    assert len(mail.history(req)) == 5
    assert len(workspace.activity(req, day, day)) == 6
    change_role(req, role)
    assert [row['id'] for row in mail.history(req)] == [regular]
    assert mail.load(req, regular)['body'] == 'Please confirm the two panels.'
    assert [row['body'] for row in workspace.activity(req, day, day)] == ['Please confirm the two panels.']
    for ident in restricted:
        forbidden(mail.load, req, ident)
        forbidden(mail.submit, req, ident, 1)
        forbidden(mail.save, req, ident, mail.Draft(version=1))
    draft = mail.Draft(body='Please confirm the two panels.')
    forbidden(mail.save, req, uuid4().hex, draft, estimate_file='quote.pdf')
    forbidden(mail.save, req, uuid4().hex, draft, reminder={'number': 'JS99000'})


def test_directory_and_existing_intake_match_keep_only_field_contact_information(ctx, tmp_path):
    from app.routers import crm
    from app.services.address_store import AddressStore
    from app.services.crm_store import CRMStore

    req, _ = ctx
    store = req.app.state.crm_store = CRMStore(tmp_path)
    sites = req.app.state.address_store = AddressStore(tmp_path)
    customer = store.create_customer(dict(company_name='Visit Co', payment_terms='Net 30',
                                          notes='Ask for Alex.\nTotal: $758'))
    site = dict(company_name='Visit Co', customer_id=customer['id'], address='1 Test Rd')
    sites.create({**site, 'notes': 'East entry · labor charge $75'})
    source = store._load_items(store.customers_path)
    source[0]['rates'] = {'weekend': 888}
    store._save_items(store.customers_path, source)
    change_role(req, 'hybrid')
    [row] = crm.list_customers(req)['items']
    assert row['notes'] == 'Ask for Alex.'
    assert 'rates' not in row and 'payment_terms' not in row
    assert crm.intake_customer(req, crm.CustomerCreate(company_name='Visit Co'))['item'] == row
    intake = crm.intake_contact(req, crm.ContactCreate(company_name='Visit Co', name='Alex'))
    assert intake['customer'] == row
    assert intake['item']['name'] == 'Alex'
    [address] = addresses.list_addresses(req, '', 10, False, True)['items']
    assert address['notes'] == 'East entry' and address['address'] == '1 Test Rd'
    assert addresses.create_address(req, addresses.AddressCreate(**site))['item']['notes'] == 'East entry'
    assert crm.customer_locations(customer['id'], req)['items'][0]['notes'] == 'East entry'
    change_role(req, 'office')
    [row] = crm.list_customers(req)['items']
    assert row['rates'] == {'weekend': 888} and row['payment_terms'] == 'Net 30'
    assert '$758' in row['notes'] and '$75' in crm.customer_locations(customer['id'], req)['items'][0]['notes']
