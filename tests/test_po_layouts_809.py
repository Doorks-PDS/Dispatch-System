"""Common table layouts from plain-text multipart mail and misleading confirmations."""
import pytest

from test_po_evidence_809 import ctx, req, deliver, seed, ORDER, orders


@pytest.mark.parametrize('body',[
    'Thank you for your order.\nCustomer PO #:\n00127\nShip via: ground',
    'Customer PO Number\n127\nShip to\nMain Warehouse\nOrder confirmed.',
    'Customer P/O #: \u00a0\n\u00a0127\nOrder received.',
    'P.O. No.\r\n00127\r\nWe received your order.',
    'Your PO\u00a0#\u00a0127\nThank you for your order.',
    'Customer PO #\nPO-00127\nSales order #31060\nYour order has been confirmed.',
    'Your PO #: 00127\nOrder received.\nPlease do not reply to this message.',
])
def test_mail_table_value_below_label(req,monkeypatch,body):
    original=seed(req)
    row=deliver(req,monkeypatch,'Fwd: Order confirmation',body)
    assert row.get('order_id')=='order', (row['kind'],row.get('po_number'),row.get('auto_reason'))
    assert orders._read(original,[])==[ORDER]


@pytest.mark.parametrize('body',[
    'This order was rejected.',
    'This order has been denied.',
    'Order failed. Retry payment.',
    'We have not received your purchase order.',
    'Your order hasn’t been confirmed.',
    'Your order is no longer valid.',
    'We cannot accept your order.',
    'Thank you for your order. Payment failed.',
    'Your order is suspended until payment clears.',
    'This is a test order.',
    'Please disregard the purchase order below.',
    'Contact us to confirm your ship-to address.',
    'See PO Number\n127 and 759',
    'See PO #\n759',
    'Customer P/O #:\u00a0\n\u00a0759',
    'This shipment was refused.',
    'This invoice is for order #559.',
    'Can we deliver next week instead?',
])
def test_negative_or_conflicting_text_beats_confirmation_subject(req,monkeypatch,body):
    original=seed(req)
    row=deliver(req,monkeypatch,'Fwd: Order confirmation PO-00127',body)
    assert not row.get('order_id') and row['state']=='Review'
    assert orders._read(original,[])==[ORDER]
