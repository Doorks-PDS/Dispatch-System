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


def test_confirmed_link_tracks_only_the_verified_company_and_complete_sync(tmp_path):
    import pytest
    req=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path)))
    record=dict(username='fixture',file='fixture.qbw',company='Fixture')
    scope=bills.directory.company_scope(record)
    local=dict(id='local-a',supplier='Widget',bill_number='A',amount='75')
    remote=dict(txn='remote-a',supplier='Widget',bill_number='A',amount='75.00',bill_date='2026-12-01',balance='20')
    def sync(run, balance):
        bills.ar.store_page(bills.location(req),scope,run,1,[dict(remote,balance=balance)],0)
    sync('first','20')
    for wrong in [dict(local,amount='76'),dict(local,supplier='Other'),dict(local,status='Voided')]:
        with pytest.raises(ValueError):
            bills.link(req,record,scope,wrong,'remote-a')
    with pytest.raises(ValueError):
        bills.link(req,record,'other',local,'remote-a')
    bills.link(req,record,scope,local,'remote-a')
    bills.link(req,record,scope,local,'remote-a')
    with pytest.raises(ValueError):
        bills.link(req,record,scope,dict(local,id='local-b'),'remote-a')
    sync('next','0')
    row=bills.snapshot(req,record)['items'][0]
    assert (row['balance'],row['local_id'])==('0','local-a')
