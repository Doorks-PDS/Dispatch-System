"""Exercise both inbound delivery paths, database writes and replays with no provider traffic."""
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from app.routers import pds_moses_center as center, pds_purchase_orders as orders
from app.services import mail_finance, pds_shipment_tracking as tracking, sdc_mail_intake as atlas
from app.services.statement_review import cents
from test_mail_finance_776 import BILL, RECEIPT, ctx, req
from test_inbox_evidence_801 import desktop, refresh
from test_pds_finance_intake_803 import FUEL

MOSES = 'moses@team.test'
ATLAS = 'atlas@team.test'
OFFICE = 'office@example.test'


@pytest.fixture
def inbox(req, monkeypatch):
    from app.services import moses_mail_actions
    monkeypatch.setenv('PDS_INBOUND_MOSES', MOSES)
    monkeypatch.setenv('SDC_INBOUND_ATLAS', ATLAS)
    monkeypatch.setattr(moses_mail_actions, 'CARRIERS',
                        {name: name + '.test' for name in moses_mail_actions.CARRIERS})
    req.app.state.users_store = SimpleNamespace(list_users=lambda: [dict(email=OFFICE, role='office_admin')])
    messages = {}
    monkeypatch.setattr(center, 'provider', messages.__getitem__)

    def deliver(to, subject, body, sender=OFFICE, day=10, auth='pass', replay=False):
        source = str(uuid4())
        messages[source] = {'from': sender, 'subject': subject, 'text': body,
                            'authentication': {'dmarc': auth}, 'created_at': f'2026-12-{day:02}T18:00:00Z'}
        event = dict(type='email.received', data=dict(email_id=source, to=[to]))
        assert center.receive(req, event)['tracked']
        if replay:
            del messages[source]  # a replay must not refetch, refile or reapply
            assert center.receive(req, event)['tracked']
        if to == ATLAS:
            with atlas.database(req) as db:
                (ident,), = db.execute('SELECT id FROM tickets WHERE source=?', (source,))
                return atlas.ticket(db, ident)
        with center.database(req) as db:
            (raw,), = db.execute('SELECT data FROM cases WHERE source=?', (source,))
            return json.loads(raw)

    return deliver


DELAYS = [
    ('Shipment delayed', 'New estimated delivery: December 21, 2026'),
    ('Delivery delay', 'Revised ETA: 12/21/26'),
    ('Package delayed', 'Delivery now scheduled for Dec 21'),
    ('Shipment update', 'Your delivery date has changed to 2026-12-21'),
    ('Your parcel has been delayed', 'Expected arrival in 9 days'),
]
PROMOS = [
    ('Holiday greetings', 'Browse our collection.'),
    ('Save 25% this weekend', 'Use your member discount.'),
    ('What’s new in receipt management?', 'Discover our new features. Unsubscribe.'),
    ('Friday newsletter', 'Upload receipts and photos.'),
    ('Your monthly update', 'Explore our new products. Manage subscriptions.'),
]


@pytest.mark.parametrize('batch', range(20))
def test_delivery_lifecycle(req, inbox, batch):
    """100 distinct orders, 1,400 synthetic deliveries plus 200 repeated provider events."""
    path, _ = orders._paths(req)
    rows = [dict(id=f'order-{n}', po_number=f'PO-{n + 5000:05}', status='Ordered', job_id=f'job-{n}')
            for n in range(batch * 5, batch * 5 + 5)]
    orders._write(path, rows)
    for i, original in enumerate(rows):
        n = batch * 5 + i
        name, code = (
            ('FedEx', f'{888888880000 + n}'),
            ('UPS', f'1Z{n:016}'),
            ('USPS', f'94{n:020}'),
            ('DHL', f'{8888888800 + n}'),
        )[n % 4]

        def current():
            return orders._read(path, [])[i]

        carrier = f'updates@{name.lower()}.test'
        parcel = f'{name} tracking #{code}. '
        subject = 'Shipment update ' + original['po_number']
        first = inbox(MOSES, subject, parcel + 'Expected delivery Dec 18', replay=True)
        assert first['state'] == 'Approved' and current()['arrival_date'] == '2026-12-18'
        title, date = DELAYS[i]
        revised = inbox(MOSES, title, parcel + date, carrier, day=12)
        assert revised['state'] == 'Approved', (revised['kind'], revised.get('auto_reason'), title)
        assert current()['arrival_date'] == '2026-12-21'
        stale = inbox(MOSES, 'Shipment update', parcel + 'ETA December 19', carrier, day=11)
        assert stale['state'] == 'Review' and current()['arrival_date'] == '2026-12-21'
        pending = inbox(MOSES, 'Shipment delayed', parcel + 'Delivery date pending', carrier, day=13)
        assert pending['state'] == 'Approved' and not current()['arrival_date']
        job = dict(id=original['job_id'])
        tracking.attach([job], [current()])
        assert 'pending' in job['shipment_labels'][0].lower()
        final = inbox(MOSES, 'Package delivered', parcel, carrier, day=15)
        assert final['state'] == 'Approved'
        late = inbox(MOSES, 'Shipment update', parcel + 'ETA December 23', carrier, day=16)
        assert late['state'] == 'Review'
        order = current()
        assert order['shipment_notices'][code]['delivered'] and not order['arrival_date']
        assert order['status'] == 'Ordered' and not order.get('received_status')

        for to in (MOSES, ATLAS):
            promo = inbox(to, *PROMOS[i], sender=f'news{n}@example.test')
            assert promo['kind'] == ('Spam' if to == MOSES else 'Inquiry'), promo['subject']
            assert promo.get('fields', promo).get('mail_signal') == 'promotion'
            question = inbox(to, f'Quote request {n}', 'Could you quote a new door? Learn more. Unsubscribe.',
                             sender=f'customer{n}@example.test')
            assert question['kind'] == ('Estimate request' if to == MOSES else 'Inquiry')
            assert question['state'] == 'Review' and not question.get('reply_id')
            assert not question.get('fields', question).get('mail_signal')
            bill = BILL.replace('VL-402', f'VL-{500 + n}').replace('PO # PO-201', '')
            invoice = inbox(to, 'Supplier bill', bill)
            assert invoice.get('fields', invoice)['auto_filing']['collection'] == 'bills'
            receipt = FUEL.replace('R-550', f'R-{600 + n}').replace('42.25', f'{n + 25}.25')
            paid = inbox(to, 'Fuel receipt', receipt + '\nLearn more. Unsubscribe.', replay=to == ATLAS)
            assert paid.get('fields', paid)['auto_filing']['collection'] == 'expenses'
    with center.database(req) as db:
        assert db.execute('SELECT count(*) FROM cases').fetchone()[0] == 50
    with atlas.database(req) as db:
        assert db.execute('SELECT count(*) FROM tickets').fetchone()[0] == 20
    # Verify the actual registers, including amounts and repeat delivery protection.
    for platform in ('pds', 'sdc'):
        for collection, amounts in (
            ('bills', [14052] * 5),
            ('expenses', [100 * (batch * 5 + index + 25) + 25 for index in range(5)]),
        ):
            _, register = mail_finance.record_store(req, platform, collection)
            stored = json.loads(register.read_text())
            assert sorted(cents(row['amount']) for row in stored) == amounts


def test_ambiguous_delays_stay_in_review(req, inbox):
    path, _ = orders._paths(req)
    orders._write(path, [dict(id='one', po_number='PO-05000', status='Ordered')])
    carrier = 'updates@fedex.test'
    parcel = 'FedEx tracking #888888880000. '
    assert inbox(MOSES, 'Shipment update PO-05000', parcel + 'ETA Dec 18')['state'] == 'Approved'
    before = orders._read(path, [])
    for detail in (
        'ETA Dec 17 to Dec 21', 'ETA Dec 17–21', 'ETA Dec 18 or 19',
        'ETA Dec 18. ETA Dec 21', 'ETA Dec 18. Delivery date pending.',
        'Was Dec 18. Revised ETA Dec 21', 'ETA Dec 21. Changed address.',
        'ETA Dec 21. PO-05001', 'ETA Dec 21. Will this work?',
        'ETA Dec 21. Please confirm.', 'ETA Dec 21. Out of stock.',
        'ETA Dec 21. Another parcel 888888880001.',
        'ETA Dec 21. Canceled.', 'ETA 02/30/2027', 'Weather advisory.',
    ):
        row = inbox(MOSES, 'Delivery delayed', parcel + detail, carrier, day=12)
        assert row['state'] == 'Review' and not row.get('auto_shipment'), detail
    for sender, day, auth in (
        (carrier, 12, 'fail'), ('updates@ups.test', 12, 'pass'), (OFFICE, 12, 'pass'),
        ('updates@fedex.test.example.test', 12, 'pass'), (carrier, 10, 'pass'),
    ):
        row = inbox(MOSES, 'Delivery delayed', parcel + 'ETA Dec 21', sender, day=day, auth=auth)
        assert row['state'] == 'Review' and not row.get('auto_shipment')
    assert orders._read(path, []) == before
    body = parcel + 'Revised ETA Dec 21. https://www.fedex.com/fedextrack/?trknbr=888888880000'
    assert inbox(MOSES, 'Shipment delayed', body, carrier, day=13)['state'] == 'Approved'
    assert orders._read(path, [])[0]['arrival_date'] == '2026-12-21'


def test_desktop_tracking_followup(req, desktop, inbox):
    refresh(req)
    carrier = 'updates@fedex.test'
    parcel = 'FedEx tracking #888888880000. PO #70001. '
    first = inbox(MOSES, 'Shipment update PO #70001', parcel + 'ETA Dec 18')
    assert first['auto_shipment']['desktop_only']
    for day, title, detail in (
        (12, 'Delivery delayed', 'ETA pending'),
        (13, 'Shipment delayed', 'New estimated delivery Dec 21'),
        (14, 'Package delivered', ''),
    ):
        updated = inbox(MOSES, title, parcel + detail, carrier, day=day)
        assert updated['state'] == 'Approved' and updated['order_id'] == first['order_id']
    assert inbox(MOSES, 'Shipment delayed', parcel + 'ETA Dec 23', carrier, day=15)['state'] == 'Review'
    assert not orders._paths(req, create=False)[0].exists()


def test_transactional_mail_with_marketing_subject(req, inbox):
    # A branded footer alone must not suppress evidence or a request requiring staff.
    for to in (MOSES, ATLAS):
        row = inbox(to, 'Our holiday greetings', RECEIPT + '\nLearn more. Unsubscribe.')
        assert row['kind'] == 'Expense receipt' and not row.get('fields', row).get('mail_signal')
        row = inbox(to, 'Re: Friday newsletter', 'Can you please schedule a repair? Learn more. Unsubscribe.')
        assert row['state'] == 'Review' and not row.get('fields', row).get('mail_signal')
