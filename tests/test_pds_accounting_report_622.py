import pytest
from fastapi import HTTPException
from app.routers.accounting import invoice_register
from test_moses_567_quickbooks_handoff import setup_request, mark_sent


def test_report_reads_saved_invoice_tax_and_rechecks_issued_copy(tmp_path):
    req, invoice=setup_request(tmp_path, role='office')
    req.session['accounting_pin_user']='admin'
    assert not invoice_register(req)['invoices'][0]['resend_accepted']
    mark_sent(req)
    row=invoice_register(req)['invoices'][0]
    assert row['resend_accepted'] and row['calculation_verified']
    assert [row[k] for k in ('subtotal','taxable_sales','nontaxable_sales','tax','total')]==['240.00','40.00','200.00','3.10','243.10']
    invoice.pop('tax_rate')
    assert not invoice_register(req)['invoices'][0]['calculation_verified']
    (tmp_path/'documents'/'JS00021.pdf').write_bytes(b'%PDF-1.5 new copy')
    assert not invoice_register(req)['invoices'][0]['resend_accepted']


def test_office_report_enforces_workspace_and_pin(tmp_path):
    req,_=setup_request(tmp_path)
    with pytest.raises(HTTPException) as error: invoice_register(req)
    assert error.value.status_code==403
    req.session.update(accounting_pin_user='admin',active_platform='sdc')
    with pytest.raises(HTTPException) as error: invoice_register(req)
    assert error.value.status_code==403
