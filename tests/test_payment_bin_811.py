"""Dated receipts only. All QuickBooks I/O here is simulated."""
from datetime import datetime, timezone
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest

from app.services import pds_invoice_tracker as tracker, pds_native_receivables as ar
from test_pds_qbwc_621 import client, setup, rpc, result_xml
from test_pds_desktop_matching_639 import send, response, accept, close, element


def invoice(rs, txn="T", balance="0", ref="811"):
    return element(rs,"InvoiceRet",dict(
        TxnID=txn,TimeCreated="2026-12-11T09:00:00",TxnDate="2026-12-11",DueDate="2027-01-10",
        CustomerRef=dict(ListID="client",FullName="Example office"),RefNumber=ref,PONumber="PO-A",
        Subtotal="99.00",SalesTaxTotal="1",BalanceRemaining=balance))


def pay(ret, value="-100", key="R", day="2026-12-15", kind="ReceivePayment"):
    element(ret,"LinkedTxn",dict(TxnType=kind,TxnID=key,TxnDate=day,Amount=value))


def test_native_receipts_across_pages_and_sync_replay(client):
    req=SimpleNamespace(app=client.app,session={"active_platform":"pds"},state=SimpleNamespace(auth_role="office_admin",auth_user={"id":"tester"}))
    from app.services.pds_desktop_references import profile
    auth=setup(client)
    def connect():
        ticket,_=rpc(client,"authenticate",**auth)
        assert send(client,ticket).tag=="CompanyQueryRq"
        progress=rpc(client,"receiveResponseXML",ticket=ticket,response=result_xml("PDS"))
        return ticket,progress
    first,progress=connect()
    assert progress=="100"
    close(client,first)
    for iteration in range(2):
        ticket,progress=connect()
        assert progress=="90"
        def query():
            rq=send(client,ticket)
            assert rq.tag=="InvoiceQueryRq" and rq.findtext("IncludeLinkedTxns")=="true"
            assert "LinkedTxn" in [e.text for e in rq.findall("IncludeRetElement")]
            assert [e.tag for e in rq].index("IncludeLinkedTxns")<[e.tag for e in rq].index("IncludeRetElement")
            return rq
        rs=response(query(),iteratorRemainingCount="1",iteratorID="page2")
        paid=invoice(rs,txn="A")
        pay(paid,"-45","combined")
        pay(paid,"-45","combined")
        pay(paid,"-55","later","2027-01-02")
        assert accept(client,ticket,rs)=="95"
        synced=ar.tickets(req,profile(req))
        assert len(synced)==(3 if iteration else 0)
        page=query()
        assert page.get("iteratorID")=="page2"
        rs=response(page,iteratorRemainingCount="0")
        pay(invoice(rs,txn="B",balance="75.00"),"-25","combined")
        pay(invoice(rs,txn="C"),kind="CreditMemo")
        assert accept(client,ticket,rs)=="100"
        close(client,ticket)
        client.app.state.crm_store=SimpleNamespace(list_customers=lambda:[])
        rows=ar.tracker_rows(req,profile(req),{},datetime.now(timezone.utc))
        assert len({r["number"] for r in rows})==3 and {r["qb_number"] for r in rows}=={"811"}
        a,b,c=sorted(rows,key=lambda r:r["txn"])
        assert a["closed"] and not a["next_date"] and a["status"]=="Paid"
        assert a["payments"]==[dict(date="2027-01-02",amount="55.00"),dict(date="2026-12-15",amount="45.00")]
        assert not b["closed"] and b["payments"]==[dict(date="2026-12-15",amount="25.00")]
        assert c["closed"] and not c["payments"] and c["status"]=="No balance due"


@pytest.mark.parametrize("kwargs",[
    dict(kind="CreditMemo"),dict(kind="JournalEntry"),dict(kind="SalesOrder"),dict(day=""),dict(day="2026-02-30"),
    dict(value=""),dict(value="NaN"),dict(value="Infinity"),dict(value="-100.01"),dict(value="0"),dict(value="2.999"),
])
def test_zero_balance_without_a_confirmed_payment_is_not_cash(kwargs):
    ret=invoice(ET.Element("r"))
    pay(ret,**kwargs)
    assert not ar.header(ret)["payments"]


def test_duplicate_ids_are_not_confused_with_equal_installments():
    ret=invoice(ET.Element("r"))
    for key in ["A","B","A"]:
        pay(ret,"-50",key)
    row=ar.header(ret)
    assert len(row["payments"])==2 and ar.paid_in_full(row)
    pay(ret,"-40","B")
    assert not ar.header(ret)["payments"]


def test_header_replaces_portal_receipts_and_keeps_legacy_snapshots(monkeypatch):
    req=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    old=dict(date="2026-12-15",amount="100.00")
    portal=dict(as_of="2026-12-16",txn="T",party="client")
    def project(header):
        monkeypatch.setattr(tracker,"details",lambda *_:(
            dict(balance="0",closed=True,status="Paid",payments=[old],payment_url="old"),None))
        return tracker.evaluate(req,{},'JS00811',[],{},datetime.now(timezone.utc),{},
                                {"JS00811":dict(portal,desktop_header=header)}, {})[0]
    ret=invoice(ET.Element("r"))
    pay(ret,day="2026-12-17")
    header=dict(ar.header(ret),as_of="2026-12-18")
    result=project(header)
    assert result["payments"]==[dict(date="2026-12-17",amount="100.00")] and result["status"]=="Paid"
    assert result['po_number']=="PO-A" and result["closed"]
    assert project(dict(header,as_of="2026-12-14"))["payments"]==[old]
    legacy=header.copy()
    del legacy["payments"]
    assert project(legacy)["payments"]==[old]
    for changed in [dict(customer_list_id="other"), dict(txn="other"),dict(missing=True)]:
        row=project(dict(header,**changed))
        assert row["sync_review"] and not row["closed"] and not row.get("payments") and not row.get("payment_url")
    reversed_receipt=project(dict(header,balance="100",payments=[]))
    assert not reversed_receipt["closed"] and not reversed_receipt["payments"] and reversed_receipt["balance"]=="100"
    credit=project(dict(header,payments=[]))
    assert not credit["payments"] and credit["closed"] and credit["status"]=="No balance due"
