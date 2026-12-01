"""Read-only office search, finance boundaries and saved work coordination."""
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException

from app.services import moses_pds_office_613 as office
from app.services import moses_pds_workplans_613 as plans


def write(root, name, data):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))
    return path


def request(root, *, unlocked=False, actor='office-a', role='office_admin', platform='pds'):
    today = datetime.now(ZoneInfo('America/Los_Angeles')).strftime('%Y-%m-%d')
    job_path = write(root, 'calendar_jobs.json', {'jobs': [
        {'id': 'job-a', 'job_number': '1126-613', 'customer': 'Example Customer',
         'address': '123 Example St', 'status': 'To Be Quoted', 'date': today,
         'approved': False, 'job_notes': 'PRIVATE-NOTES', 'completion_forms': []},
        {'id': 'job-b', 'job_number': '1126-614', 'customer': 'Other Customer', 'status': 'To Be Invoiced'}]})
    customer_path = write(root, 'customers_db.json', {'items': [
        {'id': 'customer-a', 'company_name': 'Example Customer LLC', 'email': 'office@example.test',
         'notes': 'SECRET-NOTES', 'bank_account': 'SECRET-BANK'}]})
    contact_path = write(root, 'contacts_db.json', {'items': [
        {'id': 'contact-a', 'company_name': 'Example Customer LLC', 'name': 'Example Person',
         'customer_id': '', 'email': 'contact@example.test', 'private_notes': 'SECRET-NOTES'}]})
    doc_path = write(root, 'documents_index.json', {'items': [
        {'filename': 'RE00613.pdf', 'number': 'RE00613', 'type': 'estimate', 'job_id': 'job-a',
         'customer': 'Example Customer', 'total': 600, 'file_path': '/private/SECRET', 'work': 'PRIVATE-WORK'}]})
    write(root, 'pds_suppliers/records.json', [
        {'id': 'vendor-a', 'name': 'Home Depot', 'email': 'desk@example.test', 'tax_id_last4': 'SECRET-TAX'},
        {'id': 'vendor-archived', 'name': 'Old Supplier', 'supplier_archived': True}])
    write(root, 'pds_purchase_orders/records.json', [
        {'id': 'po-a', 'po_number': 'PO-00613', 'vendor': 'Home Depot', 'job_id': 'job-a',
         'status': 'Draft', 'total': '50.00', 'notes': 'PRIVATE-PO'}])
    write(root, 'receipts/receipts.json', [
        {'id': 'receipt-a', 'vendor': 'Home Depot', 'amount': 50, 'authorized': False,
         'file': '/private/SECRET', 'card_number': 'SECRET-CARD'}])
    timecard_path = write(root, 'time_cards.json', {'items': [
        {'id': 'tc-a', 'date': today, 'supervisor_approved': False, 'salary': 900000, 'name': 'PRIVATE-EMPLOYEE'},
        {'id': 'tc-b', 'date': today, 'supervisor_approved': True}]})
    def forbidden(*args, **kwargs):
        raise AssertionError('Legacy mutating getter must not be called')
    state = SimpleNamespace(data_dir=root,
        calendar_store=SimpleNamespace(path=job_path, list_jobs=forbidden, get_job=forbidden),
        crm_store=SimpleNamespace(customers_path=customer_path, contacts_path=contact_path, list_customers=forbidden),
        documents_store=SimpleNamespace(index_path=doc_path, list_documents=forbidden),
        timecards_store=SimpleNamespace(path=timecard_path, list=forbidden))
    session = {'active_platform': platform}
    if unlocked:
        session['accounting_pin_user'] = actor
    return SimpleNamespace(state=SimpleNamespace(auth_user={'id': actor}, auth_role=role), session=session,
                           app=SimpleNamespace(state=state))


def snapshot(root):
    return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob('*') if path.is_file()}


def test_office_overview_is_read_only_and_uses_saved_queues(tmp_path):
    req = request(tmp_path)
    before = snapshot(tmp_path)
    report = office.overview(req)
    assert report['work_queues']['queues']['needs_quote']['count'] == 1
    assert report['work_queues']['queues']['needs_invoice']['count'] == 1
    assert report['schedule']['count'] == 1
    assert report['timecards']['pending_approval'] == 1
    assert report['timecards']['approved'] == 1
    assert report['accounting']['locked'] and report['collections']['receipts']['locked']
    encoded = json.dumps(report)
    for private in ('SECRET', 'PRIVATE-NOTES', 'PRIVATE-WORK', 'PRIVATE-EMPLOYEE', 'salary'):
        assert private not in encoded
    assert before == snapshot(tmp_path)


def test_search_and_exact_detail_exclude_private_fields(tmp_path):
    req = request(tmp_path)
    result = office.search_records(req, 'customers', 'Example LLC')
    assert result['matching_count'] == 1
    record = office.record_detail(req, 'customers', result['matches'][0]['id'])['record']
    assert record['email'] == 'office@example.test'
    assert 'notes' not in record and 'bank_account' not in record
    docs = office.search_records(req, 'documents', 'RE00613')
    assert docs['matches'][0]['id'] == 'RE00613.pdf'
    assert 'file_path' not in docs['matches'][0]
    assert office.search_records(req, 'suppliers', 'Old')['matching_count'] == 0
    with pytest.raises(HTTPException) as exc:
        office.record_detail(req, 'customers', 'customer-other')
    assert exc.value.status_code == 404
    with pytest.raises(HTTPException) as exc:
        office.search_records(req, 'payroll', 'all')
    assert exc.value.status_code == 403


def test_missing_and_corrupt_sources_are_unavailable_not_zero(tmp_path):
    req = request(tmp_path)
    (tmp_path / 'pds_purchase_orders/records.json').unlink()
    (tmp_path / 'contacts_db.json').write_text('{corrupt')
    before = snapshot(tmp_path)
    report = office.overview(req)
    assert report['collections']['purchase_orders']['count'] is None
    assert report['collections']['contacts']['available'] is False
    assert office.search_records(req, 'purchase_orders', 'Home')['matching_count'] is None
    assert before == snapshot(tmp_path)


def test_financial_summary_keeps_pin_manual_and_source_totals_separate(tmp_path):
    req = request(tmp_path, unlocked=True)
    write(tmp_path, 'accounting/receivables.json', [
        {'id': 'ar-a', 'customer': 'Example', 'invoice_total': 1000, 'paid_amount': 250}])
    write(tmp_path, 'accounting_ledger/pds/bills.json', [
        {'id': 'bill-a', 'supplier': 'Home Depot', 'bill_number': 'HD123', 'amount': '100.00', 'status': 'Open'}])
    write(tmp_path, 'accounting_ledger/pds/payments.json', [
        {'id': 'payment-a', 'direction': 'sent', 'reference_id': 'HD123', 'party': 'Home Depot', 'amount': '25.00'},
        {'id': 'payment-b', 'direction': 'received', 'reference_id': 'JS123', 'party': 'Example', 'amount': '250.00'}])
    before = snapshot(tmp_path)
    report = office.overview(req)
    assert report['accounting']['receivables']['recorded_balance'] == '750'
    assert report['accounting']['bills']['recorded_balance'] == '75.00'
    assert report['accounting']['payments']['verification'] == 'Manual entries; unverified'
    assert report['collections']['receipts']['count'] == 1
    assert report['accounting']['bank_verified'] is False
    assert 'Uploaded receipts are not posted expenses' in report['accounting']['note']
    assert before == snapshot(tmp_path)
    req.session.pop('accounting_pin_user')
    assert office.search_records(req, 'receipts', 'Home')['locked']
    with pytest.raises(HTTPException) as exc:
        office.record_detail(req, 'receipts', 'receipt-a')
    assert exc.value.status_code == 403


def test_invalid_finance_is_not_coerced_into_zero(tmp_path):
    req = request(tmp_path, unlocked=True)
    write(tmp_path, 'accounting/receivables.json', [{'invoice_total': 'NaN', 'paid_amount': 0}])
    assert office.overview(req)['accounting']['receivables']['available'] is False


@pytest.mark.parametrize('role,platform', [('tech', 'pds'), ('office_admin', 'sdc'), ('office', 'pds')])
def test_office_and_plans_preserve_scope_permissions(tmp_path, role, platform):
    req = request(tmp_path, role=role, platform=platform)
    before = snapshot(tmp_path)
    for call in (lambda: office.overview(req), lambda: office.search_records(req, 'jobs', 'Example'),
                 lambda: plans.create_plan(req, 'Office plan', [{'title': 'Review job', 'kind': 'review'}])):
        with pytest.raises(HTTPException) as exc:
            call()
        assert exc.value.status_code == 403
    assert before == snapshot(tmp_path)


def test_plans_persist_and_retry_reuses_without_business_changes(tmp_path):
    req = request(tmp_path)
    before = snapshot(tmp_path)
    assert plans.list_plans(req)['count'] == 0
    assert before == snapshot(tmp_path)
    steps = [{'title': 'Draft the exit-device estimate', 'kind': 'estimate', 'job_id': 'job-a'},
             {'title': 'Review completed work for billing', 'kind': 'invoice', 'job_id': 'job-b'}]
    first = plans.create_plan(req, 'Office follow-through', steps)
    second = plans.create_plan(req, 'Office follow-through', steps)
    assert first['created'] is True and second['created'] is False
    assert first['plan']['id'] == second['plan']['id']
    assert all(step['status'] == 'needs_review' for step in first['plan']['steps'])
    assert first['executed'] is False and first['plan']['external_execution'] is False
    assert plans.get_plan(req, first['plan']['id'])['plan']['title'] == 'Office follow-through'
    assert plans.list_plans(req)['count'] == 1
    assert req.state.moses_work_plans[0]['id'] == first['plan']['id']
    after = snapshot(tmp_path)
    for name, data in before.items():
        assert after[name] == data
    req.state.auth_user = {'id': 'other-admin'}
    assert plans.list_plans(req)['count'] == 0
    with pytest.raises(HTTPException):
        plans.get_plan(req, first['plan']['id'])


def test_plan_rejects_model_done_flags_and_unknown_jobs(tmp_path):
    req = request(tmp_path)
    with pytest.raises(HTTPException):
        plans.create_plan(req, 'Unsafe plan', [{'title': 'Email customer', 'kind': 'customer_message', 'done': True}])
    with pytest.raises(HTTPException):
        plans.create_plan(req, 'Unknown job', [{'title': 'Draft invoice', 'kind': 'invoice', 'job_id': 'invented'}])
    assert not plans._path(req).exists()


def test_attach_verified_draft_requires_correct_kind_job_and_version(tmp_path, monkeypatch):
    req = request(tmp_path)
    first = plans.create_plan(req, 'Estimate follow-through', [
        {'title': 'Draft estimate', 'kind': 'estimate', 'job_id': 'job-a'}])['plan']
    result_id = 'a' * 32
    draft = {'id': result_id, 'document_type': 'estimate', 'job_id': 'job-a', 'state': 'draft',
             'missing_fields': ['Labor hours']}
    from app.services import moses_pds_document_drafts_613 as documents
    monkeypatch.setattr(documents, 'get_draft', lambda request, identifier: {'draft': dict(draft)})
    step_id = first['steps'][0]['id']
    updated = plans.attach_result(req, first['id'], 1, step_id, 'document_draft', result_id)['plan']
    assert updated['steps'][0]['status'] == 'draft_saved'
    assert updated['steps'][0]['result']['missing_fields'] == ['Labor hours']
    assert updated['version'] == 2
    with pytest.raises(HTTPException) as exc:
        plans.attach_result(req, first['id'], 1, step_id, 'document_draft', result_id)
    assert exc.value.status_code == 409
    draft['job_id'] = 'job-b'
    with pytest.raises(HTTPException) as exc:
        plans.attach_result(req, first['id'], 2, step_id, 'document_draft', result_id)
    assert exc.value.status_code == 409
    assert plans.get_plan(req, first['id'])['plan']['steps'][0]['status'] == 'needs_review'
    draft['job_id'] = 'job-a'
    draft['document_type'] = 'invoice'
    with pytest.raises(HTTPException):
        plans.attach_result(req, first['id'], 2, step_id, 'document_draft', result_id)
    with pytest.raises(HTTPException):
        plans.attach_result(req, first['id'], 2, step_id, 'completed', result_id)


def test_message_receipt_is_rechecked_and_never_promises_delivery(tmp_path):
    req = request(tmp_path)
    plan = plans.create_plan(req, 'Customer follow-up', [
        {'title': 'Prepare an update for the customer', 'kind': 'customer_message', 'job_id': 'job-a'}])['plan']
    result_id = 'b' * 32
    path = tmp_path / 'pds_schedule_notifications/approvals.sqlite3'
    path.parent.mkdir()
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE proposals(id TEXT PRIMARY KEY,job_id TEXT,status TEXT)')
        db.execute('INSERT INTO proposals VALUES(?,?,?)', (result_id, 'job-a', 'pending'))
    step_id = plan['steps'][0]['id']
    saved = plans.attach_result(req, plan['id'], 1, step_id, 'schedule_email', result_id)['plan']
    assert saved['steps'][0]['status'] == 'awaiting_approval'
    with sqlite3.connect(path) as db:
        db.execute('UPDATE proposals SET status=? WHERE id=?', ('submitted', result_id))
    refreshed = plans.get_plan(req, plan['id'])['plan']['steps'][0]
    assert refreshed['status'] == 'execution_recorded'
    assert refreshed['result']['delivered'] is False
    assert 'does not establish customer delivery' in refreshed['result']['note']


def test_workplan_corruption_stops_without_replacement(tmp_path):
    req = request(tmp_path)
    path = plans._path(req)
    path.parent.mkdir(parents=True)
    path.write_text('not json')
    with pytest.raises(HTTPException) as exc:
        plans.create_plan(req, 'Review billing', [{'title': 'Inspect saved invoices', 'kind': 'review'}])
    assert exc.value.status_code == 503 and path.read_text() == 'not json'


def test_capabilities_are_honest_about_actions_and_payroll(tmp_path):
    req = request(tmp_path)
    result = office.capabilities(req)
    assert result['external_execution_from_chat'] is False
    assert result['payroll_details_exposed'] is False
    assert 'receipts' in result['read_only_collections']
    assert result['drafts'] == ['estimate', 'invoice', 'purchase_order']


def test_filed_document_requires_verified_link_and_never_implies_sent(tmp_path, monkeypatch):
    req = request(tmp_path)
    plan = plans.create_plan(req, 'File estimate', [
        {'title': 'Save reviewed estimate', 'kind': 'estimate', 'job_id': 'job-a'}])['plan']
    result_id = 'c' * 32
    draft = {'id': result_id, 'document_type': 'estimate', 'job_id': 'job-a', 'state': 'filed',
             'missing_fields': [], 'saved_document': {'id': 'RE00613.pdf', 'number': 'RE00613',
             'document_type': 'estimate', 'job_id': 'job-a', 'verified': True}}
    from app.services import moses_pds_document_drafts_613 as documents
    monkeypatch.setattr(documents, 'get_draft', lambda *args: {'draft': draft})
    saved = plans.attach_result(req, plan['id'], 1, plan['steps'][0]['id'], 'document_draft', result_id)['plan']['steps'][0]
    assert saved['status'] == 'document_saved'
    assert saved['result']['saved_document']['number'] == 'RE00613'
    assert 'delivery needs separate verification' in saved['result']['note']
    draft['saved_document']['verified'] = False
    assert plans.get_plan(req, plan['id'])['plan']['steps'][0]['status'] == 'needs_review'


def test_job_update_execution_requires_exact_verified_receipt(tmp_path, monkeypatch):
    req = request(tmp_path)
    plan = plans.create_plan(req, 'Dispatch update', [
        {'title': 'Review assignment change', 'kind': 'job_update', 'job_id': 'job-a'}])['plan']
    result_id = 'd' * 32
    proposal = {'record_id': 'job-a', 'state': 'executed', 'receipt': {'state': 'executed'}}
    from app.services import moses_pds_job_actions_613 as actions
    monkeypatch.setattr(actions, 'get_proposal', lambda *args: {'executed': True, 'proposal': proposal})
    saved = plans.attach_result(req, plan['id'], 1, plan['steps'][0]['id'], 'job_update', result_id)['plan']['steps'][0]
    assert saved['status'] == 'needs_review' and saved['result']['executed'] is False
    proposal['receipt'] = {'executed': True, 'state': 'executed', 'proposal_id': result_id, 'record_id': 'job-a'}
    refreshed = plans.get_plan(req, plan['id'])['plan']['steps'][0]
    assert refreshed['status'] == 'execution_recorded' and refreshed['result']['executed'] is True
