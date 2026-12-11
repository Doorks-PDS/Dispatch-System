from datetime import date,datetime,timedelta,timezone
import hashlib
import json

import pytest
from app.services import pds_invoice_tracker as tracker, moses_email_transport as transport
from test_pds_desktop_matching_639 import BASE,DAY,accept,begin,catalog,client,close,element,link,prepare,ready,response,send
from test_pds_qbwc_621 import rpc


@pytest.mark.parametrize('terms,days',[('Net 30',[15,28,29,30]),('net10',[5,8,9,10]),('Net 15',[7,13,14,15]),
                                        ('Net 5',[2,3,4,5]),('Due on Receipt',[0]),('100% materials deposit',[])])
def test_cadence(terms,days):
    start=date(2026,12,4)
    assert [(d-start).days for d in tracker.milestones(terms,start)]==days


def confirmed(client,ready,kind):
    auth,customer=ready
    catalog(client,auth)
    invoice=kind=='invoice'
    link(client,'customers' if invoice else 'suppliers',customer['id'] if invoice else 's1')
    number=prepare(client,kind)
    url=BASE+'/numbers/'+kind+'/'+number
    check=client.post(url+'/check',json={'reference':'683'}).json()
    ticket,_=begin(client,auth)
    rs=response(send(client,ticket))
    fields={'TxnDate':DAY,'RefNumber':'683','TxnID':'transaction'}
    if invoice:
        fields.update(CustomerRef={'ListID':'cu1'},Subtotal='100',SalesTaxTotal='7.75')
    else:
        fields.update(VendorRef={'ListID':'v1'},TotalAmount='490.00')
    element(rs,'InvoiceRet' if invoice else 'PurchaseOrderRet',fields)
    assert accept(client,ticket,rs)=='100'
    close(client,ticket)
    assert client.post(url+'/confirm',json={'check_id':check['id']}).is_success
    return number,fields


def enable(client,feature):
    status=client.get(BASE+'/tracker').json()
    payload=dict(feature=feature,enabled=True,company_scope=status['company_scope'])
    assert client.post(BASE+'/tracker',json=payload,headers={'office-role':'tech'}).status_code==403
    assert client.post(BASE+'/tracker',json=payload).is_success


def test_invoice_reminders_from_balance_receipts(client,ready,tmp_path,monkeypatch):
    auth,_=ready
    number,fields=confirmed(client,ready,'invoice')
    portal_row=client.get(BASE+'/tracker').json()['invoices'][0]
    assert portal_row['number']==number and portal_row['qb_number']=='683' and not portal_row['sent'] and not portal_row['next_date']
    now=datetime(2026,12,4,7,0,tzinfo=tracker.PACIFIC).astimezone(timezone.utc)
    from app.services import pds_desktop_directory as directory
    monkeypatch.setattr(directory,'now',lambda:now.isoformat())
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):return now
    monkeypatch.setattr(tracker,'datetime',Clock)
    pdf=(client.app.state.documents_store.dir/(number+'.pdf')).read_bytes()
    snap=dict(kind='invoice',workspace='pds',number=number,customer='Fixture',to_recipients=['ap@example.test'],
              cc_recipients=['office@example.test'],reply_to='office@example.test',pdf_sha256=hashlib.sha256(pdf).hexdigest())
    snap['from']='pds@example.test'
    (tmp_path/'moses_pds_document_delivery_actions.json').write_text(json.dumps([dict(snapshot=snap,state='sent',completed_at=(now-timedelta(days=15)).isoformat())]))
    monkeypatch.setenv('MOSES_PDS_DOCUMENT_SEND_ENABLED','true')
    monkeypatch.setattr(transport,'ready',lambda *_:None)
    sent=[]
    from test_moses_resend_body_607 import OfflineReply
    import base64
    monkeypatch.setenv("RESEND_API_KEY","re_offline")
    def capture(req, timeout):
        message=json.loads(req.data)
        sent.append((message,base64.b64decode(message["attachments"][0]["content"]),req.get_header("Idempotency-key")))
        return OfflineReply({"id":"provider-"+str(len(sent))})
    monkeypatch.setattr(transport,'urlopen',capture)
    from types import SimpleNamespace
    background=SimpleNamespace(app=client.app)
    def sync(amount):
        ticket,_=begin(client,auth)
        rs=response(send(client,ticket),statusSeverity='Info')
        ret=element(rs,'InvoiceRet',dict(fields,BalanceRemaining=amount))
        if amount=='0':
            element(ret,'LinkedTxn',dict(TxnType='ReceivePayment',TxnDate=DAY,Amount='-107.75'))
        assert accept(client,ticket,rs)=='100'
        close(client,ticket)
    sync('57.75')
    tracker.morning_batch(background)
    assert not sent
    enable(client,'reminders')
    sync('57.75')
    tracker.morning_batch(background)
    assert not sent  # A 6.83 global opt-in does not enroll any customer.
    policy=BASE+'/reminder-customers/'+ready[1]['id']
    assert client.get(policy).json()=={'enabled':False}
    assert client.put(policy,json={'enabled':True},headers={'office-role':'tech'}).status_code==403
    assert client.put(policy,json={'enabled':True}).is_success
    setting=BASE+'/reminder-invoices/'+number
    assert client.put(setting,json={'enabled':False}).is_success
    sync('57.75')
    tracker.morning_batch(background)
    assert not sent
    assert client.put(setting,json={'enabled':True}).is_success
    mark=BASE+'/tracker/office-payment/'+number
    assert client.put(mark,json={'paid':True}).is_success
    sync('57.75')
    tracker.morning_batch(background)
    assert not sent
    assert client.get(BASE+'/tracker').json()['invoices'][0]['closed']
    assert client.put(mark,json={'paid':False}).is_success
    now-=timedelta(minutes=1)
    sync('57.75')
    tracker.morning_batch(background)
    assert not sent
    # Without another connector session, the clock picks up the 06:59 balance at 07:00.
    now+=timedelta(minutes=1)
    tracker.morning_batch(background)
    tracker.morning_batch(background)
    sync('57.75')
    assert len(sent)==1 and sent[0][1]==pdf and '57.75' in sent[0][0]['text']
    assert 'QuickBooks #683' in sent[0][0]['subject'] and 'QuickBooks #683' in sent[0][0]['text']
    assert sent[0][0]['to']==snap['to_recipients'] and sent[0][0]['cc']==list(dict.fromkeys([*snap['cc_recipients'],*tracker.OFFICE_COPIES,*tracker.routing.OFFICE]))
    assert client.get(BASE+'/tracker').json()['invoices'][0]['history'][0]['cc']==sent[0][0]['cc']
    now+=timedelta(days=16)
    tracker.morning_batch(background)
    assert len(sent)==1  # Stale balance.
    assert client.put(policy,json={'enabled':False}).is_success
    sync('57.75')
    assert len(sent)==1
    assert client.put(policy,json={'enabled':True}).is_success
    sync('57.75');sync('57.75')
    assert len(sent)==1  # Connector refresh alone is never a send trigger.
    tracker.morning_batch(background)
    assert len(sent)==2 and 'Past due' in sent[-1][0]['subject']
    now+=timedelta(days=1)
    sync('0')
    tracker.morning_batch(background)
    row=client.get(BASE+'/tracker').json()['invoices'][0]
    assert row['status']=='Paid' and len(sent)==len(row['history'])==2


def test_receive_from_both_sides(client,ready,tmp_path):
    auth,_=ready
    n,fields=confirmed(client,ready,'supplier_po')
    path=tmp_path/'pds_purchase_orders'/'records.json'
    local=json.loads(path.read_text());local[0]['status']='Received';path.write_text(json.dumps(local))
    def query(fully):
        ticket,_=begin(client,auth)
        query=send(client,ticket)
        assert query.tag=='PurchaseOrderQueryRq' and query.findtext('TxnID')=='transaction'
        rs=response(query,statusSeverity='Info')
        ret=element(rs,'PurchaseOrderRet',dict(fields,IsFullyReceived=fully))
        element(ret,'PurchaseOrderLineRet',dict(TxnLineID='L1',Quantity='1',ReceivedQuantity='1' if fully=='true' else '0'))
        return ticket,accept(client,ticket,rs)
    ticket,progress=query('false')
    assert progress=='100'
    close(client,ticket)
    enable(client,'receiving')
    ticket,progress=query('false')
    assert progress=='90'
    add=send(client,ticket)
    assert add.tag=='ItemReceiptAddRq' and add.findtext('ItemReceiptAdd/LinkToTxnID')=='transaction'
    from test_pds_qbwc_621 import FILE
    assert rpc(client,'sendRequestXML',ticket=ticket,strCompanyFileName=FILE)==''
    rs=response(add,statusSeverity='Info')
    element(rs,'ItemReceiptRet',{'TxnID':'received','VendorRef':{'ListID':'v1'}})
    assert accept(client,ticket,rs)=='100'
    close(client,ticket)
    ticket,progress=query('true')
    assert progress=='100'
    close(client,ticket)
    row=client.get(BASE+'/tracker').json()['orders'][0]
    assert row['status']=='Received' and row['closed']
