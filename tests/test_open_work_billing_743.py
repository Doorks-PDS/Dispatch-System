from datetime import date
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest
from app.routers.pds_calendar_queue import queue_age
from app.services import pds_native_estimates as estimates, pds_billed_tax as billed, pds_moses_batch as board
from test_pds_billing_board_725 import invoice
from test_moses_office_662 import ctx, desk


@pytest.mark.parametrize("stamp,days", [
    ("2026-12-01T07:59:00Z",10),("2026-12-01T08:00:00Z",9),("2026-12-11",0),("",None)])
def test_pacific_queue_day(stamp,days):
    assert queue_age(stamp,date(2026,12,10))==days


def test_estimate_pages(tmp_path):
    req=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path)))
    record=dict(username='test',file='example.qbw',company='Example')
    session={}
    def page(txn,remaining=0,amount='123.45'):
        rq=ET.fromstring(estimates.query(session)).find('.//EstimateQueryRq')
        if rq.get("iterator")=="Start":
            assert rq.findtext("TxnDateRangeFilter/FromTxnDate")=="2026-12-01"
        else:
            assert rq.get("iteratorID")=="fixture"
        root=ET.Element("QBXML")
        rs=ET.SubElement(ET.SubElement(root,"QBXMLMsgsRs"),"EstimateQueryRs",requestID=rq.get("requestID"),statusCode="0",iteratorRemainingCount=str(remaining),iteratorID="fixture")
        node=ET.SubElement(rs,"EstimateRet")
        for key,val in [('TxnDate','2026-12-01'),('TxnID',txn),('RefNumber','123'),('TotalAmount',amount)]:
            ET.SubElement(node,key).text=val
        return estimates.consume(req,record,session,root)
    estimates.start(session)
    assert page('first',1)=='99'
    assert estimates.snapshot(req,record)==[]
    assert page('second')=='100'
    assert len(estimates.snapshot(req,record))==2
    estimates.start(session)
    page('first',1,'180')
    with pytest.raises(ValueError):page('')
    assert {r['total'] for r in estimates.snapshot(req,record)}=={'123.45'}
    estimates.start(session)
    page('first',0,'180')
    assert [r['total'] for r in estimates.snapshot(req,record)]==['180']
    assert estimates.snapshot(req,dict(record,file='other.qbw'))==[]


def test_field_recommendation_not_billed(invoice):
    req,job=invoice
    form=dict(form_kind='completion',date='2026-12-04',technician_name='Tech A',time_in='09:00',time_out='11:00',
              door_type='Roll Up',tech_notes='Tested the loading dock door. It needs a new safety edge and requires new photo eyes.',parts_used='None')
    editor,issues=board.build(req,dict(job,completion_forms=[form]),'invoice')
    assert editor['followups']==['It needs a new safety edge and requires new photo eyes']
    assert not any(line['kind']=='part' for line in editor['items'])
    assert all('Possible follow-up' not in issue for issue in issues)
    form['tech_notes']='Adjusted the door. It does not need a new safety edge.'
    editor,_=board.build(req,dict(job,completion_forms=[form]),'invoice')
    assert not editor.get('followups')


def test_tax_distinct_transactions_and_updated_link(monkeypatch):
    record=dict(username='test',file='example.qbw',company='Workshop')
    monkeypatch.setattr(billed.refs,'profile',lambda _:record)
    monkeypatch.setattr(billed.tracker,'status',lambda *_:dict(invoices=[dict(number='JS01',customer='Acme',local_receivable=True)]))
    header=dict(tax='9.50',invoice_date='2026-12-08',qb_number='21',customer='Acme',ship_city='Vista')
    monkeypatch.setattr(billed.desktop,'linked_amounts',lambda *_:{'JS01':header})
    monkeypatch.setattr(billed.desktop,'tickets',lambda *_:[dict(header,txn='second')])
    rows=billed.rows(None,[dict(number='JS01',calculation_verified=True,tax='8.00')])
    assert [r['tax'] for r in rows]==['9.50','9.50']
    assert len(set(r['number'] for r in rows))==2 and all(r['city']=='Vista' for r in rows)
