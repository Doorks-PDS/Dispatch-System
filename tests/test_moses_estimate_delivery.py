"""Rev78 estimate delivery: no actual SMTP requests (transport is mocked)."""
import json
import pytest
from fastapi import HTTPException
from app.services import moses_estimate_delivery as delivery
from tests.test_moses_estimate_acceptance import setup


def configured(monkeypatch):
    for key, value in {
        'MOSES_ESTIMATE_SEND_ENABLED':'true',
        'MOSES_EMAIL_PROVIDER':'resend',
        'RESEND_API_KEY':'re_synthetic_test_only',
        'MOSES_PUBLIC_BASE_URL':'https://portal.example.com',
        'MOSES_DOCUMENTS_FROM':'documents@example.com',
        'MOSES_ESTIMATES_REPLY_TO':'estimates@example.com',
        'DOORKS_SMTP_HOST':'smtp.example.com',
        'DOORKS_SMTP_USERNAME':'test',
        'DOORKS_SMTP_PASSWORD':'test',
        'DOORKS_SMTP_FROM':'documents@example.com',
    }.items(): monkeypatch.setenv(key, value)


def test_retired_workspace_cannot_prepare_an_estimate_email(tmp_path, monkeypatch):
    configured(monkeypatch)
    req, _, folder = setup(tmp_path, 'doorks')
    before = {p.name:p.read_bytes() for p in folder.iterdir()}
    with pytest.raises(HTTPException) as exc:
        delivery.propose(req, 'doorks', 'estimate-1')
    assert exc.value.status_code == 410
    assert {p.name:p.read_bytes() for p in folder.iterdir()} == before


def test_conflicting_estimate_totals_block_email_before_approval(tmp_path, monkeypatch):
    configured(monkeypatch)
    req, _, folder = setup(tmp_path)
    path = folder / 'estimates_invoices.json'
    documents = json.loads(path.read_text())
    documents[0]['total'] = '450.00'
    path.write_text(json.dumps(documents))
    with pytest.raises(HTTPException) as exc:
        delivery.propose(req, 'sdc', 'estimate-1')
    assert exc.value.status_code == 409
    assert not (folder / 'moses_estimate_delivery_actions.json').exists()
    assert not (folder / 'estimate_acceptance_links.json').exists()


@pytest.mark.parametrize('stored,expected', [
    (None, '250'), ('250', '250'), ('250.00', '250.00'), ('250.000', '250.000'),
    ('250.004', '250.00'),
])
def test_email_snapshot_keeps_exact_price_strings_and_rounds_fractions(tmp_path, monkeypatch, stored, expected):
    configured(monkeypatch)
    req, _, folder = setup(tmp_path)
    path = folder / 'estimates_invoices.json'
    documents = json.loads(path.read_text())
    documents[0]['total'] = stored
    path.write_text(json.dumps(documents))
    proposal = delivery.propose(req, 'sdc', 'estimate-1')['proposal']
    assert proposal['total'] == expected
    saved = json.loads((folder / 'moses_estimate_delivery_actions.json').read_text())[0]
    assert saved['fingerprint'] == delivery._fingerprint({**saved['snapshot'], 'total': expected})
    # Reuse an existing approval and recognize the sent snapshot on later requests.
    assert delivery.propose(req, 'sdc', 'estimate-1')['proposal']['id'] == proposal['id']
    monkeypatch.setattr(delivery, '_transmit', lambda snapshot, pdf: 'email_mock_estimate')
    assert delivery.decide(req, 'sdc', proposal['id'], True)['sent']
    with pytest.raises(HTTPException) as exc:
        delivery.propose(req, 'sdc', 'estimate-1')
    assert exc.value.status_code == 409


def legacy_fractional_email(tmp_path, monkeypatch, state):
    configured(monkeypatch)
    req, _, folder = setup(tmp_path)
    path = folder / 'estimates_invoices.json'
    docs = json.loads(path.read_text())
    docs[0].update(amount=269.375, total='269.375', tax_rate=7.75, tax_amount=19.375)
    path.write_text(json.dumps(docs))
    delivery.propose(req, 'sdc', 'estimate-1')
    ledger = folder / 'moses_estimate_delivery_actions.json'
    rows = json.loads(ledger.read_text())
    row = rows[0]
    row['snapshot']['total'] = '269.375'
    row['fingerprint'] = delivery._fingerprint(row['snapshot'])
    row['state'] = state
    ledger.write_text(json.dumps(rows))
    return req, ledger, row['id']


@pytest.mark.parametrize('change', ['document', 'envelope'])
def test_prior_fractional_send_blocks_only_the_same_estimate_and_email(tmp_path, monkeypatch, change):
    req, ledger, old_id = legacy_fractional_email(tmp_path, monkeypatch, 'sent')
    before = ledger.read_bytes()
    with pytest.raises(HTTPException) as exc:
        delivery.propose(req, 'sdc', 'estimate-1')
    assert exc.value.status_code == 409
    assert ledger.read_bytes() == before
    if change == 'document':
        path = ledger.parent / 'estimates_invoices.json'
        docs = json.loads(path.read_text())
        docs[0]['notes'] = 'Updated scope'
        path.write_text(json.dumps(docs))
    else:
        monkeypatch.setenv('MOSES_ESTIMATES_REPLY_TO', 'new@example.com')
    proposal = delivery.propose(req, 'sdc', 'estimate-1')['proposal']
    assert proposal['id'] != old_id and proposal['state'] == 'pending'


def test_prior_fractional_approval_requires_review_before_sending(tmp_path, monkeypatch):
    req, ledger, old_id = legacy_fractional_email(tmp_path, monkeypatch, 'pending')
    monkeypatch.setattr(delivery, '_transmit', lambda *args: pytest.fail('Sent stale proposal'))
    with pytest.raises(HTTPException) as exc:
        delivery.decide(req, 'sdc', old_id, True)
    assert exc.value.status_code == 409
    assert json.loads(ledger.read_text())[0]['state'] == 'stale'
    new = delivery.propose(req, 'sdc', 'estimate-1')['proposal']
    assert new['id'] != old_id and new['total'] == '269.38'


def test_approved_email_pdf_and_link_sent_once(tmp_path, monkeypatch):
    platform = 'sdc'
    configured(monkeypatch)
    request, public, folder = setup(tmp_path, platform)
    sent = []
    monkeypatch.setattr(delivery, '_transmit', lambda snapshot, pdf:(sent.append((snapshot, pdf)),'email_mock_estimate')[1])
    proposal = delivery.propose(request, platform, 'estimate-1')['proposal']
    assert proposal['to'] == 'contact@example.com'
    assert not sent
    answer = delivery.decide(request, platform, proposal['id'], True)
    assert answer['state'] == 'sent' and answer['sent']
    assert len(sent) == 1 and sent[0][1].startswith(b'%PDF')
    assert 'https://portal.example.com/doorks-assistant/public/estimates/accept#' in sent[0][0]['text']
    token = sent[0][0]['text'].split('#',1)[1].splitlines()[0]
    from app.services import moses_estimate_acceptance
    assert moses_estimate_acceptance.inspect(public, token)['document_number'] == 'RE00076'
    stored = (folder/'moses_estimate_delivery_actions.json').read_text()
    assert token not in stored and 'portal.example.com/doorks-assistant/public/estimates/accept#' not in stored
    with pytest.raises(HTTPException): delivery.decide(request, platform, proposal['id'], True)
    with pytest.raises(HTTPException): delivery.propose(request, platform, 'estimate-1')


def test_reject_changed_recipient_and_uncertain(tmp_path, monkeypatch):
    configured(monkeypatch)
    req, _, folder = setup(tmp_path)
    p = delivery.propose(req, 'sdc', 'estimate-1')['proposal']
    assert delivery.decide(req, 'sdc', p['id'], False)['state'] == 'rejected'
    p = delivery.propose(req, 'sdc', 'estimate-1')['proposal']
    file = folder/'estimates_invoices.json'
    data = json.loads(file.read_text())
    data[0]['contact_email'] = 'other@example.com'
    file.write_text(json.dumps(data))
    with pytest.raises(HTTPException) as err: delivery.decide(req, 'sdc', p['id'], True)
    assert err.value.status_code == 409
    p = delivery.propose(req, 'sdc', 'estimate-1')['proposal']
    monkeypatch.setattr(delivery, '_transmit', lambda *args: (_ for _ in ()).throw(TimeoutError()))
    result = delivery.decide(req, 'sdc', p['id'], True)
    assert result['state'] == 'uncertain'
    with pytest.raises(HTTPException): delivery.propose(req, 'sdc', 'estimate-1')
    with pytest.raises(HTTPException): delivery.decide(req, 'sdc', p['id'], True)


def test_disabled_wrong_workspace_and_invalid_origin(tmp_path, monkeypatch):
    configured(monkeypatch)
    req, _, _ = setup(tmp_path)
    req.session['active_platform'] = 'pds'
    with pytest.raises(HTTPException) as err: delivery.propose(req, 'sdc', 'estimate-1')
    assert err.value.status_code == 403
    req.session['active_platform'] = 'sdc'
    monkeypatch.delenv('MOSES_ESTIMATE_SEND_ENABLED')
    with pytest.raises(HTTPException) as err: delivery.propose(req, 'sdc', 'estimate-1')
    assert err.value.status_code == 503
    monkeypatch.setenv('MOSES_ESTIMATE_SEND_ENABLED', 'true')
    monkeypatch.setenv('MOSES_PUBLIC_BASE_URL', 'http://portal.example.com')
    with pytest.raises(HTTPException) as err: delivery.propose(req, 'sdc', 'estimate-1')
    assert err.value.status_code == 503


def test_preexisting_link_blocks_email(tmp_path, monkeypatch):
    configured(monkeypatch)
    req, _, _ = setup(tmp_path)
    from app.services import moses_estimate_acceptance as acceptance
    acceptance.issue(req, 'sdc', 'estimate-1')
    p = delivery.propose(req, 'sdc', 'estimate-1')['proposal']
    with pytest.raises(HTTPException) as err: delivery.decide(req, 'sdc', p['id'], True)
    assert err.value.status_code == 409
    assert delivery.history(req, 'sdc', 'estimate-1')[0]['state'] == 'pending'


def test_agent_estimate_email_proposal_tool_is_non_sending(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace
    from app.services import moses_agent
    configured(monkeypatch)
    req, _, folder = setup(tmp_path, 'sdc')
    captured = {}
    sent = []
    monkeypatch.setattr(delivery, '_transmit', lambda *args: sent.append(args))
    class FakeAgent:
        def __init__(self, **kwargs): captured.update(kwargs)
    class FakeRunner:
        @staticmethod
        def run_sync(agent, turns, **kwargs):
            tool = next(t for t in captured['tools'] if t.__name__ == 'propose_customer_estimate_email')
            data = json.loads(tool('estimate-1'))
            assert data['proposal']['to'] == 'contact@example.com'
            assert data['proposal']['state'] == 'pending'
            return SimpleNamespace(final_output='Approval request prepared; no email sent')
    monkeypatch.setitem(sys.modules, 'agents', SimpleNamespace(Agent=FakeAgent, Runner=FakeRunner,
                        RunConfig=lambda **kwargs: None, function_tool=lambda fn: fn))
    assert 'no email sent' in moses_agent.answer(req, 'Prepare estimate email', [])
    assert not sent
    assert delivery.history(req, 'sdc', 'estimate-1')[0]['state'] == 'pending'
    req.session['active_platform'] = 'pds'
    with pytest.raises(HTTPException) as exc:
        delivery.propose(req, 'sdc', 'estimate-1')
    assert exc.value.status_code == 403
