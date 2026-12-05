"""Review shortcuts only reuse previously approved choices and verified add receipts."""
import json
from copy import deepcopy
from xml.etree import ElementTree as ET

import pytest

from app.services import pds_desktop_directory as directory
from app.services import pds_desktop_items as items
from app.services import pds_desktop_posting as posting
from test_pds_desktop_matching_639 import DAY, accept, begin, client, close, desktop_status, element, ready, response
from test_pds_desktop_posting_640 import check_invoice_balance, check_replies, poll, respond, setup_post


@pytest.mark.parametrize("kind,change_after_send", [
    ("invoice", False), ("supplier_po", False), ("invoice", True),
])
def test_receipt_finishes_office_approved_post_once(client, ready, tmp_path, kind, change_after_send):
    auth, number, url, payload = setup_post(client, ready, kind)
    payload["save_returned_number"] = True
    # The one-click request cannot skip a first-time item or tax review.
    assert client.post(url, json=dict(payload, use_saved_matches=True)).status_code == 409
    assert client.post(url, json=payload).is_success
    ticket, _ = begin(client, auth)
    assert respond(client, ticket, check_replies(poll(client, ticket))) == "95"
    add = poll(client, ticket)[0]
    rs = response(add, statusSeverity="Info")
    fields = {"TxnDate": DAY, "TxnID": "verified-transaction", "RefNumber": "006231"}
    if kind == "invoice":
        fields.update(CustomerRef={"ListID": "cu1"}, Subtotal="100.00", SalesTaxTotal="7.75")
    else:
        fields.update(VendorRef={"ListID": "v1"}, TotalAmount="490.00")
    element(rs, add.tag[:-5] + "Ret", fields)
    if change_after_send:
        (client.app.state.documents_store.dir / (number + ".pdf")).write_bytes(b"later revision")
    balance_due = kind == "invoice" and not change_after_send
    expected_progress = "90" if balance_due or kind=="supplier_po" else "100"
    assert accept(client, ticket, rs) == expected_progress
    assert accept(client, ticket, rs) == expected_progress
    if balance_due:
        check_invoice_balance(client, ticket, fields)
    elif kind=="supplier_po":
        query=poll(client,ticket)[0]
        assert query.tag=='PurchaseOrderQueryRq' and query.findtext('TxnID')==fields['TxnID']
        queried=response(query,statusSeverity="Info")
        element(queried,'PurchaseOrderRet',dict(fields,IsFullyReceived='false'))
        assert accept(client,ticket,queried)=='100'
    close(client, ticket)
    key = kind + ":" + number
    receipt = desktop_status(client)["postings"][key]
    assert receipt["state"] == "created"
    links = tmp_path / "pds_quickbooks_verified_refs.json"
    if change_after_send:
        assert "needs review" in receipt["message"]
        assert not links.exists() or key not in json.loads(links.read_text())["items"]
    else:
        ref = json.loads(links.read_text())["items"][key]
        assert (ref["quickbooks_number"], ref["quickbooks_record_id"]) == ("006231", "verified-transaction")
        assert ref["confirmed_by"] and ref["confirmation_method"] == "connector_receipt"
        assert desktop_status(client)["number_checks"][key]["state"] == "confirmed"
        if kind == "invoice":
            assert (tmp_path / "pds_desktop_pdfs" / (ref["numbered_pdf_sha256"] + ".pdf")).is_file()
    assert client.post(url, json=payload).status_code == 409
    ticket, progress = begin(client, auth)
    assert progress == expected_progress
    if balance_due:
        check_invoice_balance(client, ticket, fields)
    elif kind=="supplier_po":
        query=poll(client,ticket)[0]
        assert query.tag=='PurchaseOrderQueryRq' and query.findtext('TxnID')==fields['TxnID']
        queried=response(query,statusSeverity="Info")
        element(queried,'PurchaseOrderRet',dict(fields,IsFullyReceived='false'))
        assert accept(client,ticket,queried)=='100'
    close(client, ticket)


def test_only_reuse_applicable_confirmed_settings(tmp_path):
    from types import SimpleNamespace

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path)))
    record = dict(username="office", file="D:/Test.QBW", company="Trial", verified_at="today")
    tax = ET.fromstring("<ItemSalesTaxRet><ListID>tx</ListID><FullName>Local Tax</FullName><TaxRate>7.75</TaxRate></ItemSalesTaxRet>")
    items.save_page(request, record, {"run":"current"}, [tax], 0)
    values = {"terms":"Net 30", "site":"12 Main St.", "tax_rate":"7.75",
              "lines":[{"taxable":True, "match":{"reason":"Previously used"}}]}
    prior = dict(state="created", txn="t", reference="03206", scope=directory.company_scope(record),
                 kind="invoice", check={"party":"c1"}, ids={"tax_item":"tx"},
                 values=dict(deepcopy(values), terms="30 Days", source_terms="Net 30", taxable_code="Tax"))
    ledger = {"items":{"invoice:1":prior}}
    with directory.connection(request) as db:
        def settings(current, party="c1", kind="invoice"):
            return posting.saved_settings(db, record, ledger, kind, {"party":party}, current)
        result = settings(values)
        assert result["terms"] == "30 Days" and result["tax_item_id"] == "tx"
        assert settings(values, party="c2") is None
        for changes in [{"site":"16 Other St."}, {"tax_rate":"8"}, {"terms":"Net 15"},
                        {"lines":[{"taxable":True, "match":{"reason":"Exact match"}}]}]:
            assert settings(dict(values, **changes)) is None
        alt = deepcopy(prior)
        alt["values"]["terms"] = "Different Terms"
        ledger["items"]["invoice:2"] = alt
        assert settings(values) is None
        del ledger["items"]["invoice:2"]
        prior["ids"]["tax_item"] = "inactive"
        assert settings(values) is None
        prior["kind"] = "supplier_po"
        assert settings(values, kind="supplier_po") == {}
        assert settings(values, kind="supplier_po", party="another") is None


def test_conflicting_successful_part_choices_require_selection(tmp_path):
    from types import SimpleNamespace

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path)))
    record = dict(username="office", file="D:/Test.QBW", company="Trial", verified_at="today")
    rows = [ET.fromstring(f"<ItemServiceRet><ListID>{key}</ListID><FullName>{name}</FullName></ItemServiceRet>")
            for key, name in (("a", "Trip"), ("b", "Travel"))]
    items.save_page(request, record, {"run":"current"}, rows, 0)
    ledger = {"items":{}}
    for idx, (ident, name) in enumerate((("a", "Trip"), ("b", "Travel"))):
        line = {"code":"TRIP", "item":name}
        ledger["items"][str(idx)] = dict(scope=directory.company_scope(record), state="created", kind="invoice",
                                        values={"lines":[line]}, ids={"item:"+name:ident}, received_at=str(idx))
    lines = [{"code":"TRIP"}]
    with directory.connection(request) as db:
        items.suggestions(db, record, ledger, "invoice", lines)
        assert lines[0]["ambiguous"] and lines[0]["match"] is None
