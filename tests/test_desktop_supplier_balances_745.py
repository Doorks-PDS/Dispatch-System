from types import SimpleNamespace
from xml.etree import ElementTree as ET

from app.services import pds_native_supplier_bills as bills


def test_bill_snapshot_is_atomic_and_read_only(tmp_path):
    req=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path)))
    record=dict(username='fixture',file='fixture.qbw',company='Fixture')
    session={}
    def page(balances,remaining=0):
        rq=ET.fromstring(bills.query(session)).find('./QBXMLMsgsRq/BillQueryRq')
        assert rq is not None and rq.findtext('IncludeLinkedTxns')=='true'
        root=ET.Element('QBXML')
        rs=ET.SubElement(ET.SubElement(root,'QBXMLMsgsRs'),'BillQueryRs',requestID=rq.get('requestID'),statusCode='0',
                         iteratorRemainingCount=str(remaining),iteratorID='cursor')
        for txn,balance,paid in balances:
            row=ET.SubElement(rs,'BillRet')
            for k,v in [('TxnID',txn),('AmountDue','50'),('OpenAmount',balance),('IsPaid',paid)]:
                if v is not None:ET.SubElement(row,k).text=v
        return bills.consume(req,record,session,root)
    bills.start(session)
    assert page([('old','50','false')])=='100'
    bills.start(session)
    assert page([('a','50','false'),('b','10','false')],1)=='99'
    assert bills.snapshot(req,record)['items'][0]['txn']=='old'
    assert page([('c',None,'true'),('d',None,'false')])=='100'
    assert {r['txn']:r['payment_status'] for r in bills.snapshot(req,record)['items']}=={
        'a':'Unpaid','b':'Partially paid','c':'Paid','d':'Balance unavailable'}
    assert not bills.snapshot(req,dict(record,file='other.qbw'))['items']
