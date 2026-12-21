"""609: read-only combined PDS estimate/invoice activity, using synthetic files."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from app.routers.moses_pds_document_email import router
from app.services import pds_document_activity as activity


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    from app.services import moses_email_transport

    def forbidden(*args, **kwargs):
        pytest.fail('A read-only activity report cannot call a mutating getter or send email')

    monkeypatch.setattr(moses_email_transport, 'send_resend_attachment', forbidden)
    monkeypatch.setattr(moses_email_transport, 'urlopen', forbidden)
    files = {
        'documents': tmp_path / 'documents_index.json',
        'jobs': tmp_path / 'calendar_jobs.json',
        'approvals': tmp_path / 'document_approvals.json',
        'users': tmp_path / 'users.json',
        'sends': tmp_path / 'moses_pds_document_delivery_actions.json',
        'events': tmp_path / 'moses_resend_delivery_events.json',
    }
    folder = tmp_path / 'documents'
    folder.mkdir()
    docs, jobs, sends, events, approvals = [], [], [], [], {}
    users = [{'id': 'user-jason', 'username': 'jason', 'name': 'Jason Brewster',
              'password_hash': 'do-not-return-this', 'email': 'private@example.test'}]
    state = SimpleNamespace(
        data_dir=tmp_path,
        documents_store=SimpleNamespace(index_path=files['documents'], dir=folder,
                                        list_documents=forbidden),
        calendar_store=SimpleNamespace(path=files['jobs'], list_jobs=forbidden),
        document_approvals_store=SimpleNamespace(path=files['approvals'], get_all=forbidden),
        users_store=SimpleNamespace(path=files['users'], list_users=forbidden,
                                    get_by_id=forbidden),
    )
    request = SimpleNamespace(session={'active_platform': 'pds'},
        state=SimpleNamespace(auth_role='office_admin', auth_user={'id': 'user-jason'}),
        app=SimpleNamespace(state=state))

    def save():
        payloads = {'documents': {'version': 5, 'items': docs},
                    'jobs': {'version': 3, 'jobs': jobs},
                    'approvals': {'version': 1, 'items': approvals},
                    'users': {'version': 1, 'items': users},
                    'sends': sends, 'events': events}
        for key, payload in payloads.items():
            files[key].write_text(json.dumps(payload))

    def add(kind='estimate', number='RE00609', employee='Jason Brewster',
            created='2026-11-10T18:00:00+00:00'):
        doc = {'type': kind, 'number': number, 'filename': number + '.pdf',
               'customer': 'Example Customer', 'job_id': 'job-' + number,
               'job_number': '1126-' + number, 'completed_by': employee,
               'created_at': created, 'date': '2026-11-10'}
        job = {'id': doc['job_id'], 'job_number': doc['job_number'],
               'customer': doc['customer'], 'address': '123 Test Street',
               'date': '2026-09-01', 'status': 'Quote Sent',
               'estimate_number': number if kind == 'estimate' else '',
               'invoice_number': number if kind == 'invoice' else ''}
        docs.append(doc)
        jobs.append(job)
        (folder / doc['filename']).write_bytes(b'%PDF-1.4\nOffline activity test')
        return doc, job

    def sent(doc, stamp='2026-11-20T18:00:00+00:00', **overrides):
        row = {'id': f'{len(sends) + 1:032x}', 'state': 'sent',
               'snapshot': {'workspace': 'pds', 'kind': doc['type'],
                            'number': doc['number'], 'filename': doc['filename'],
                            'job_id': doc['job_id'], 'job_number': doc['job_number'],
                            'customer': doc['customer'], 'to': 'customer@example.test'},
               'completed_at': stamp, 'requested_at': '2026-11-19T18:00:00+00:00',
               'requested_by': 'user-jason', 'decided_by': 'user-jason',
               'provider_message_id': 'provider-' + str(len(sends)),
               'delivery_status': 'accepted_by_provider'}
        row.update(overrides)
        sends.append(row)
        return row

    save()
    from report_pin_fixture import unlock_reports
    return SimpleNamespace(request=request, files=files, directory=tmp_path,
                           unlock_reports=lambda:unlock_reports(request,monkeypatch),
                           folder=folder, docs=docs, jobs=jobs, sends=sends,
                           events=events, approvals=approvals, users=users,
                           save=save, add=add, sent=sent)


def report(ctx, month='2026-11'):
    ctx.save()
    return activity.report(ctx.request, month)


def test_combines_sent_estimates_invoices_and_preserves_saved_records(ctx):
    estimate, _ = ctx.add()
    invoice, _ = ctx.add('invoice', 'JS00609', 'Nicholas Serrano', '2026-10-15T18:00:00+00:00')
    ctx.sent(estimate)
    ctx.sent(invoice)
    ctx.add('estimate', 'RE00610', 'Drew Watson')
    ctx.add('invoice', 'JS00610', 'Drew Watson')
    data = report(ctx)
    assert data['month'] == '2026-11' and data['timezone'] == 'America/Los_Angeles'
    assert data['totals']['estimates_sent'] == 1
    assert data['totals']['invoices_sent'] == 1
    assert data['totals']['saved_unconfirmed'] == 2
    assert len(data['items']) == 4
    rows = {row['number']: row for row in data['items']}
    assert rows['JS00609']['employee'] == 'Nicholas Serrano'
    assert rows['JS00609']['sent'] is True
    assert rows['RE00610']['sent'] is False and rows['JS00610']['sent'] is False
    assert rows['JS00609']['linked_job']['id'] == invoice['job_id']


@pytest.mark.parametrize('stamp,month,expected_date', [
    ('2026-12-01T07:30:00Z', '2026-11', '2026-11-30'),
    ('2026-12-01T08:00:00Z', '2026-12', '2026-12-01'),
    ('2027-01-01T07:59:00+00:00', '2026-12', '2026-12-31'),
    ('2026-07-01T06:30:00+00:00', '2026-06', '2026-06-30'),
])
def test_send_month_uses_pacific_time_not_creation_date(ctx, stamp, month, expected_date):
    doc, _ = ctx.add('invoice', 'JS00609', created='2026-01-10T18:00:00Z')
    ctx.sent(doc, stamp)
    row = report(ctx, month)['items'][0]
    assert row['sent'] is True and row['activity_date'] == expected_date
    assert row['activity_basis'] == 'sent'
    assert report(ctx, '2026-01')['items'] == []


@pytest.mark.parametrize('state', [
    'pending', 'sending', 'uncertain', 'not_sent', 'not_sent_confirmed', 'rejected', 'stale',
])
def test_nonaccepted_attempts_never_count_as_sent(ctx, state):
    doc, job = ctx.add('invoice', 'JS00609')
    job['status'] = 'Done'
    doc.update(sent=True, paid=True)
    ctx.sent(doc, state=state, provider_message_id='')
    data = report(ctx)
    assert data['totals']['invoices_sent'] == 0
    assert data['items'][0]['sent'] is False
    assert data['totals']['saved_unconfirmed'] == 1


def test_sent_state_without_provider_acceptance_is_not_proof(ctx):
    doc, _ = ctx.add()
    ctx.sent(doc, provider_message_id='')
    data = report(ctx)
    assert data['totals']['estimates_sent'] == 0
    assert data['items'][0]['sent'] is False


def test_duplicates_count_one_document_in_first_send_month(ctx):
    doc, _ = ctx.add('invoice', 'JS00609')
    ctx.docs.append(deepcopy(doc))
    ctx.sent(doc, '2026-11-20T18:00:00Z')
    ctx.sent(doc, '2026-12-05T18:00:00Z')
    november = report(ctx)
    assert november['totals']['invoices_sent'] == 1
    assert len(november['items']) == 1
    assert november['items'][0]['activity_date'] == '2026-11-20'
    december = report(ctx, '2026-12')
    assert december['totals']['invoices_sent'] == 0


def test_undated_send_is_not_assigned_its_document_creation_month(ctx):
    doc, _ = ctx.add()
    ctx.sent(doc, '')
    data = report(ctx)
    assert data['totals']['estimates_sent'] == 0
    assert data['warnings']
    assert not any(row['sent'] for row in data['items'])


def test_latest_delivery_observation_is_visible_without_claiming_payment(ctx):
    doc, _ = ctx.add('invoice', 'JS00609')
    send = ctx.sent(doc)
    ctx.events.extend([
        {'event_id': 'event2', 'provider_message_id': send['provider_message_id'],
         'delivery_status': 'bounced', 'occurred_at': '2026-11-20T19:00:00Z'},
        {'event_id': 'event1', 'provider_message_id': send['provider_message_id'],
         'delivery_status': 'sent_by_provider', 'occurred_at': '2026-11-20T18:01:00Z'},
    ])
    data = report(ctx)
    assert data['totals']['invoices_sent'] == 1
    assert data['items'][0]['delivery_status'] == 'bounced'
    assert 'paid' not in data['items'][0]
    assert data['items'][0]['approved'] is False


def test_later_attempt_delivery_is_not_hidden_by_old_attempt_late_event(ctx):
    doc, _ = ctx.add('invoice', 'JS00609')
    first = ctx.sent(doc, '2026-11-19T18:00:00Z')
    latest = ctx.sent(doc, '2026-11-20T18:00:00Z')
    ctx.events.extend([
        {'event_id': 'old-delayed-delivery', 'provider_message_id': first['provider_message_id'],
         'delivery_status': 'delivered_to_recipient_server', 'occurred_at': '2026-11-21T18:00:00Z'},
        {'event_id': 'new-attempt-bounce', 'provider_message_id': latest['provider_message_id'],
         'delivery_status': 'bounced', 'occurred_at': '2026-11-20T19:00:00Z'},
    ])
    row = report(ctx)['items'][0]
    assert row['activity_date'] == '2026-11-19'
    assert row['delivery_status'] == 'bounced'


def test_approval_override_wins_and_cross_month_job_link_is_preserved(ctx):
    doc, job = ctx.add()
    ctx.sent(doc)
    job.update(approved=True, approved_at='2026-10-01T12:00:00Z')
    data = report(ctx)
    assert data['items'][0]['linked_job']['id'] == job['id']
    assert data['items'][0]['approved'] is True
    assert data['totals']['estimates_approved'] == 1
    ctx.approvals['estimate:RE00609'] = {'approved': False, 'estimate_number': 'RE00609'}
    data = report(ctx)
    assert data['items'][0]['approved'] is False
    assert data['totals']['estimates_approved'] == 0


def test_one_jobs_approval_does_not_approve_another_estimate_scope(ctx):
    doc, job = ctx.add()
    job.update(estimate_number='RE00999', sent_quote_number='RE00999', approved=True)
    data = report(ctx)
    assert data['items'][0]['approved'] is False
    assert data['items'][0]['approval_key'] == 'estimate:RE00609'


@pytest.mark.parametrize('conflict', ['wrong_customer', 'duplicate_id', 'wrong_job_number', 'missing_id'])
def test_conflicting_job_link_is_not_openable(ctx, conflict):
    doc, job = ctx.add()
    if conflict == 'wrong_customer':
        job['customer'] = 'Another Customer'
    elif conflict == 'duplicate_id':
        ctx.jobs.append(deepcopy(job))
    elif conflict == 'wrong_job_number':
        job['job_number'] = 'Different job'
    else:
        doc['job_id'] = 'not-found'
    data = report(ctx)
    assert data['items'][0]['linked_job'] is None
    assert not data['items'][0]['job_id']


def test_exact_unique_legacy_job_number_can_link_without_document_job_id(ctx):
    doc, job = ctx.add()
    doc['job_id'] = ''
    row = report(ctx)['items'][0]
    assert row['linked_job']['id'] == job['id']


def test_historical_send_without_current_document_remains_visible(ctx):
    doc, _ = ctx.add()
    ctx.sent(doc)
    ctx.docs.clear()
    data = report(ctx)
    assert data['totals']['estimates_sent'] == 1
    assert data['items'][0]['employee'] == 'Jason Brewster'
    assert data['items'][0]['number'] == 'RE00609'


def test_changed_document_identity_cannot_reattribute_old_email_to_another_customer(ctx):
    doc, job = ctx.add()
    ctx.sent(doc)
    doc.update(customer='Another Customer', job_id='other-job', job_number='other-number',
               completed_by='Another Employee')
    ctx.jobs.append({'id': 'other-job', 'job_number': 'other-number', 'customer': 'Another Customer'})
    data = report(ctx)
    row = data['items'][0]
    assert row['customer'] == 'Example Customer'
    assert row['job_id'] == job['id']
    assert row['employee'] != 'Another Employee'
    assert row['filename'] == ''
    assert data['warnings']


def test_conflicting_receipt_customer_cannot_replace_original_delivery_status(ctx):
    doc, _ = ctx.add()
    ctx.sent(doc, '2026-11-19T18:00:00Z')
    other = ctx.sent(doc, '2026-11-20T18:00:00Z')
    other['snapshot']['customer'] = 'Another Customer'
    ctx.events.append({'event_id': 'another-customer-bounce',
        'provider_message_id': other['provider_message_id'], 'delivery_status': 'bounced',
        'occurred_at': '2026-11-20T19:00:00Z'})
    data = report(ctx)
    assert data['totals']['estimates_sent'] == 1
    assert data['items'][0]['customer'] == 'Example Customer'
    assert data['items'][0]['delivery_status'] == 'accepted_by_provider'
    assert data['warnings']


def test_author_attribution_precedes_sending_employee(ctx):
    doc, _ = ctx.add(employee='Drew Watson')
    ctx.sent(doc)
    assert report(ctx)['items'][0]['employee'] == 'Drew Watson'


def test_missing_author_uses_verified_user_name_without_exposing_secrets(ctx):
    doc, _ = ctx.add(employee='')
    ctx.sent(doc)
    data = report(ctx)
    assert data['items'][0]['employee'] == 'Jason Brewster'
    serialized = json.dumps(data)
    assert 'do-not-return-this' not in serialized
    assert 'private@example.test' not in serialized
    assert 'customer@example.test' not in serialized


def test_report_does_not_call_writing_getters_or_change_any_business_file(ctx):
    doc, job = ctx.add()
    job.update(status='Done', approved_at='')
    ctx.sent(doc)
    ctx.save()
    before = {path: (path.read_bytes(), path.stat().st_mtime_ns)
              for path in ctx.files.values()}
    activity.report(ctx.request, '2026-11')
    activity.report(ctx.request, '2026-11')
    assert {path: (path.read_bytes(), path.stat().st_mtime_ns)
            for path in ctx.files.values()} == before


@pytest.mark.parametrize('source,bad', [
    ('documents', '{not-json'), ('jobs', '[]'), ('approvals', '{"items":[]}'),
    ('users', '{"items":[]}broken'), ('sends', '{}'), ('events', '{}'),
])
def test_corrupt_reporting_source_is_visible_error_not_zero_activity(ctx, source, bad):
    doc, _ = ctx.add()
    ctx.sent(doc)
    ctx.save()
    ctx.files[source].write_text(bad)
    with pytest.raises(HTTPException) as error:
        activity.report(ctx.request, '2026-11')
    assert error.value.status_code == 503
    assert ctx.files[source].read_text() == bad


def test_missing_send_ledger_keeps_saved_documents_without_creating_history(ctx):
    ctx.add()
    ctx.save()
    ctx.files['sends'].unlink()
    data = activity.report(ctx.request, '2026-11')
    assert data['totals']['estimates_sent'] == 0
    assert data['totals']['saved_unconfirmed'] == 1
    assert not ctx.files['sends'].exists()


@pytest.mark.parametrize('source', ['documents', 'jobs'])
def test_missing_required_store_does_not_show_false_zero_totals(ctx, source):
    ctx.add()
    ctx.save()
    ctx.files[source].unlink()
    with pytest.raises(HTTPException) as error:
        activity.report(ctx.request, '2026-11')
    assert error.value.status_code == 503
    assert not ctx.files[source].exists()


@pytest.mark.parametrize('month', ['', '2026-00', '2026-13', '2026-1', '2026-11-01', '../../data', 'nonsense'])
def test_invalid_month_is_rejected(ctx, month):
    with pytest.raises(HTTPException) as error:
        activity.report(ctx.request, month)
    assert error.value.status_code == 422


@pytest.mark.parametrize('role', ['office_admin', 'office'])
def test_existing_report_roles_can_read(ctx, role):
    ctx.request.state.auth_role = role
    assert report(ctx)['items'] == []


@pytest.mark.parametrize('role,platform,signed,status', [
    ('lead', 'pds', True, 403), ('hybrid', 'pds', True, 403),
    ('tech', 'pds', True, 403), ('viewer', 'pds', True, 403),
    ('office_admin', 'sdc', True, 403), ('office_admin', 'doorks', True, 403),
    ('office_admin', 'pds', False, 401),
])
def test_workspace_and_role_permissions(ctx, role, platform, signed, status):
    ctx.request.state.auth_role = role
    ctx.request.session['active_platform'] = platform
    if not signed:
        ctx.request.state.auth_user = None
    with pytest.raises(HTTPException) as error:
        activity.report(ctx.request, '2026-11')
    assert error.value.status_code == status


def test_http_activity_route_returns_combined_report_and_validates_query(ctx):
    doc, _ = ctx.add('invoice', 'JS00609')
    ctx.sent(doc)
    ctx.save()
    app = FastAPI()
    for key, value in vars(ctx.request.app.state).items():
        setattr(app.state, key, value)

    @app.middleware('http')
    async def scopes(request, next_handler):
        request.scope['session'] = {'active_platform': 'pds'}
        request.state.auth_user = {'id': 'user-jason'}
        request.state.auth_role = 'office_admin'
        return await next_handler(request)

    app.include_router(router)
    client = TestClient(app)
    response = client.get('/moses-pds-email/activity?month=2026-11')
    assert response.status_code == 200
    assert response.json()['totals']['invoices_sent'] == 1
    assert client.get('/moses-pds-email/activity?month=2026-13').status_code == 422
    assert client.get('/moses-pds-email/activity').status_code == 422
