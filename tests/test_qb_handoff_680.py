"""Run PDS handoff routes and the Web Connector protocol with a disposable company."""
import hashlib
import json
from types import SimpleNamespace
from xml.etree import ElementTree as ET

from test_pds_desktop_matching_639 import (
    BASE, DAY, accept, begin, catalog, client, close, desktop_status, element, link,
    ready, response, send,
)
from test_pds_desktop_posting_640 import check_replies, poll, respond
from app.services import pds_desktop_posting as posting, pds_desktop_items as items
from app.services import pds_desktop_directory as directory


def test_manual_batch_only_prepares_explicit_and_unchanged_documents(client, ready, tmp_path):
    path = tmp_path/'pds_purchase_orders'/'records.json'
    orders = json.loads(path.read_text())
    orders[0]['status'] = 'Draft'
    orders.append(dict(orders[0], id='cancelled', po_number='PO-00006', status='Cancelled'))
    path.write_text(json.dumps(orders))
    base = '/pds-quickbooks/'
    invoice = client.get(base+'invoices').json()['invoices'][0]
    po, cancelled = sorted(client.get(base+'purchase-orders').json()['purchase_orders'], key=lambda r:r['number'])
    def doc(row, kind, manual):
        return dict(kind=kind, number=row['number'], without_email=manual,
                    fingerprint=row['document_version'] if manual and kind=='invoice' else row['fingerprint'])
    def prepare(entries):
        result = client.post(base+'prepare-batch', json=dict(confirm=True,
              company_scope=desktop_status(client)['company_scope'], documents=entries))
        assert result.is_success, result.text
        return [r['result'] for r in result.json()['documents']]
    assert invoice['can_prepare_without_email'] and po['can_prepare_without_email']
    assert not cancelled['can_prepare_without_email']
    assert prepare([doc(invoice,'invoice',False),doc(po,'supplier_po',False)]) == ['Requires individual review']*2
    batch = [doc(invoice,'invoice',True), doc(po,'supplier_po',True), doc(cancelled,'supplier_po',True)]
    assert prepare(batch) == ['Prepared','Prepared','Requires individual review']
    assert prepare(batch) == ['Already prepared','Already prepared','Requires individual review']
    current = client.get(base+'invoices').json()['invoices'][0]
    assert current['ready'] and current['prepared_without_email'] and not current['resend_accepted']
    assert json.loads(path.read_text())[0]['status']=='Draft'
    orders[0]['vendor']='Changed vendor'
    path.write_text(json.dumps(orders))
    assert prepare(batch[1:2])==['Source changed since preview']


def test_charge_matches_and_visible_invoice_body_through_connector(client, ready):
    auth, customer = ready
    catalog(client,auth)
    link(client,'customers',customer['id'])
    remote = {'Services:Visit':'trip-id','Fuel Surcharge':'fuel-id','Labor:Technician':'single-id','Labor:Crew':'crew-id','Parts:Closer':'part-id'}
    assert client.post(BASE+'/items/read',json={'confirm':True}).is_success
    session,_=begin(client,auth)
    rs=response(send(client,session), statusSeverity='Info',iteratorRemainingCount='0')
    for name,ident in remote.items():
        element(rs,'ItemServiceRet',dict(FullName=name,ListID=ident))
    assert accept(client,session,rs)=='100'
    close(client,session)
    docs=client.app.state.documents_store
    for index,number in enumerate(['JS00280','JS00281']):
        day='2026-12-0'+str(index+1)
        lines=[dict(code=code,description=desc,qty=1,rate=10,taxable=False)
               for code,desc in [('TRIP','Trip Charge'),('FUEL','Fuel Surcharge'),('LABOR','Single Tech Labor · '+day),
                                 ('CREW' if index else 'LABOR','Crew Tech Labor · '+day),('DC-PART','Closer')]]
        lines[-1]['catalog_part_id']='closer'
        work='Invoice Includes - Main entrance automatic door repairs\nTechnicians replaced the closer and tested the door.'
        docs.create_pdf('invoice',dict(number=number,job_id='job-1',job_number='1226-01',customer=customer['company_name'],
            customer_id=customer['id'],date=day,po_number='CUSTOMER-22',work=work,items=lines,tax_rate=0,terms='Net 30'))
        row=next(r for r in client.get('/pds-quickbooks/invoices').json()['invoices'] if r['number']==number)
        audit=client.post('/pds-quickbooks/prepare-batch',json=dict(confirm=True,company_scope=desktop_status(client)['company_scope'],
                          documents=[dict(kind='invoice',number=number,without_email=True,fingerprint=row['document_version'])]))
        assert audit.json()['documents'][0]['result']=='Prepared'
        url=BASE+'/posting/invoice/'+number
        review=client.get(url).json()
        settings=review['saved_settings']
        if index:
            assert [line['match']['id'] for line in review['lines']]==list(remote.values())
            assert settings and settings['exempt_code']=='Non'
        payload=dict(confirm=True,token=review['token'],save_returned_number=False,item_run=review['item_catalog']['run'],
                     items=list(remote),item_ids=list(remote.values()),use_saved_matches=bool(index),
                     **(settings or {'terms':'Net 30','exempt_code':'Non'}))
        result=client.post(url,json=payload)
        assert result.is_success,result.text
        assert client.post(url,json=payload).status_code==409
        session,_=begin(client,auth)
        preflight=check_replies(poll(client,session))
        for row in preflight.findall('.//ItemNonInventoryRet'):
            row.find('ListID').text=remote[row.findtext('FullName')]
        for row in preflight.findall('.//SalesTaxCodeRet'):
            row.find('IsTaxable').text='false'
        assert respond(client,session,preflight)=='95'
        request=poll(client,session)[0]
        invoice=request.find('InvoiceAdd')
        assert invoice.findtext('PONumber')=='CUSTOMER-22'
        assert invoice.findtext('Other')=='1226-01'
        detail=invoice.findall('InvoiceLineAdd')
        assert [r.findtext('Desc') for r in detail[:-1]]==[l['description'] for l in lines]
        assert list(x.tag for x in detail[-1])==['Desc']
        assert number in detail[-1].findtext('Desc') and '1226-01' in detail[-1].findtext('Desc') and work in detail[-1].findtext('Desc')
        assert invoice.find('RefNumber') is None
        assert all(r.findtext('Rate')=='10.00' for r in detail[:-1])
        receipt=response(request,statusSeverity='Info')
        element(receipt,'InvoiceRet',dict(TxnID='txn-'+number,RefNumber=str(700+index),TxnDate=day,CustomerRef=dict(ListID='cu1'),Subtotal='50.00',SalesTaxTotal='0.00'))
        accept(client,session,receipt)
        close(client,session)
        assert desktop_status(client)['postings']['invoice:'+number]['state']=='created'


def test_company_service_settings_do_not_transfer_sales_tax(tmp_path):
    req=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path)))
    record=dict(username='office',file='local.QBW',company='Test',verified_at='today')
    row=ET.fromstring('<ItemServiceRet><ListID>svc</ListID><FullName>Trip Charge</FullName></ItemServiceRet>')
    items.save_page(req,record,{'run':'test'},[row],0)
    values=dict(lines=[dict(taxable=False,code='TRIP')],terms='Net 30',site='New site',tax_rate='0')
    history=dict(kind='invoice',state='created',txn='123',reference='400',scope=directory.company_scope(record),
        check={'party':'old'},values=dict(source_terms='Net 30',terms='30 days',exempt_code='Non',lines=[dict(taxable=False,item='Trip Charge')]))
    ledger={'items':{'invoice:old':history}}
    with directory.connection(req) as db:
        items.suggestions(db,record,ledger,'invoice',values['lines'])
        assert posting.saved_settings(db,record,ledger,'invoice',{'party':'new'},values)['terms']=='30 days'
        values['lines'][0]['taxable']=True
        assert posting.saved_settings(db,record,ledger,'invoice',{'party':'new'},values) is None

def test_invoice_emailed_during_manual_review_requires_fresh_preview(client, ready, tmp_path):
    base = '/pds-quickbooks/'
    row = client.get(base+'invoices').json()['invoices'][0]
    source = client.app.state.documents_store.dir / row['filename']
    snap = dict(kind='invoice', number=row['number'], job_id='job-1', job_number=row['job_number'],
                pdf_sha256=hashlib.sha256(source.read_bytes()).hexdigest())
    (tmp_path/'moses_pds_document_delivery_actions.json').write_text(json.dumps([dict(state='sent', snapshot=snap)]))
    payload = dict(confirm=True, company_scope=desktop_status(client)['company_scope'],
                   documents=[dict(kind='invoice', number=row['number'], without_email=True,
                                   fingerprint=row['document_version'])])
    result = client.post(base+'prepare-batch', json=payload)
    assert result.json()['documents'][0]['result'] == 'Source changed since preview'
    current = client.get(base+'invoices').json()['invoices'][0]
    assert current['ready'] and current['handoff_status'] == 'not_prepared'
