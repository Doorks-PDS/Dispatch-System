"""Supplier mail, downloads and Desktop receipts share one Doorks order identity."""
import base64
from io import BytesIO
import json

import pytest
from fastapi import HTTPException
from pypdf import PdfReader

from app.routers import pds_purchase_orders as orders
from app.services import moses_email_transport as transport, moses_po_delivery as mail
from app.services import pds_desktop_directory as directory, pds_desktop_numbers as desktop
from app.services import pds_qbwc as connector, pds_quickbooks_numbering as numbering
from app.services import pds_quickbooks_purchase_orders as queue
from test_pds_office_654 import purchase


@pytest.fixture
def supplier(tmp_path, monkeypatch):
    req, path, po, _ = purchase(tmp_path, monkeypatch)
    monkeypatch.setenv('PDS_QUICKBOOKS_EDITION', 'desktop')
    monkeypatch.setenv('PDS_QBWC_PUBLIC_URL', 'https://fixture.example.test')
    record = dict(company='Local', username='fixture', file='fixture.qbw',
                  origin=connector._origin(), verified_at=directory.now())
    connector._store(connector._path(req), record)
    sent = []

    def accept(request, timeout):
        sent.append(json.loads(request.data))
        result = BytesIO(b'{"id":"mock-delivery"}')
        result.status = 200
        return result

    monkeypatch.setattr(transport, 'urlopen', accept)

    def link(number='00763', company=None):
        numbering._store_verified_reference(
            req, kind='supplier_po', doorks_number=po['po_number'],
            company_id=company or directory.company_scope(record), quickbooks_id='txn1',
            quickbooks_number=number, checked_against_provider=True,
            source_details=dict(source_hash=desktop.source_hash('supplier_po', po)))

    return req, path, sent, link


def printed(content):
    pdf = PdfReader(BytesIO(content))
    assert pdf.metadata.title == 'Purchase Order PO-00123'
    first = pdf.pages[0].extract_text()
    assert 'PURCHASE ORDER\nPO-00123' in first
    assert all(f'PO-00123 · {n}' in ' '.join(page.extract_text().split()) for n, page in enumerate(pdf.pages, 1))
    return first


def test_same_po_before_sync_and_after_reviewed_resend(supplier):
    req, path, sent, link = supplier
    initial = mail.propose(req, 'pds', 'po1')['proposal']
    assert mail.decide(req, 'pds', initial['id'], True)['sent']
    assert 'QuickBooks' not in printed(base64.b64decode(sent[0]['attachments'][0]['content']))
    before = path.read_bytes(), queue._path(req).read_bytes()
    link()
    current, = orders.list_orders(req)['items']
    assert current['po_number'] == 'PO-00123' and current['quickbooks_number'] == '00763'
    with pytest.raises(HTTPException, match='already sent'):
        mail.propose(req, 'pds', 'po1')
    again = mail.propose(req, 'pds', 'po1', resend_of=initial['id'])['proposal']
    assert again['quickbooks_number'] == '00763'
    assert again['subject'] == initial['subject'] == 'Purchase Order PO-00123'
    assert mail.decide(req, 'pds', again['id'], True)['sent']
    assert len(sent) == 2 and sent[1]['subject'] == initial['subject']
    assert 'purchase order PO-00123.\nQuickBooks reference #00763' in sent[1]['text']
    attachment, = sent[1]['attachments']
    assert attachment['filename'] == 'PO-00123.pdf'
    download = orders.order_pdf('po1', req)
    assert 'PO-00123.pdf' in download.headers['Content-Disposition']
    for content in (download.body, base64.b64decode(attachment['content'])):
        text = printed(content)
        assert text.index('PO-00123') < text.index('QuickBooks reference') < text.index('00763')
    assert before == (path.read_bytes(), queue._path(req).read_bytes())


def test_previous_template_requires_explicit_resend(supplier):
    req, _, sent, link = supplier
    link()
    current = mail.propose(req, 'pds', 'po1')['proposal']
    history = mail._path(req, 'pds')
    row, = mail._read(history)
    row['snapshot'].update(subject='Purchase Order 00763', text='Please find attached purchase order 00763.')
    row.update(state='sent', fingerprint=mail._fingerprint(row['snapshot']))
    mail._write(history, [row])
    with pytest.raises(HTTPException, match='already sent'):
        mail.propose(req, 'pds', 'po1')
    assert mail.propose(req, 'pds', 'po1', resend_of=current['id'])['proposal']['subject'] == 'Purchase Order PO-00123'
    assert mail.history(req, 'pds', 'po1')[0]['subject'] == 'Purchase Order 00763'
    assert not sent


def test_reference_requires_review_of_exact_order_version(supplier):
    req, path, sent, link = supplier
    old = mail.propose(req, 'pds', 'po1')['proposal']
    link()
    with pytest.raises(HTTPException, match='prepare a new proposal'):
        mail.decide(req, 'pds', old['id'], True)
    order, = json.loads(path.read_text())
    path.write_text(json.dumps([dict(order, ship_to='New address')]))
    with pytest.raises(HTTPException, match='changed after QuickBooks verification'):
        mail.propose(req, 'pds', 'po1')
    assert '00763' not in printed(orders.order_pdf('po1', req).body)
    assert not sent


@pytest.mark.parametrize('options', [dict(company='another-company'), dict(number='PO-00123')])
def test_no_other_company_or_repeated_reference(supplier, options):
    req, _, _, link = supplier
    link(**options)
    snapshot = mail._snapshot(req, 'pds', 'po1')
    assert snapshot['subject'] == 'Purchase Order PO-00123'
    assert 'QuickBooks reference' not in snapshot['text']
    assert 'QuickBooks reference' not in printed(orders.order_pdf('po1', req).body)


def test_local_number_precedes_legacy_document_number(supplier):
    req, path, sent, link = supplier
    order, = json.loads(path.read_text())
    path.write_text(json.dumps([dict(order, document_number='00763')]))
    link()
    preview = mail.propose(req, 'pds', 'po1')['proposal']
    assert preview['subject'] == 'Purchase Order PO-00123'
    assert preview['attachment_filename'] == 'PO-00123.pdf'
    assert not sent
