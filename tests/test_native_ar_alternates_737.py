from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest
from app.services import pds_native_receivables as ar, pds_alternate_fields as alternate
from test_pds_qbwc_621 import client, setup, rpc, result_xml
from test_pds_desktop_matching_639 import send, response, accept, close, element


def test_native_receivables_roundtrip(client, monkeypatch):
    from app.services import pds_qbwc, pds_quickbooks_numbering
    req=SimpleNamespace(app=client.app)
    auth=setup(client)
    def begin():
        ticket,_=rpc(client,'authenticate',**auth)
        assert send(client,ticket).tag=='CompanyQueryRq'
        return ticket,rpc(client,'receiveResponseXML',ticket=ticket,response=result_xml('PDS'))
    ticket,progress=begin()
    assert progress=='100'
    close(client,ticket)
    ticket,progress=begin()
    assert progress=='90'
    query=send(client,ticket)
    assert query.tag=='InvoiceQueryRq' and query.findtext('ModifiedDateRangeFilter/FromModifiedDate')=='2026-12-09T00:00:00'
    rs=response(query,iteratorRemainingCount='1',iteratorID='cursor')
    def add(rs,txn,created,balance='12.50'):
        element(rs,'InvoiceRet',dict(TxnID=txn,TimeCreated=created,RefNumber='31500',TxnDate='2026-12-01',
            DueDate='2026-12-31',CustomerRef={'FullName':'Test'},ShipAddress={'Addr1':'Site 1'},
            Subtotal='12',SalesTaxTotal='.50',BalanceRemaining=balance))
    add(rs,'old','2026-12-08T23:59:00')
    add(rs,'new','2026-12-09T01:00:00')
    assert accept(client,ticket,rs)=='95'
    import json
    record=json.loads(pds_qbwc._path(req).read_text())['items']
    assert ar.tickets(req,record)==[]
    query=send(client,ticket)
    assert query.get('iteratorID')=='cursor'
    rs=response(query,iteratorRemainingCount='0')
    add(rs,'posted','2026-12-09T09:00:00')
    monkeypatch.setattr(pds_quickbooks_numbering,'_references',lambda req:{'invoice:JS1':dict(quickbooks_company_id=ar.directory.company_scope(record),quickbooks_record_id='posted')})
    assert accept(client,ticket,rs)=='100'
    close(client,ticket)
    row,=ar.tickets(req,record)
    assert (row['txn'],row['total'],row['jobsite'],row['due'])==('new','12.50','Site 1','2026-12-31')
    ticket,_=begin()
    rs=response(send(client,ticket),iteratorRemainingCount='0')
    add(rs,'new','2026-12-09T01:00:00','0')
    assert accept(client,ticket,rs)=='100'
    row,=ar.tickets(req,record)
    assert row['balance']=='0'


@pytest.mark.parametrize('kind,label',[('estimate','Estimate'),('invoice','Invoice'),('purchase_order','Purchase Order')])
def test_alternate_amounts(kind,label):
    raw=f'{label} #RE10\nCustomer: Test Business\nScope: Replace closer\nSubtotal 1,000.00\nFreight $20\nSales Tax 77.50\nGrand Total $1,097.50\nBalance due 0'
    fields=alternate.from_text(raw,kind)
    assert fields=={'total':'1097.50','subtotal':'1000.00','tax':'77.50','freight':'20.00','customer':'Test Business','scope':'Replace closer','document_number':'RE10'}
    assert alternate.from_text(raw+'\nOur cost: $510.00',kind)['cost']=='510.00'
    assert alternate.clean({'total':0,'cost':'NaN'})=={'total':'0.00'}


def test_original_pdf_and_approved_amounts(tmp_path,monkeypatch):
    import asyncio
    import json
    from io import BytesIO
    from reportlab.pdfgen.canvas import Canvas
    from starlette.datastructures import UploadFile
    from app.routers import document_vault as vault
    req=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path)),state=SimpleNamespace(auth_role='office_admin',auth_user={'name':'Fixture'}))
    monkeypatch.setattr(vault,'guard',lambda *args:'office_admin')
    monkeypatch.setattr(vault,'allowed_reference',lambda *args,**kwargs:None)
    monkeypatch.delenv('OPENAI_API_KEY',raising=False)
    pdf=BytesIO()
    canvas=Canvas(pdf)
    for i,line in enumerate(['Estimate #RE14','Grand total $3,500','Our cost $1,900','Scope: Install closer']):
        canvas.drawString(20,700-i*20,line)
    canvas.save()
    pdf.seek(0)
    upload=UploadFile(pdf,filename='quote.pdf')
    result=asyncio.run(vault.preview_file('pds',req,'estimate',upload))
    fields=result['fields']
    assert fields['total']=='3500.00' and fields['cost']=='1900.00'
    fields['cost']='1880.00'
    pdf.seek(0)
    item=asyncio.run(vault.create('pds',req,'estimate','','RE14','','','job','',json.dumps(fields),'business',upload))['item']
    assert item['extracted']['cost']=='1880.00' and item['original_filename']=='quote.pdf'
