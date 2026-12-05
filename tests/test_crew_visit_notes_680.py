import pytest
from fastapi import HTTPException

from app.services import pds_crew_reminders as reminders
from test_crew_mail_646 import DAY, office


@pytest.mark.parametrize('channel', ['email', 'sms'])
def test_crew_split_and_solo_then_retry(office, monkeypatch, channel):
    first, second = office.jobs
    first.update(assigned_employee_ids=['Drew', 'Jason'], stop_order=1)
    second.update(assigned_employee_ids=['Drew'], stop_order=2)
    office.jobs.append(dict(second, id='solo', customer='Solo stop', assigned_employee_ids=['Caleb']))
    captures = []
    monkeypatch.setattr(reminders, 'channel_ready', lambda *args: '')
    def capture(method, to, day, body):
        captures.append((method, to, day, body))
        return 'qa-' + str(len(captures))
    monkeypatch.setattr(reminders, 'submit', capture)
    def run(**kw):
        return reminders.run(office.req, DAY, [channel], **kw)

    initial = run(preview=True)
    groups = {g['customer']: g for g in initial['visit_groups']}
    assert groups['Store A']['people'] == ['Drew', 'Jason']
    assert groups['Solo stop']['people'] == ['Caleb']
    notes = {groups[customer]['id']: msg for customer, msg in
             [('Store A','Load door together'), ('Store B','Return closer'), ('Solo stop','Collect keys')]}
    ids = ['Drew', 'Jason', 'Caleb']
    options = dict(recipient_ids=ids, visit_notes=notes, quick_message='Bring badges',
                   personal_notes={'Jason':'Call the office'})
    preview = run(preview=True, **options)
    result = run(send=True, expected=preview['fingerprint'], approved_deliveries=[[i,channel] for i in ids], **options)
    assert [r['status'] for r in result['results']] == ['Submitted'] * 3
    for row, (_, _, _, body) in zip(result['results'], captures):
        text = body if channel=='sms' else body['text']
        assert 'Bring badges' in text
        for msg, who in [('Load door together',['Drew','Jason']),('Return closer',['Drew']),
                         ('Collect keys',['Caleb']),('Call the office',['Jason'])]:
            assert (msg in text) == (row['person_id'] in who)
    run(send=True, expected=preview['fingerprint'], **options)
    assert len(captures)==3
    first['assigned_employee_ids']=['Drew','Caleb']
    with pytest.raises(HTTPException) as changed:
        run(send=True, expected=preview['fingerprint'], **options)
    assert changed.value.status_code == 409 and len(captures)==3
