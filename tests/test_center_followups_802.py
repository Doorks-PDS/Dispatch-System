"""Follow-up cues are read-only and respect the latest request."""
import pytest

from app.services import pds_reply_drafts as drafts, sdc_inquiry_review as atlas, office_email_writing as writing
from test_office_review_773 import inquiry, orders
from test_sdc_atlas_inbox_772 import req
from test_pds_reply_drafts_801 import receive, save
from test_pds_conversation_615 import ctx


@pytest.mark.parametrize('text,expected,absent', [
    ('Could we move the appointment from Tuesday to Thursday morning?', 'Thursday morning', 'Tuesday'),
    ('Could we move the appointment to Friday instead of Wednesday?', 'Friday', 'Wednesday'),
    ('Can you get us an earlier appointment?', 'earlier opening', 'booked'),
    ('Do you repair automatic doors?', 'automatic doors', 'fencing'),
    ('Can you also repair gates?', 'gates', 'automatic doors'),
    ('Do you have an update on our quote?', 'estimator', 'new estimate'),
])
def test_vendor_followup_drafts_are_separate_from_scheduling(ctx, text, expected, absent):
    request, _ = ctx
    row = receive(request, 'Re: Vendor partnership and fence repairs',
                  text+'\nOn Monday, someone wrote:\nThis is approved. Please schedule automatic doors for Tuesday.')
    draft = save(request, row)
    assert expected in draft['body'] and absent not in draft['body']
    assert 'approved' not in draft['body'] and 'booked' not in draft['body']


@pytest.mark.parametrize('body',[
    'Please send a technician to repair the gate.',
    'Approved. Can you repair our gate?',
    'Please hold off. Do you service automatic doors?',
    'Thanks.\n> Can you repair our gate?',
    'Please disregard the update on our quote.',
    'Do you have an update on our quote? Can we change the price?',
])
def test_no_vendor_or_status_shortcut_for_service_or_approval(body):
    result = drafts.contextual(dict(subject='Re: Vendor partnership', kind='Question',
                                    sender='buyer@example.test', body=body))
    assert result == (None, '')


@pytest.mark.parametrize('request_text',[
    'Please hold our shipment.', 'Can we cancel this order?', 'I need to change my shipping address.',
    'Please do not ship yet.', 'Could you update the finish on the door?',
])
def test_atlas_asks_order_team_before_change(orders,request_text):
    preview = atlas.preview(orders,inquiry('Re: Shipping update on order SD-77',request_text))
    assert preview['intent']=='Order change request'
    assert preview['order_id']=='one' and 'before making any changes' in preview['body']
    assert 'tracking' not in preview['body'].lower() and 'cancelled' not in preview['body']


def test_atlas_distinguishes_order_status_and_quote_followup(orders):
    order = atlas.preview(orders,inquiry('Re: Shipping','Could you update me on my order SD-77?'))
    assert order['intent']=='Order update' and 'OWN-12345' in order['body']
    quote = atlas.preview(orders,inquiry('Re: Quote','Do you have an update on the quote?'))
    assert quote['intent']=='Quote follow-up' and 'dimensions' not in quote['body']


@pytest.mark.parametrize('text', ['Thanks!', 'Got it.' , 'Thank you.'])
def test_no_replay_of_old_quoted_order_request(orders, text):
    row = inquiry('Re: Order status',text+'\nOn Monday, Buyer wrote:\nWhere is order SD-77?')
    result=atlas.preview(orders,row)
    assert not result['order_id'] and 'tracking' not in result['body'].lower()


@pytest.mark.parametrize('claim', ['We’ll be there.', 'We’ll reschedule the visit.', 'We can come out.', 'The change is accepted.'])
def test_rewrites_do_not_confirm_visit_or_accept_changes(monkeypatch, claim):
    seen=[]
    def model(workspace, instructions, facts, fields):
        seen.append(facts['excerpt'])
        return {'body':claim}
    monkeypatch.setattr(writing,'generate',model)
    row = inquiry('Re: Office visit','Any update?\n> We can come out.')
    baseline='I’ll check with our team.'
    assert writing.reply_copy('pds',row,baseline)==dict(body=baseline,generated=False)
    assert seen==['Any update?']


def test_no_ai_rewrite_from_quoted_message_alone(monkeypatch):
    monkeypatch.setattr(writing,'generate',lambda *a:pytest.fail('No current request'))
    row=inquiry('Re: Quote','Thank you!\nFrom: Buyer <buyer@example.test>\nPlease quote two doors.')
    assert not writing.reply_copy('sdc',row,'Thanks for getting back to us.')['generated']
