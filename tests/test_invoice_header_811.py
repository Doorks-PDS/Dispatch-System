"""End-to-end SOAP receipts with a separate optional custom header for a new invoice."""
from xml.etree import ElementTree as ET
import pytest
from test_pds_desktop_posting_640 import (client,ready,setup_post,begin,close,poll,check_replies,
    respond,accept,response,element,DAY,desktop_status)
from app.services import pds_work_order_header as header


def xml_reply(queries, fields, definitions, existing=None):
    body = ET.Element("QBXMLMsgsRs")
    assert queries[0].tag=="InvoiceQueryRq" and queries[0].findtext("TxnID")=="fresh-id"
    assert queries[0].findtext("OwnerID")=="0"
    body.append(response(queries[0], statusSeverity="Info"))
    row=element(body[0],"InvoiceRet",fields)
    if existing is not None:
        element(row,"DataExtRet",dict(OwnerID="0",DataExtName="Work Order #",DataExtValue=existing))
    if definitions is not None:
        assert queries[1].tag=="DataExtDefQueryRq" and queries[1].findtext("OwnerID")=="0"
        body.append(response(queries[1],statusSeverity="Info"))
        for name, target in definitions:
            field=element(body[1],"DataExtDefRet",dict(OwnerID="0",DataExtName=name,DataExtType="STR255TYPE"))
            for key in (target,"Invoice"):
                ET.SubElement(field,"AssignToObject").text=key
    return body


@pytest.mark.parametrize("scenario",["unavailable","no-field","item-field","ambiguous","already-set","other-transaction",
    "another-customer","changed","wrong-memo","header-rejected","custom","wrong-readback","interrupt",
    "unrestricted-text","restricted-text"])
def test_same_invoice_header_after_durable_receipt(client,ready,scenario):
    auth,number,url,payload=setup_post(client,ready,"invoice")
    assert client.post(url,json=payload).is_success
    ticket,_=begin(client,auth)
    assert respond(client,ticket,check_replies(poll(client,ticket)))=="95"
    add,=poll(client,ticket)
    doc=add.find("InvoiceAdd")
    memo="Doorks "+number
    assert doc.findtext("Memo")==memo and doc.findtext("Other")=="1226-01"
    assert doc.find('RefNumber') is None and doc.findtext("DueDate")=="2027-01-01"
    assert "Test item" in [line.text for line in doc.findall("InvoiceLineAdd/Desc")]
    assert "Other" in [n.text for n in add.findall("IncludeRetElement")]
    fields=dict(TxnDate=DAY,TxnID="fresh-id",RefNumber="00050",Other="1226-01",Memo=memo,
                EditSequence="v1",CustomerRef={"ListID":"cu1"},Subtotal="100.00",SalesTaxTotal="7.75")
    reply=response(add,statusSeverity="Info")
    element(reply,"InvoiceRet",fields)
    assert accept(client,ticket,reply)=="96"
    assert accept(client,ticket,reply)=="96"
    def receipt():
        return desktop_status(client)["postings"]["invoice:"+number]
    assert receipt()["state"]=="created" and receipt()["reference"]=="00050"
    check=poll(client,ticket)
    assert poll(client,ticket) is None
    defs=[("Work Order #","Customer")]
    current=None
    if scenario=="no-field": defs=[("Customer WO","Customer")]
    if scenario=="item-field": defs=[("Work Order #","Item")]
    if scenario=="ambiguous": defs.append(("Work Order Number","Customer"))
    if scenario=="already-set": current="preserve me"
    if scenario=="other-transaction": fields["TxnID"]="older-id"
    if scenario=="another-customer": fields["CustomerRef"]["ListID"]="cu2"
    if scenario=="changed": fields["EditSequence"]="v2"
    if scenario=="wrong-memo": fields["Memo"]="Doorks JS00090"
    body=xml_reply(check,fields,defs,current)
    if scenario=="unavailable": body[1].set("statusCode","1")
    if scenario in ("unrestricted-text", "restricted-text"):
        ET.SubElement(body[1][0], "DataExtFormatString").text = (
            "Any text" if scenario == "unrestricted-text" else "Numbers only")
    step=respond(client,ticket,body)
    if scenario in ("header-rejected","custom","wrong-readback","interrupt","unrestricted-text"):
        assert step=="97"
        fill,=poll(client,ticket)
        assert fill.tag=="DataExtAddRq"
        assert {c.tag:c.text for c in fill[0]}==dict(OwnerID="0",DataExtName="Work Order #",
                TxnDataExtType="Invoice",TxnID="fresh-id",DataExtValue="1226-01")
        assert poll(client,ticket) is None
        if scenario=="interrupt":
            close(client,ticket)
            ticket,_=begin(client,auth)
            assert poll(client,ticket) is None
        else:
            result=response(fill,statusSeverity="Info")
            if scenario=="header-rejected":
                result.set("statusCode","3150")
                assert accept(client,ticket,result)=="100"
            else:
                assert accept(client,ticket,result)=="97"
                key="unexpected" if scenario=="wrong-readback" else "1226-01"
                assert respond(client,ticket,xml_reply(poll(client,ticket),fields,None,key))=="100"
    else:
        assert step=="100"
    assert poll(client,ticket) is None
    close(client,ticket)
    final=receipt()
    assert final["state"]=="created" and final["reference"]=="00050"
    assert final["work_header"]=={"custom":header.CONFIRMED,"unrestricted-text":header.CONFIRMED,"already-set":header.CONFLICT,
        "no-field":header.STANDARD,"unavailable":header.STANDARD}.get(scenario,header.REVIEW)
    assert client.post(url,json=payload).status_code==409
