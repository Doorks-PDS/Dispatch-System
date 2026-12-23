"""Exercise the Desktop posting route and the normal Web Connector polling cycle."""

from xml.etree import ElementTree as ET

import pytest

from test_pds_desktop_matching_639 import (
    BASE,
    DAY,
    FILE,
    accept,
    begin,
    catalog,
    client,
    close,
    desktop_status,
    finish_header_refresh,
    element,
    link,
    prepare,
    ready,
    response,
    rpc,
)


def setup_post(client, ready, kind):
    auth, local = ready
    catalog(client, auth)
    number = prepare(client, kind)
    url = BASE + "/posting/" + kind + "/" + number
    assert client.get(url).status_code == 409
    if kind == "invoice":
        link(client, "customers", local["id"])
        register = "invoices"
    else:
        link(client, "suppliers", "s1")
        register = "purchase-orders"
    row = client.get("/pds-quickbooks/" + register).json()[register.replace("-", "_")][0]
    review = client.get(url).json()
    assert row["matched_account"] == review["party_name"]
    payload = dict(
        confirm=True,
        token=review["token"],
        items=["Hardware:Closer"],
        terms="Net 30",
        tax_item="Local tax",
        taxable_code="Tax",
        exempt_code="Non",
    )
    return auth, number, url, payload


def poll(client, ticket):
    value = rpc(client, "sendRequestXML", ticket=ticket, strCompanyFileName=FILE)
    request = ET.fromstring(value).find("QBXMLMsgsRq") if value else None
    if request is not None and request[0].tag == "InvoiceQueryRq" and request[0].get("requestID", "").startswith("ar-"):
        assert accept(client,ticket,response(request[0],iteratorRemainingCount="0"))=="100"
        return poll(client,ticket)
    return request


def respond(client, ticket, replies):
    root = ET.Element("QBXML")
    root.append(replies)
    progress = rpc(
        client, "receiveResponseXML", ticket=ticket, response=ET.tostring(root, encoding="unicode")
    )
    return finish_header_refresh(client,ticket,progress)


def check_invoice_balance(client, ticket, fields):
    # After saving the assigned invoice number the connector can read the balance.
    query, = poll(client, ticket)
    assert query.tag == "InvoiceQueryRq" and query.findtext("TxnID") == fields["TxnID"]
    assert query.findtext("IncludeLinkedTxns") == "true"
    result = response(query, statusSeverity="Info")
    element(result, "InvoiceRet", dict(fields, BalanceRemaining="107.75"))
    assert accept(client, ticket, result) == "100"


def check_replies(queries, *, duplicate=False, rate="7.75"):
    replies = ET.Element("QBXMLMsgsRs")
    for query in queries:
        rs = response(query, statusSeverity="Info")
        replies.append(rs)
        typ = query.tag.removesuffix("QueryRq")
        name = query.findtext("FullName")
        if typ in ("Invoice", "PurchaseOrder"):
            if duplicate:
                fields = (
                    {"Subtotal": "100.00", "SalesTaxTotal": "7.75"}
                    if typ == "Invoice"
                    else {"TotalAmount": "490.00"}
                )
                element(rs, typ + "Ret", fields)
        elif typ in ("Vendor", "Customer"):
            element(rs, typ + "Ret", {"ListID": query.findtext("ListID"), "IsActive": "true"})
        elif typ == "Item":
            element(rs, "ItemNonInventoryRet", {"ListID": "hardware", "FullName": name})
        elif typ == "Terms":
            element(rs, "StandardTermsRet", {"ListID": "terms", "Name": name})
        elif typ == "ItemSalesTax":
            element(rs, "ItemSalesTaxRet", {"ListID": "district", "Name": name, "TaxRate": rate})
        elif typ == "SalesTaxCode":
            element(rs, "SalesTaxCodeRet", {"ListID": "code", "Name": name, "IsTaxable": "true"})
        else:
            pytest.fail("Unexpected query " + typ)
    return replies


@pytest.mark.parametrize(
    "kind,entity,remote,assigned",
    [("invoice", "Invoice", "cu1", "006240"), ("supplier_po", "PurchaseOrder", "v1", "P-01234")],
)
def test_single_approved_transaction_round_trip(client, ready, kind, entity, remote, assigned):
    auth, number, url, payload = setup_post(client, ready, kind)
    # Prepared and linked alone never cause a write.
    ticket, progress = begin(client, auth)
    assert progress == "100"
    close(client, ticket)
    for identity in ({"office-role": "tech"}, {"office-role": "office"}, {"workspace": "sdc"}):
        assert client.post(url, json=payload, headers=identity).status_code == 403
    assert client.post(url, json=dict(payload, token="x" * 64)).status_code == 409
    assert client.post(url, json=dict(payload, confirm=False)).status_code == 409
    assert client.post(url, json=payload).status_code == 200
    assert client.post(url, json=payload).status_code == 409
    ticket, progress = begin(client, auth)
    assert progress == "90"
    queries = poll(client, ticket)
    assert queries[0].tag == entity + "QueryRq"
    assert queries[0].findtext("EntityFilter/ListID") == remote
    replies = check_replies(queries)
    assert respond(client, ticket, replies) == "95"
    assert respond(client, ticket, replies) == "95"
    add = poll(client, ticket)[0]
    assert add.tag == entity + "AddRq"
    doc = add.find(entity + "Add")
    party = "CustomerRef" if kind == "invoice" else "VendorRef"
    assert doc.findtext(party + "/ListID") == remote
    assert doc.find("RefNumber") is None and doc.findtext("IsToBeEmailed") == "false"
    assert doc.findtext(entity + "LineAdd/ItemRef/ListID") == "hardware"
    if kind == "invoice":
        assert doc.findtext("Memo") == "Doorks " + number
    else:
        assert number in doc.findtext("Memo")
    assert poll(client, ticket) is None
    assert client.post(url, json=payload).status_code == 409
    rs = response(add, statusSeverity="Info")
    fields = {"TxnDate": DAY, "TxnID": "a-real-id", "RefNumber": assigned, party: {"ListID": remote}}
    fields.update(
        {"Subtotal": "100.00", "SalesTaxTotal": "7.75"}
        if kind == "invoice"
        else {"TotalAmount": "490.00"}
    )
    element(rs, entity + "Ret", fields)
    assert accept(client, ticket, rs) == "100"
    assert accept(client, ticket, rs) == "100"
    close(client, ticket)
    receipt = desktop_status(client)["postings"][kind + ":" + number]
    assert receipt["state"] == "created" and receipt["reference"] == assigned
    result = client.post(
        BASE + "/numbers/" + kind + "/" + number + "/confirm", json={"check_id": receipt["id"]}
    )
    assert result.json() == {"number": assigned}
    assert client.post(url, json=payload).status_code == 409
    ticket, progress = begin(client, auth)
    if kind == "invoice":
        assert progress == "90"
        check_invoice_balance(client, ticket, fields)
    else:
        assert progress == "90"
        query = poll(client, ticket)[0]
        assert query.tag == 'PurchaseOrderQueryRq' and query.findtext('TxnID') == fields['TxnID']
        rs = response(query, statusSeverity="Info")
        element(rs, "PurchaseOrderRet", dict(fields, IsFullyReceived="false"))
        assert accept(client,ticket,rs) == "100"
    close(client, ticket)


@pytest.mark.parametrize(
    "reason", ["duplicate", "tax", "cancel", "changed", "lost", "mismatch", "denied"]
)
def test_safely_stop_or_reconcile(client, ready, tmp_path, reason):
    auth, number, url, payload = setup_post(client, ready, "invoice")
    key = "invoice:" + number
    assert client.post(url, json=payload).is_success
    receipt = desktop_status(client)["postings"][key]
    if reason == "cancel":
        assert client.post(url + "/cancel", json={"check_id": receipt["id"]}).is_success
        ticket, progress = begin(client, auth)
        assert progress == "100"
        close(client, ticket)
        return
    ticket, _ = begin(client, auth)
    queries = poll(client, ticket)
    replies = check_replies(
        queries, duplicate=reason == "duplicate", rate="9" if reason == "tax" else "7.75"
    )
    if reason in ("duplicate", "tax"):
        assert respond(client, ticket, replies) == "100"
        assert desktop_status(client)["postings"][key]["state"] == "blocked"
        assert poll(client, ticket) is None
        return
    assert respond(client, ticket, replies) == "95"
    if reason == "changed":
        store = client.app.state.documents_store
        (store.dir / (number + ".pdf")).write_bytes(b"changed")
        assert poll(client, ticket) is None
        assert desktop_status(client)["postings"][key]["state"] == "blocked"
        return
    add = poll(client, ticket)[0]
    if reason == "lost":
        close(client, ticket)
        ticket, progress = begin(client, auth)
        assert progress == "100"
        assert client.post(url, json=payload).status_code == 409
    elif reason == "denied":
        rs = ET.Element(
            "InvoiceAddRs",
            requestID=add.get("requestID"),
            statusCode="3263",
            statusSeverity="Error",
            statusMessage="Read-only permission",
        )
        assert accept(client, ticket, rs) == "100"
        assert "Read-only permission" in desktop_status(client)["postings"][key]["message"]
    else:
        rs = response(add, statusSeverity="Warn")
        element(rs, "InvoiceRet", {"TxnID": "t", "RefNumber": "0002"})
        assert accept(client, ticket, rs) == "100"
        assert client.post(url, json=payload).status_code == 409
        assert desktop_status(client)["postings"][key]["state"] == "uncertain"


def test_reapprove_invoice_after_terms_change(client, ready):
    from datetime import date, timedelta
    store = client.app.state.documents_store
    store.update_document('JS00029.pdf', {'terms':'Due on receipt'})
    auth, number, url, payload = setup_post(client, ready, 'invoice')
    assert client.post(url, json=dict(payload, terms='Due on receipt')).is_success
    revised = store.update_document(number+'.pdf', {'terms':'Net 30'})
    ticket, _ = begin(client, auth)
    assert poll(client, ticket) is None
    assert desktop_status(client)['postings']['invoice:'+number]['state']=='blocked'
    close(client,ticket)
    row=client.get('/pds-quickbooks/invoices').json()['invoices'][0]
    assert client.post(BASE+'/handoffs/invoice/'+number+'/review',json={
        'confirm':True,'previous':row['previous_version'],'version':row['review_version']}).is_success
    review = client.get(url).json()
    assert client.post(url, json=dict(payload, token=review['token'], terms='Net 30')).is_success
    ticket, _ = begin(client,auth)
    queries = poll(client,ticket)
    assert any(q.tag=='TermsQueryRq' and q.findtext('FullName')=='Net 30' for q in queries)
    assert respond(client,ticket,check_replies(queries))=='95'
    doc = poll(client,ticket)[0].find('InvoiceAdd')
    assert doc.findtext('TermsRef/ListID')=='terms'
    assert doc.findtext('DueDate')==revised['due_date']==str(date.fromisoformat(DAY)+timedelta(days=30))


def test_supplier_switch_after_queue_uses_new_vendor(client, ready, tmp_path):
    import json
    import sqlite3
    auth, number, url, payload = setup_post(client, ready, 'supplier_po')
    assert client.post(url,json=payload).is_success
    suppliers = tmp_path/'pds_suppliers/records.json'
    suppliers.write_text(json.dumps(json.loads(suppliers.read_text())+[{'id':'s2','name':'Replacement supplier'}]))
    orders = tmp_path/'pds_purchase_orders/records.json'
    records = json.loads(orders.read_text())
    records[0].update(supplier_id='s2',vendor='Replacement supplier')
    orders.write_text(json.dumps(records))
    ticket,_ = begin(client,auth)
    assert poll(client,ticket) is None
    close(client,ticket)
    row=client.get('/pds-quickbooks/purchase-orders').json()['purchase_orders'][0]
    assert row['previous_vendor']=='Test Door Supply' and row['vendor']=='Replacement supplier'
    assert client.post(BASE+'/handoffs/supplier_po/'+number+'/review',json={
        'confirm':True,'previous':row['previous_version'],'version':row['review_version']}).is_success
    assert client.get(url).status_code==409
    path=BASE+'/directory/suppliers'
    with sqlite3.connect(tmp_path/'pds_desktop_directory.sqlite3') as db:
        run=db.execute("select run from names where id='v1'").fetchone()[0]
        db.execute('insert into names values(?,?,?,?,?)',(run,'Vendor','v2','replacement supplier',json.dumps({'id':'v2','name':'Replacement supplier'})))
    choices=client.get(path,params={'local':'s2','term':'Replacement'}).json()
    assert client.post(path+'/link',json=dict(local='s2',remote='v2',run=choices['run'],name=choices['local_name'],previous=choices['linked_id'])).is_success
    review=client.get(url).json()
    assert review['party']=='v2'
    assert client.post(url,json=dict(payload,token=review['token'])).is_success
    ticket,_=begin(client,auth)
    checks=poll(client,ticket)
    assert checks[0].findtext('EntityFilter/ListID')=='v2'
    assert respond(client,ticket,check_replies(checks))=='95'
    add=poll(client,ticket)[0]
    assert add.tag=='PurchaseOrderAddRq' and add.findtext('PurchaseOrderAdd/VendorRef/ListID')=='v2'
