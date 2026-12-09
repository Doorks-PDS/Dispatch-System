from types import SimpleNamespace
from xml.etree import ElementTree as ET
import pytest
from app.services import pds_native_purchase_orders as orders, pds_desktop_references as refs
from app.services import pds_quickbooks_numbering as numbering


def test_pages_refresh_and_links(tmp_path,monkeypatch):
    req=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path)))
    record=dict(username='fixture',file='fixture.qbw',company='Workshop')
    session={}
    orders.start(session)
    def page(txn,amount,remaining=0):
        query=ET.fromstring(orders.query(session)).find('QBXMLMsgsRq/PurchaseOrderQueryRq')
        if query.get('iterator')=='Start':
            assert query.findtext('TxnDateRangeFilter/FromTxnDate')=='2026-12-01'
        else:
            assert query.get('iteratorID')=='cursor'
        root=ET.Element('QBXML')
        rs=ET.SubElement(ET.SubElement(root,'QBXMLMsgsRs'),'PurchaseOrderQueryRs',
                         requestID=query.get('requestID'),statusCode='0',iteratorRemainingCount=str(remaining),iteratorID='cursor')
        row=ET.SubElement(rs,'PurchaseOrderRet')
        for name,value in [('TxnID',txn),('TxnDate','2026-12-01'),('TotalAmount',amount),('RefNumber','123'),('IsFullyReceived','true')]:
            ET.SubElement(row,name).text=value
        ET.SubElement(ET.SubElement(row,'VendorRef'),'FullName').text='Sample supplier'
        line=ET.SubElement(row,'PurchaseOrderLineRet')
        ET.SubElement(line,'Quantity').text='5'
        ET.SubElement(line,'ReceivedQuantity').text='5'
        return orders.consume(req,record,session,root)
    assert page('a','100',1)=='99' and orders.snapshot(req,record)==[]
    assert page('b','100')=='100'
    a,b=orders.snapshot(req,record)
    assert a['status']=='Received' and a['lines'][0]['received']=='5'
    assert a['id']!=b['id']
    assert orders.snapshot(req,dict(record,file='other.qbw'))==[]
    orders.start(session)
    page('a','150',1)
    assert orders.snapshot(req,record)==[a,b]
    page('b','100')
    monkeypatch.setattr(refs,'profile',lambda _:record)
    monkeypatch.setattr(refs,'receipts',lambda *_:{'supplier_po:PO-00001':dict(txn='a')})
    monkeypatch.setattr(numbering,'_references',lambda _:{})
    rows=orders.payable_orders(req,[dict(id='local',po_number='PO-00001')])
    assert len(rows)==2 and next(r for r in rows if r['id']=='local')['desktop_order']['total']=='150'
    orders.start(session)
    with pytest.raises(ValueError):
        page('','50')
    assert len(orders.snapshot(req,record))==2
