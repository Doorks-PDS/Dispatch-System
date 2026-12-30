"""Exercise the office report from the read-only acceptance and status stores."""
import json
from uuid import uuid4

from fastapi import HTTPException, Response
import pytest

from app.routers import pds_office_reports as reports
from app.services import delivery_observations
from test_pds_document_activity_609 import ctx


@pytest.mark.parametrize('role', ['office', 'office_admin'])
@pytest.mark.parametrize('status,badge', delivery_observations.STATES.items())
def test_checked_delivery_is_a_status_not_a_new_send(ctx, role, status, badge):
    ctx.request.state.auth_role = role
    ctx.request.state.auth_user['role'] = role
    doc, job = ctx.add('invoice', 'JS00825', 'Casey Example')
    job['completion_forms'] = [dict(id='form', technician_name='Casey Example', form_date='2026-11-04')]
    ctx.add('estimate', 'RE00825')
    ref = str(uuid4())
    ctx.sent(doc, provider_message_id=ref, stamp='2026-12-01T07:30:00Z')
    ctx.save()
    delivery_observations.remember(ctx.directory, ref, status)
    before = {p: p.read_bytes() for p in [*ctx.files.values(), delivery_observations.path(ctx.directory)]}
    response = Response()
    data = reports.employee_activity(ctx.request, '2026-11', response)
    assert response.headers['cache-control'] == 'private, no-store'
    assert data['totals']['invoices_sent'] == 1
    assert data['totals']['saved_unconfirmed'] == 1
    assert data['supporting'][0]['kind'] == 'Completion form'
    row = next(r for r in data['items'] if r['number'] == 'JS00825')
    assert row['sent'] and row['activity_date'] == '2026-11-30'
    assert row['delivery_status'] == badge and row['employee'] == 'Casey Example'
    assert not reports.employee_activity(ctx.request, '2026-12')['items']
    assert all(path.read_bytes() == original for path, original in before.items())
    assert not ctx.files['events'].with_suffix('.lock').exists()


@pytest.mark.parametrize('role', ['tech', 'lead', 'hybrid'])
def test_legacy_and_current_field_roles_cannot_read_office_report(ctx, role):
    ctx.request.state.auth_user['role'] = role
    for effective in (role, 'office_admin'):
        ctx.request.state.auth_role = effective
        with pytest.raises(HTTPException) as error:
            reports.employee_activity(ctx.request, '2026-11')
        assert error.value.status_code == 403


@pytest.mark.parametrize('event_time', [None, '', 'bad date', '2026-11-02T14:45:00'])
def test_one_invalid_webhook_does_not_hide_valid_activity_or_claim_delivery(ctx, event_time):
    from app.services import moses_pds_document_email as delivery
    for number, stamp in [('JS00825', event_time), ('JS00826', '2026-11-20T18:01:00Z')]:
        doc, _ = ctx.add('invoice', number)
        ctx.sent(doc, provider_message_id=number)
        ctx.events.append(dict(event_id='evt-' + number, provider_message_id=number,
                               delivery_status='delivered_to_recipient_server', occurred_at=stamp))
    ctx.save()
    data = reports.employee_activity(ctx.request, '2026-11')
    assert data['totals']['invoices_sent'] == 2
    assert {i['number']: i['delivery_status'] for i in data['items']} == {
        'JS00825': 'accepted_by_provider', 'JS00826': 'delivered_to_recipient_server'}
    assert any('invalid delivery evidence' in w for w in data['dashboard_warnings'])
    if event_time is None:
        with pytest.raises(HTTPException) as error:
            delivery._delivery_events(ctx.request, {'JS00825'})
        assert error.value.status_code == 503


@pytest.mark.parametrize('approval', [None, {'approved': 'unclear'}])
def test_damaged_approval_cannot_be_overwritten_or_inferred(ctx, approval):
    doc, job = ctx.add(created='2026-10-01T17:00:00Z')
    job['approved'] = True
    ctx.sent(doc)
    ctx.approvals['estimate:RE00609'] = approval
    ctx.save()
    data = reports.employee_activity(ctx.request, '2026-11')
    assert data['totals']['estimates_sent'] == 1 and data['created_counts']['estimate'] == 0
    assert data['totals']['estimates_approved'] == 0 and not data['items'][0]['approval_key']
    assert any('approvals need review' in w for w in data['dashboard_warnings'])


def test_bad_supporting_rows_are_flagged_without_losing_document_totals(ctx):
    doc, job = ctx.add()
    ctx.sent(doc)
    job['completion_forms'] = [dict(id='test-form', technician_name=['Bad name'], form_date='2026-11-03')]
    ctx.save()
    cards = ctx.directory / 'time_cards.json'
    cards.write_text(json.dumps({'items': [None, {'id': '1', 'date': '2026-11-01', 'technician_name': 'Casey'}]}))
    orders = ctx.directory / 'pds_purchase_orders' / 'records.json'
    orders.parent.mkdir()
    orders.write_text(json.dumps(['bad record', {'id':'po', 'created_at':'2026-11-08', 'created_by':'Casey'}]))
    before = [p.read_bytes() for p in (cards, orders)]
    result = reports.employee_activity(ctx.request, '2026-11')
    assert result['totals']['estimates_sent'] == 1 and result['totals']['purchase_orders'] == 1
    assert {item['employee'] for item in result['supporting']} == {'Casey', 'Unassigned'}
    assert len([message for message in result['dashboard_warnings'] if 'incomplete' in message]) == 2
    assert [p.read_bytes() for p in (cards, orders)] == before
    cards.write_text('{"items":{}}')
    with pytest.raises(HTTPException) as error:
        reports.employee_activity(ctx.request, '2026-11')
    assert error.value.status_code == 503
