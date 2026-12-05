from test_pds_tracker_683 import BASE, client, confirmed, ready
from app.routers.pds_business_mail import router
from app.services import moses_email_transport as transport


def test_manual_reminder_draft_and_confirmation(client, ready, monkeypatch):
    client.app.include_router(router)
    number, _ = confirmed(client, ready, 'invoice')
    url = BASE + '/tracker/' + number + '/reminder-draft'
    for role in ('office', 'tech', 'hybrid', 'lead'):
        assert client.post(url, headers={'office-role':role}).status_code == 403
    monkeypatch.setenv('MOSES_DOCUMENTS_FROM', 'office@example.test')
    created = client.post(url)
    assert created.is_success, created.text
    draft = '/pds-business-mail/' + created.json()['id']
    row = client.get(draft).json()
    assert 'QuickBooks #683' in row['subject'] and number in row['body']
    assert row['attachments'][0]['filename'] == number + '.pdf'
    assert row['status'] == 'draft'
    update = dict(version=row['version'], to='ap@example.test', subject=row['subject'],
                  body=row['body'], attachment_ids=[row['attachments'][0]['id']])
    revision = client.put(draft, json=update).json()['version']
    monkeypatch.setattr(transport, 'ready', lambda *_:None)
    sent = []
    monkeypatch.setattr(transport, 'send_resend', lambda msg, **kw: sent.append(msg) or {'id':'test'})
    monkeypatch.setattr(transport, 'delivery_receipt', lambda result:{'provider_message_id':'test'})
    for _ in range(2):
        result = client.post(draft + '/send', json=dict(version=revision, approve=True))
        assert result.is_success, result.text
    assert len(sent) == 1
    data = client.get(BASE + '/tracker').json()
    assert data['invoices'][0]['history'][0]['to'] == ['ap@example.test']
    assert not data['enabled']
    client.put(BASE + '/tracker/office-payment/' + number, json={'paid':True})
    assert client.post(url).status_code == 409
