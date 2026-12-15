import pytest
from app.routers.pds_moses_center import inbox_reply_action


@pytest.mark.parametrize('address,body,expected', [
    ('tech@prioritydoors.com','10/4','Schedule acknowledged'),
    ('tech@prioritydoors.com','10/4. Can you move my first job?',''),
    ('buyer@example.test','10/4',''),
])
def test_schedule_ack(address,body,expected):
    assert inbox_reply_action(dict(subject='Re: PDS schedule', sender=address, body=body, kind='Question')) == expected


@pytest.mark.parametrize('body,expected', [
    ('Parts should arrive Wednesday. Can we schedule the install for Thursday or Friday?', 'Review requested installation dates'),
    ('We will decide next week.',''),
    ('Thank you.\nFrom: Previous sender\nCan we schedule the install?', ''),
])
def test_estimate_reply(body,expected):
    assert inbox_reply_action(dict(subject='RE: Estimate #RE01234', sender='buyer@example.test', body=body, kind='Estimate correspondence')) == expected


from test_pds_conversation_615 import ctx
from test_moses_center_741 import decide, row
from app.services import pds_business_mail


def test_draft_installation_reply_from_estimate_thread(ctx):
    req,_ = ctx
    req.state.auth_role='office_admin'
    req.session.update(active_platform='pds',pds_center_pin_user=[req.state.auth_user['id'],'office_admin'])
    ticket=row(req,subject='Re: Estimate #RE01234',body='Can we schedule the install for Thursday or Friday?')
    assert ticket['reply_action']=='Review requested installation dates'
    saved=decide(req,ticket,'Draft reply')
    assert saved['lane']=='Estimates'
    assert 'check the requested installation dates' in pds_business_mail.load(req,saved['reply_id'])['body']
