"""Read-only Desktop directory and accounting number round trips, using actual SOAP routes."""
from io import BytesIO
from types import SimpleNamespace
import json
from xml.etree import ElementTree as ET

import pytest
from pypdf import PdfReader
from app.services.crm_store import CRMStore
from app.services.documents_store import DocumentsStore
from app.routers.documents import router as documents_router
from test_pds_qbwc_621 import BASE, FILE, client, desktop_status, result_xml, rpc, setup

CURSOR = '{01f84975-f7ee-4d63-bf5c-913df7b30adb}'
DAY = '2026-12-02'


def send(client, ticket):
    return ET.fromstring(rpc(client, 'sendRequestXML', ticket=ticket, strCompanyFileName=FILE)).find('QBXMLMsgsRq')[0]


def finish_header_refresh(client, ticket, progress):
    # Existing transaction fixtures have no native AR invoices. Simulate Desktop's
    # final empty header page when that background query follows their work.
    if progress == '99':
        profile=json.loads((client.app.state.data_dir / 'pds_quickbooks_desktop.json').read_text())
        if profile['items']['session']['stage']=='bill_ready':
            query=send(client,ticket)
            assert query.tag=='BillQueryRq'
            return accept(client,ticket,response(query,iteratorRemainingCount='0'))
        if profile['items']['session']['stage']=='estimate_ready':
            query=send(client,ticket)
            assert query.tag=='EstimateQueryRq'
            return accept(client,ticket,response(query,iteratorRemainingCount='0'))
    if progress == '98':
        query = send(client,ticket)
        assert query.tag == 'PurchaseOrderQueryRq'
        return accept(client,ticket,response(query,iteratorRemainingCount='0'))
    if progress == '90':
        profile = json.loads((client.app.state.data_dir / 'pds_quickbooks_desktop.json').read_text())
        if profile['items']['session']['stage'] == 'ar_ready':
            rs = response(send(client, ticket), iteratorRemainingCount='0')
            return accept(client, ticket, rs)
    return progress


def accept(client, ticket, rs):
    root = ET.Element('QBXML')
    ET.SubElement(root, 'QBXMLMsgsRs').append(rs)
    progress = rpc(client, 'receiveResponseXML', ticket=ticket, response=ET.tostring(root, encoding='unicode'))
    return finish_header_refresh(client, ticket, progress)


def begin(client, auth):
    ticket, target = rpc(client, 'authenticate', **auth)
    assert target == FILE and send(client, ticket).tag == 'CompanyQueryRq'
    progress = rpc(client, 'receiveResponseXML', ticket=ticket, response=result_xml('PDS Test'))
    return ticket, finish_header_refresh(client, ticket, progress)


def close(client, ticket):
    assert rpc(client, 'closeConnection', ticket=ticket) == 'Done'


def element(parent, tag, fields):
    child = ET.SubElement(parent, tag)
    for name, value in fields.items():
        if isinstance(value,dict):
            element(child,name,value)
        else:
            ET.SubElement(child,name).text = value
    return child


def response(query, **attrs):
    return ET.Element(query.tag.replace('Rq','Rs'), requestID=query.get('requestID'), statusCode='0', **attrs)


@pytest.fixture
def ready(client, tmp_path, monkeypatch):
    monkeypatch.setenv('DOORKS_DATA_DIR', str(tmp_path))
    app = client.app
    app.state.crm_store = crm = CRMStore(tmp_path)
    app.state.documents_store = docs = DocumentsStore(tmp_path)
    app.state.require_key = lambda *_: 'office_admin'
    app.include_router(documents_router)
    local = crm.create_customer({'company_name':'PDS Fixture Customer','email':'old@example.test',
                                'invoice_email':'ap@example.test','address':'Separate jobsite'})
    job = {'id':'job-1','job_number':'1226-01','customer':local['company_name'],'address':'Job site'}
    app.state.calendar_store = SimpleNamespace(list_jobs=lambda:[job])
    for folder, data in [
        ('pds_suppliers',[{'id':'s1','name':'Test Door Supply','email':'old-vendor@example.test'}]),
        ('pds_purchase_orders',[{'id':'po1','po_number':'PO-00005','date':DAY,'status':'Ordered',
          'vendor':'Test Door Supply','supplier_id':'s1','job_id':'job-1','customer':job['customer'],
          'work_order':job['job_number'],'line_items':json.dumps([{'item':'Closer','quantity':1,'rate':490}]),
          'shipping':0,'tax':0,'total':'490.00'}])]:
        directory = tmp_path / folder
        directory.mkdir(exist_ok=True)
        (directory/'records.json').write_text(json.dumps(data))
    auth=setup(client)
    ticket, progress=begin(client,auth)
    assert progress=='100'
    close(client,ticket)
    docs.create_pdf('invoice', {'number':'JS00029','job_id':'job-1','job_number':job['job_number'],
        'customer_id':local['id'],'customer':job['customer'],'date':DAY,'tax_rate':7.75,'terms':'Net 30',
        'items':[{'description':'Test item','qty':1,'rate':100,'taxable':True}]})
    return auth,local


def catalog(client,auth):
    assert client.post(BASE+'/directory/read',json={'confirm':True}).is_success
    ticket, progress=begin(client,auth)
    assert progress=='1'
    assert rpc(client,'authenticate',**auth)[1]=='none'
    query=send(client,ticket)
    assert query.tag=='CustomerQueryRq' and query.get('iterator')=='Start'
    rs=response(query,iteratorRemainingCount='1',iteratorID=CURSOR)
    element(rs,'CustomerRet',{'ListID':'cu1','FullName':'PDS Fixture Customer','IsActive':'true',
            'Email':'office@example.test','BillAddress':{'Addr1':'1 Billing Way'}})
    element(rs,'CustomerRet',{'ListID':'child','FullName':'PDS Fixture Customer:Site','Sublevel':'1'})
    assert accept(client,ticket,rs)=='25'
    assert accept(client,ticket,rs)=='25'
    query=send(client,ticket)
    assert query.get('iterator')=='Continue' and query.get('iteratorID')==CURSOR
    rs=response(query,iteratorRemainingCount='0')
    element(rs,'CustomerRet',{'ListID':'inactive','Name':'Inactive','IsActive':'false'})
    assert accept(client,ticket,rs)=='50'
    query=send(client,ticket)
    assert query.tag=='VendorQueryRq' and query.get('iterator')=='Start'
    rs=response(query,iteratorRemainingCount='0')
    element(rs,'VendorRet',{'ListID':'v1','Name':'Door Supply, Inc.','Phone':'555-0100'})
    assert accept(client,ticket,rs)=='100'
    close(client,ticket)
    result=desktop_status(client)['directory']
    assert result['counts']=={'Customer':1,'Vendor':1}
    return result['run']


def link(client,kind,local):
    path=BASE+'/directory/'+kind
    data=client.get(path,params={'local':local,'term':'Fixture' if kind=='customers' else 'Door'}).json()
    chosen=data['items'][0]
    payload=dict(local=local,remote=chosen['id'],run=data['run'],name=data['local_name'],previous=data['linked_id'])
    assert client.post(path+'/link',json=payload).status_code==200
    return payload


def test_directory_roles_staging_and_selective_contact_copy(client,ready):
    auth,local=ready
    before=catalog(client,auth)
    path=BASE+'/directory/customers'
    for headers in ({'office-role':'office'},{'office-role':'tech'},{'workspace':'sdc'}):
        assert client.get(path,headers=headers).status_code==403
        assert client.post(BASE+'/directory/read',json={'confirm':True},headers=headers).status_code==403
    target=link(client,'customers',local['id'])
    target.pop('name');target['previous']={'email':'stale@example.test'}
    assert client.post(path+'/contacts',json=target).status_code==409
    target['previous']={'email':'old@example.test','address':''}
    assert client.post(path+'/contacts',json=target).status_code==200
    updated=client.app.state.crm_store.list_customers()[0]
    assert updated['email']=='office@example.test' and updated['billing_address']=='1 Billing Way'
    assert updated['address']=='Separate jobsite' and updated['invoice_email']=='ap@example.test'
    assert client.post(BASE+'/directory/read',json={'confirm':True}).is_success
    ticket,_=begin(client,auth)
    query=send(client,ticket)
    assert accept(client,ticket,response(query,iteratorRemainingCount='20'))=='-1'
    assert desktop_status(client)['directory']['run']==before
    assert client.get(path,params={'local':local['id']}).json()['linked_id']=='cu1'


def prepare(client,kind):
    path='/pds-quickbooks/'
    if kind=='invoice':
        row=client.get(path+'invoices').json()['invoices'][0]
        assert client.post(path+'prepare-invoice',json={'invoice_number':row['number'],'confirm':True,
                'without_email':True,'fingerprint':row['document_version']}).is_success
    else:
        row=client.get(path+'purchase-orders').json()['purchase_orders'][0]
        assert client.post(path+'prepare-po',json={'po_number':row['number'],'confirm':True,'fingerprint':row['fingerprint']}).is_success
    return row['number']


@pytest.mark.parametrize('kind,entity,party_id,issued',[
    ('invoice','Invoice','cu1','006240'), ('supplier_po','PurchaseOrder','v1','P-01234')])
def test_number_roundtrip_and_ambiguity(client,ready,kind,entity,party_id,issued):
    auth,local=ready
    catalog(client,auth)
    number=prepare(client,kind)
    path=BASE+'/numbers/'+kind+'/'+number
    assert client.post(path+'/check',json={}).status_code==409
    link(client,'customers',local['id']) if kind=='invoice' else link(client,'suppliers','s1')
    preview=client.get('/pds-quickbooks/sync-preview/'+('invoices/' if kind=='invoice' else 'purchase-orders/')+number).json()
    assert preview['party_ref']['list_id']==party_id and preview['number_policy']=='quickbooks_assigns_number'
    party='CustomerRef' if kind=='invoice' else 'VendorRef'
    details={'TxnDate':DAY,party:{'ListID':party_id},'RefNumber':issued,'TxnID':'t1'}
    details.update({'Subtotal':'100','SalesTaxTotal':'7.75'} if kind=='invoice' else {'TotalAmount':'490.00'})
    # Same party/date/amount twice must never silently choose an entry.
    check=client.post(path+'/check',json={}).json()
    ticket,_=begin(client,auth)
    query=send(client,ticket)
    assert query.tag==entity+'QueryRq' and query.findtext('EntityFilter/ListID')==party_id
    assert query.findtext('TxnDateRangeFilter/FromTxnDate')==DAY
    rs=response(query)
    element(rs,entity+'Ret',details);element(rs,entity+'Ret',dict(details,TxnID='t2',RefNumber='123'))
    assert accept(client,ticket,rs)=='100'
    close(client,ticket)
    assert client.post(path+'/confirm',json={'check_id':check['id']}).status_code==409
    check=client.post(path+'/check',json={'reference':issued}).json()
    ticket,_=begin(client,auth)
    query=send(client,ticket)
    assert query.findtext('RefNumber')==issued
    rs=response(query);element(rs,entity+'Ret',details)
    assert accept(client,ticket,rs)=='100'
    close(client,ticket)
    for _ in range(2):
        assert client.post(path+'/confirm',json={'check_id':check['id']}).json()=={'number':issued}
    hub=client.get('/pds-quickbooks/'+('invoices' if kind=='invoice' else 'purchase-orders')).json()
    row=hub['invoices' if kind=='invoice' else 'purchase_orders'][0]
    assert row['quickbooks_number']==issued and row['number']==number
    if kind=='invoice':
        download=client.get('/documents/download/'+number+'.pdf')
        text=PdfReader(BytesIO(download.content)).pages[0].extract_text()
        assert issued in text and number in text
        original=client.app.state.documents_store.dir/(number+'.pdf')
        assert issued not in PdfReader(original).pages[0].extract_text()
        client.app.state.documents_store.update_document(number+'.pdf',{'work':'Edited after acceptance'})
        assert client.get('/documents/download/'+number+'.pdf').status_code==409
    plan=client.get('/pds-quickbooks/numbering').json()
    assert plan['policies']['estimate']=='doorks_only'
    assert client.post(BASE+'/numbers/estimate/RE00021/check',json={}).status_code==422


@pytest.mark.parametrize('field,value',[
    ('CustomerRef', {'ListID':'other'}), ('TxnDate','2026-12-03'), ('SalesTaxTotal','0'),
    ('Subtotal','99.99'), ('CurrencyRef',{'FullName':'Canadian Dollar'}), ('TxnID',''), ('RefNumber',''),
])
def test_lookalike_transaction_cannot_confirm(field, value):
    from app.services.pds_desktop_numbers import transaction_matches
    fields = {'CustomerRef':{'ListID':'c1'},'TxnDate':DAY,'TxnID':'t1', 'RefNumber':'0007',
              'Subtotal':'100','SalesTaxTotal':'7.75'}
    fields[field] = value
    row = element(ET.Element('InvoiceQueryRs'), 'InvoiceRet', fields)
    check = {'party':'c1','reference':'','date':DAY,'subtotal':'100','tax':'7.75','total':'107.75'}
    assert not transaction_matches(row, check, 'Invoice', 'CustomerRef')


def test_stale_catalog_and_changed_source_cannot_confirm(client,ready):
    auth, local = ready
    first = catalog(client, auth)
    target = link(client, 'customers', local['id'])
    assert catalog(client, auth) != first
    assert client.post(BASE+'/directory/customers/link',json=target).status_code == 409
    number = prepare(client, 'invoice')
    path = BASE+'/numbers/invoice/'+number
    check = client.post(path+'/check',json={}).json()
    ticket,_ = begin(client,auth)
    rs = response(send(client,ticket))
    element(rs, 'InvoiceRet', {'CustomerRef':{'ListID':'cu1'},'TxnDate':DAY, 'TxnID':'t1','RefNumber':'0007',
                               'Subtotal':'100','SalesTaxTotal':'7.75'})
    assert accept(client,ticket,rs) == '100'
    close(client,ticket)
    client.app.state.documents_store.update_document(number+'.pdf', {'work':'Revised scope'})
    assert client.post(path+'/confirm',json={'check_id':check['id']}).status_code == 409
    assert not (client.app.state.data_dir/'pds_quickbooks_verified_refs.json').exists()
