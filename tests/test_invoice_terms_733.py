from pypdf import PdfReader
from app.services.documents_store import DocumentsStore
from app.services.invoice_terms import due_date
from app.services import moses_pds_document_email as mail
from app.services.pds_invoice_tracker import reminder_copy
from test_moses_document_email_format_608 import make_context


def test_invoice_and_customer_messages_share_due_date(tmp_path,make_context):
    ctx = make_context('invoice')
    store = DocumentsStore(tmp_path)
    invoice = store.create_pdf('invoice',dict(ctx.doc,date='2026-12-07',terms='Net 30'))
    ctx.doc.update(terms=invoice["terms"], due_date=invoice["due_date"])
    assert invoice['due_date'] == '2027-01-06'
    assert 'January 6, 2027' in PdfReader(store.dir/invoice['filename']).pages[0].extract_text()
    assert 'Payment is due on January 6, 2027.' in mail.preview(ctx.request,'invoice',ctx.number)['text']
    _, text = reminder_copy(dict(number=ctx.number,qb_number='123',status='Open',due=invoice['due_date']))
    assert 'January 6, 2027' in text
    assert due_date('Net 30','2028-02-01') == '2028-03-02'
    assert due_date('Due on receipt','2026-12-07') == '2026-12-07'
    assert due_date('Progress billing','2026-12-07') == ''
