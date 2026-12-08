"""6.07: reviewed email recovery and real preflight/network failure boundaries.

All data is synthetic. Provider calls are forbidden unless a test replaces them
with its own in-process fake; no customer email or live application is used.
"""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.routers.moses_pds_document_email import UnsentReview
from app.services import moses_email_transport as transport
from app.services import moses_pds_document_email as delivery


@pytest.fixture
def context(tmp_path, monkeypatch):
    folder = tmp_path / 'documents'
    folder.mkdir()
    number = 'RE00607'
    pdf = folder / (number + '.pdf')
    pdf.write_bytes(b'%PDF-1.4\nSynthetic recovery test document.\n')
    job = {'id': 'job-607', 'job_number': '1126-607', 'customer': 'Example Test Co',
           'contact_email': 'customer@example.test', 'status': 'Quote'}
    document = {'type': 'estimate', 'number': number, 'filename': pdf.name,
                'job_id': job['id'], 'job_number': job['job_number'],
                'customer': job['customer']}
    updates = []
    network = []

    def update_job(job_id, changes):
        assert job_id == job['id']
        updates.append(deepcopy(changes))
        job.update(changes)
        return job

    def forbidden_network(*args, **kwargs):
        network.append('unexpected provider request')
        raise AssertionError('Network calls are forbidden in recovery tests')

    request = SimpleNamespace(
        state=SimpleNamespace(auth_user={'id': 'admin-607'}, auth_role='office_admin'),
        session={'active_platform': 'pds'},
        app=SimpleNamespace(state=SimpleNamespace(
            data_dir=str(tmp_path),
            documents_store=SimpleNamespace(dir=folder, list_documents=lambda: [document]),
            calendar_store=SimpleNamespace(list_jobs=lambda: [job],
                                           get_job=lambda job_id: job if job_id == job['id'] else None,
                                           update_job=update_job),
        )),
    )
    monkeypatch.setenv('MOSES_EMAIL_PROVIDER', 'resend')
    monkeypatch.setenv('MOSES_DOCUMENTS_FROM', 'NoReply@example.test')
    monkeypatch.setenv('MOSES_PDS_ESTIMATES_REPLY_TO', 'estimates@example.test')
    monkeypatch.setenv('RESEND_API_KEY', 're_offline_recovery_test_only')
    monkeypatch.setenv('MOSES_PDS_DOCUMENT_SEND_ENABLED', 'true')
    monkeypatch.delenv('MOSES_PDS_ESTIMATES_CC', raising=False)
    monkeypatch.setattr(transport, 'urlopen', forbidden_network)
    return SimpleNamespace(request=request, job=job, document=document, pdf=pdf,
                           updates=updates, network=network, directory=tmp_path)


def records(ctx):
    return json.loads(delivery._file(ctx.request).read_text())


def save_records(ctx, rows):
    delivery._file(ctx.request).write_text(json.dumps(rows))


def uncertain(ctx, **overrides):
    proposal = delivery.propose(ctx.request, 'estimate', ctx.document['number'])['proposal']
    rows = records(ctx)
    row = next(r for r in rows if r['id'] == proposal['id'])
    row.update(state='uncertain', decided_by='original-sender',
               decided_at='2026-11-30T18:00:00+00:00',
               completed_at='2026-11-30T18:00:01+00:00')
    row.update(overrides)
    save_records(ctx, rows)
    return deepcopy(row)


def resolve(ctx, row, **overrides):
    values = {'proposal_id': row['id'], 'fingerprint': row['fingerprint'],
              'document_number': row['snapshot']['number'], 'confirm_provider_not_sent': True}
    values.update(overrides)
    return delivery.resolve_unsent(ctx.request, **values)


def assert_unmodified(ctx, before):
    assert records(ctx) == before
    assert ctx.network == []
    assert ctx.updates == []


@pytest.mark.parametrize('role', ['office', 'lead', 'tech', 'viewer', None])
def test_recovery_requires_office_admin(context, role):
    row = uncertain(context)
    before = records(context)
    context.request.state.auth_role = role
    with pytest.raises(HTTPException) as error:
        resolve(context, row)
    assert error.value.status_code == 403
    assert_unmodified(context, before)


@pytest.mark.parametrize('workspace', ['sdc', 'doorks', '', None])
def test_recovery_requires_active_pds_workspace(context, workspace):
    row = uncertain(context)
    before = records(context)
    context.request.session['active_platform'] = workspace
    with pytest.raises(HTTPException) as error:
        resolve(context, row)
    assert error.value.status_code == 403
    assert_unmodified(context, before)


def test_recovery_requires_signed_in_user(context):
    row = uncertain(context)
    before = records(context)
    context.request.state.auth_user = None
    with pytest.raises(HTTPException) as error:
        resolve(context, row)
    assert error.value.status_code == 401
    assert_unmodified(context, before)


@pytest.mark.parametrize('confirmation', [False, None, 0, 1, 'true', 'yes'])
def test_recovery_requires_literal_true_confirmation(context, confirmation):
    row = uncertain(context)
    before = records(context)
    with pytest.raises(HTTPException) as error:
        resolve(context, row, confirm_provider_not_sent=confirmation)
    assert error.value.status_code == 422
    assert_unmodified(context, before)


@pytest.mark.parametrize('overrides,status', [
    ({'proposal_id': '../not-an-id'}, 422),
    ({'proposal_id': 'f' * 32}, 404),
    ({'fingerprint': 'not-a-fingerprint'}, 422),
    ({'fingerprint': 'f' * 64}, 409),
    ({'document_number': ''}, 422),
    ({'document_number': 'RE00608'}, 409),
    ({'document_number': 're00607'}, 409),
])
def test_recovery_binds_to_exact_reviewed_attempt_and_document(context, overrides, status):
    row = uncertain(context)
    before = records(context)
    with pytest.raises(HTTPException) as error:
        resolve(context, row, **overrides)
    assert error.value.status_code == status
    assert_unmodified(context, before)


@pytest.mark.parametrize('state', [
    'sending', 'sent', 'pending', 'rejected', 'stale', 'not_sent',
    'not_sent_confirmed', 'unknown', '', None,
])
def test_only_uncertain_state_can_be_resolved(context, state):
    row = uncertain(context, state=state)
    before = records(context)
    with pytest.raises(HTTPException) as error:
        resolve(context, row)
    assert error.value.status_code == 409
    assert_unmodified(context, before)


def test_provider_id_prevents_unsent_clearance(context):
    row = uncertain(context, provider_message_id='provider-synthetic-607')
    before = records(context)
    with pytest.raises(HTTPException) as error:
        resolve(context, row)
    assert error.value.status_code == 409
    assert_unmodified(context, before)


@pytest.mark.parametrize('status', [
    'accepted_by_provider', 'sent_by_provider', 'delivered_to_recipient_server',
    'delivery_delayed', 'bounced', 'spam_complaint', 'failed', 'suppressed',
])
def test_provider_processing_evidence_prevents_unsent_clearance_even_without_id(context, status):
    row = uncertain(context, delivery_status=status)
    before = records(context)
    history = delivery.history(context.request, 'estimate', context.document['number'])
    assert history[0]['can_resolve_unsent'] is False
    assert 'resolution_fingerprint' not in history[0]
    with pytest.raises(HTTPException) as error:
        resolve(context, row)
    assert error.value.status_code == 409
    assert_unmodified(context, before)


def test_admin_resolution_preserves_original_audit_and_does_not_send_or_update_job(context):
    row = uncertain(context)
    original = deepcopy(row)
    result = resolve(context, row)
    saved = records(context)[0]
    assert result['hold_cleared'] is True and result['sent'] is False
    assert saved['state'] == 'not_sent_confirmed'
    assert saved['delivery_status'] == 'not_sent_confirmed_by_office'
    for key, value in original.items():
        if key not in ('state', 'delivery_status'):
            assert saved[key] == value
    assert saved['resolution']['previous_state'] == 'uncertain'
    assert saved['resolution']['outcome'] == 'not_sent_confirmed_by_office'
    assert saved['resolution']['reviewed_by'] == 'admin-607'
    assert saved['resolution']['reviewed_at']
    assert 'administrator' in saved['resolution']['confirmation'].lower()
    assert len(records(context)) == 1
    assert context.network == [] and context.updates == []
    assert context.job['status'] == 'Quote'
    with pytest.raises(HTTPException) as error:
        resolve(context, original)
    assert error.value.status_code == 409
    assert records(context)[0] == saved


def test_history_offers_resolution_only_to_admin_without_changing_ledger(context):
    row = uncertain(context)
    before = records(context)
    admin_history = delivery.history(context.request, 'estimate', context.document['number'])
    assert admin_history[0]['can_resolve_unsent'] is True
    assert admin_history[0]['resolution_fingerprint'] == row['fingerprint']
    assert admin_history[0]['delivery_status'] == 'not_confirmed'
    context.request.state.auth_role = 'office'
    office_history = delivery.history(context.request, 'estimate', context.document['number'])
    assert office_history[0]['can_resolve_unsent'] is False
    assert 'resolution_fingerprint' not in office_history[0]
    assert_unmodified(context, before)


def test_concurrent_resolution_records_one_confirmation(context):
    row = uncertain(context)
    barrier = Barrier(2)

    def perform():
        barrier.wait(timeout=5)
        try:
            return resolve(context, row)['state']
        except HTTPException as exc:
            return exc.status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(lambda unused: perform(), range(2)))
    assert outcomes.count('not_sent_confirmed') == 1
    assert outcomes.count(409) == 1
    assert len(records(context)) == 1
    assert records(context)[0]['resolution']['reviewed_by'] == 'admin-607'
    assert context.network == [] and context.updates == []


def test_new_proposal_after_resolution_needs_separate_fresh_approval(context, monkeypatch):
    row = uncertain(context)
    resolve(context, row)
    result = delivery.propose(context.request, 'estimate', context.document['number'])
    new_id = result['proposal']['id']
    assert new_id != row['id']
    assert result['approval_required'] is True and result['sent'] is False
    assert result['proposal']['state'] == 'pending'
    assert context.network == [] and context.updates == []
    captured = []

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, size):
            return b'{"id":"offline-approved-message-607"}'

    def fake_open(request, timeout):
        captured.append(request)
        return Response()

    monkeypatch.setattr(transport, 'urlopen', fake_open)
    sent = delivery.decide(context.request, new_id, True)
    assert sent['sent'] is True and sent['state'] == 'sent'
    assert len(captured) == 1
    assert json.loads(captured[0].data)['text'] == result['proposal']['text']
    assert context.job['status'] == 'Quote' and context.job['sent_quote_number']
    assert len(context.updates) == 1
    rows = records(context)
    assert rows[0]['state'] == 'not_sent_confirmed'
    assert rows[0]['completed_at'] == row['completed_at']
    assert rows[1]['provider_message_id'] == 'offline-approved-message-607'
    with pytest.raises(HTTPException) as error:
        delivery.propose(context.request, 'estimate', context.document['number'])
    assert error.value.status_code == 409
    assert len(captured) == 1


@pytest.mark.parametrize('other_state', ['uncertain', 'sending', 'sent'])
def test_other_document_attempt_still_blocks_after_one_hold_is_cleared(context, other_state):
    row = uncertain(context)
    other = deepcopy(row)
    other['id'] = 'b' * 32
    other['state'] = other_state
    if other_state == 'sent':
        other['provider_message_id'] = 'offline-existing-message'
    save_records(context, [row, other])
    resolve(context, row)
    before = records(context)
    with pytest.raises(HTTPException) as error:
        delivery.propose(context.request, 'estimate', context.document['number'])
    assert error.value.status_code == 409
    assert_unmodified(context, before)


def test_corrupt_ledger_is_not_replaced_by_resolution(context):
    row = uncertain(context)
    broken = b'{"broken":not-json'
    delivery._file(context.request).write_bytes(broken)
    with pytest.raises(HTTPException) as error:
        resolve(context, row)
    assert error.value.status_code == 503
    assert delivery._file(context.request).read_bytes() == broken
    assert context.network == [] and context.updates == []


def test_saved_snapshot_must_still_match_approved_fingerprint(context):
    row = uncertain(context)
    altered = deepcopy(row)
    altered['snapshot']['to'] = 'different@example.test'
    altered['snapshot']['to_recipients'] = ['different@example.test']
    # This simulates partial corruption: the immutable approval hash remains.
    save_records(context, [altered])
    before = records(context)
    history = delivery.history(context.request, 'estimate', context.document['number'])
    assert history[0]['can_resolve_unsent'] is False
    assert 'resolution_fingerprint' not in history[0]
    with pytest.raises(HTTPException) as error:
        resolve(context, row)
    assert error.value.status_code in (409, 503)
    assert_unmodified(context, before)


@pytest.mark.parametrize('snapshot', [None, [], ['broken'], 'broken'])
def test_invalid_saved_snapshot_fails_closed_without_write(context, snapshot):
    row = uncertain(context)
    altered = deepcopy(row)
    altered['snapshot'] = snapshot
    save_records(context, [altered])
    before = records(context)
    with pytest.raises(HTTPException) as error:
        resolve(context, row)
    assert error.value.status_code in (409, 503)
    assert_unmodified(context, before)


def test_actual_local_body_validation_is_known_not_sent(context, monkeypatch):
    # 6.08 rejects malformed customer/address data during preview. Inject a
    # faulty template here to retain the actual transport preflight boundary.
    original_content = delivery._email_content

    def invalid_content(*args, **kwargs):
        content = original_content(*args, **kwargs)
        content['text'] += '\x00'
        return content

    monkeypatch.setattr(delivery, '_email_content', invalid_content)
    proposal = delivery.propose(context.request, 'estimate', context.document['number'])['proposal']
    result = delivery.decide(context.request, proposal['id'], True)
    assert result['state'] == 'not_sent' and result['sent'] is False
    row = records(context)[0]
    assert row['failure_stage'] == 'before_provider_request'
    assert row['delivery_status'] == 'not_sent'
    assert not row.get('provider_message_id')
    assert context.network == [] and context.updates == []
    assert context.job['status'] == 'Quote'
    # Correcting invalid content permits preparation, not automatic delivery.
    monkeypatch.setattr(delivery, '_email_content', original_content)
    fresh = delivery.propose(context.request, 'estimate', context.document['number'])
    assert fresh['proposal']['state'] == 'pending' and fresh['sent'] is False
    assert fresh['proposal']['id'] != proposal['id']


@pytest.mark.parametrize('outcome', ['timeout', 'no_provider_id'])
def test_provider_uncertainty_remains_a_hold(context, monkeypatch, outcome):
    proposal = delivery.propose(context.request, 'estimate', context.document['number'])['proposal']
    calls = []

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, size):
            return b'{}'

    def fake_open(request, timeout):
        calls.append(request)
        if outcome == 'timeout':
            raise TimeoutError('offline simulated timeout')
        return Response()

    monkeypatch.setattr(transport, 'urlopen', fake_open)
    result = delivery.decide(context.request, proposal['id'], True)
    assert result['state'] == 'uncertain' and result['sent'] is False
    assert records(context)[0]['state'] == 'uncertain'
    assert len(calls) == 1 and context.updates == []
    with pytest.raises(HTTPException) as error:
        delivery.propose(context.request, 'estimate', context.document['number'])
    assert error.value.status_code == 409
    assert len(calls) == 1


@pytest.mark.parametrize('failure', ['read', 'hash'])
def test_final_pdf_failure_happens_before_provider_intent(context, monkeypatch, failure):
    proposal = delivery.propose(context.request, 'estimate', context.document['number'])['proposal']
    original_read = Path.read_bytes
    count = 0

    def changed_read(path):
        nonlocal count
        if path == context.pdf:
            count += 1
            # The fresh snapshot reads once; the final pre-send read is second.
            if count == 2:
                if failure == 'read':
                    raise OSError('offline synthetic file failure')
                return b'%PDF-1.4\nChanged after approval validation.\n'
        return original_read(path)

    monkeypatch.setattr(Path, 'read_bytes', changed_read)
    result = delivery.decide(context.request, proposal['id'], True)
    assert result['sent'] is False
    assert result['state'] == ('not_sent' if failure == 'read' else 'stale')
    row = records(context)[0]
    assert row['failure_stage'] == 'before_provider_request'
    assert not row.get('provider_message_id')
    assert not row.get('decided_at')
    assert context.network == [] and context.updates == []


@pytest.mark.parametrize('confirmation', ['true', 'false', 'yes', 1, 0, None])
def test_route_confirmation_model_does_not_coerce_non_booleans(confirmation):
    with pytest.raises(ValidationError):
        UnsentReview(fingerprint='a' * 64, document_number='RE00607',
                    confirm_provider_not_sent=confirmation)


def test_route_requires_valid_fingerprint_and_defaults_to_unconfirmed():
    payload = UnsentReview(fingerprint='a' * 64, document_number='RE00607')
    assert payload.confirm_provider_not_sent is False
    for fingerprint in ('a' * 63, 'A' * 64, 'g' * 64, 'a' * 63 + '\n'):
        with pytest.raises(ValidationError):
            UnsentReview(fingerprint=fingerprint, document_number='RE00607',
                        confirm_provider_not_sent=True)
