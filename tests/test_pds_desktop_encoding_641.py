"""Exercise Web Connector encoding, legacy posting recovery and duplicate prevention."""
import json
from xml.etree import ElementTree as ET

import pytest
from fastapi import HTTPException

from app.services import pds_desktop_posting as posting
from test_pds_desktop_matching_639 import finish_header_refresh
from test_pds_desktop_posting_640 import (
    BASE, DAY, FILE, accept, begin, check_replies, client, close, desktop_status, element,
    poll, ready, respond, response, rpc, setup_post,
)


@pytest.mark.parametrize("kind", ["invoice", "supplier_po"])
def test_qbxml_crosses_windows_codepages_without_losing_document_text(kind):
    words = 'Café – 36″ × 80″, “closer” & <bracket> / ½\u00a0in.'
    name = 'Hardware:Équerre & clips'
    source = dict(items=[dict(item=name, description=words, qty=1, rate=490)],
                  line_items=[dict(item=name, description=words, quantity=1, rate=490)],
                  ship_to='Bâtiment B', total='490', terms='Net 30', work=words)
    check = dict(party='123', date=DAY, total='490', subtotal='490')
    values = posting.layout(kind, source, check)
    values['lines'][0]['item'] = name
    values.update(tax_item='Tax', taxable_code='Tax', exempt_code='Non')
    post = dict(kind=kind, scope='fixture', number='LOCAL-1', check=check, values=values)
    post['ids'] = {key:'123' for key, _, _, _ in posting.checks(post)}
    preflight = posting.check_xml(post, 2)
    add = posting.add_xml(post, 3)
    for text in (preflight, add):
        assert text.isascii()
        assert text.encode('cp1252') == text.encode('utf-8')
        assert '&amp;' in text
    assert ET.fromstring(preflight.encode('cp1252')).findtext('.//ItemQueryRq/FullName') == name
    doc = ET.fromstring(add.encode('cp1252'))
    assert doc.findtext('.//Desc') == words
    if kind == 'invoice':
        assert doc.findtext('.//Memo') == 'Doorks LOCAL-1'
        from datetime import date, timedelta
        assert doc.findtext('.//DueDate') == str(date.fromisoformat(DAY) + timedelta(days=30))
    else:
        assert doc.findtext('.//Memo').endswith(words)
    assert doc.findtext('.//ShipAddress/Addr1') == ('Bâtiment B' if kind == 'supplier_po' else None)
    assert doc.findtext('.//Addr1') == 'Bâtiment B'
    assert doc.findtext('.//IsToBeEmailed') == 'false'


def stored(path):
    return json.loads(path.read_text())


def test_retry_legacy_parse_error_via_office_and_normal_web_connector(client, ready, tmp_path):
    auth, number, url, payload = setup_post(client, ready, "supplier_po")
    key = "supplier_po:" + number
    assert client.post(url, json=payload).is_success
    ticket, _ = begin(client, auth)
    assert respond(client, ticket, check_replies(poll(client, ticket))) == "95"
    original = poll(client, ticket)[0].find("PurchaseOrderAdd")
    progress = rpc(client, "receiveResponseXML", ticket=ticket, response="", hresult="0x80040400")
    assert finish_header_refresh(client, ticket, progress) == "100"
    close(client, ticket)
    status = desktop_status(client)["postings"][key]
    assert status["state"] == "uncertain" and "retry_check_id" not in status
    assert client.post(url, json=payload).status_code == 409

    posting_path = tmp_path / "pds_desktop_posting.json"
    ledger = stored(posting_path)
    original_post = ledger["items"][key]
    assert original_post.pop("connector_error") == posting.XML_PARSE_ERROR
    original_post["message"] = posting.LEGACY_CONNECTOR_ERROR
    posting_path.write_text(json.dumps(ledger))

    number_url = BASE + "/numbers/supplier_po/" + number
    lookup = client.post(number_url + "/check", json={"reference":""}).json()
    ticket, _ = begin(client, auth)
    query = poll(client, ticket)[0]
    rs = response(query, statusSeverity="Info")
    rs.set("statusCode", "1")
    assert accept(client, ticket, rs) == "100"
    close(client, ticket)
    settings_path = tmp_path / "pds_quickbooks_desktop.json"
    settings = stored(settings_path)
    lookup_record = settings["items"]["number_checks"][key]
    assert lookup_record.pop("post_attempt_id") == status["id"]
    assert lookup_record.pop("no_rows") is True
    settings_path.write_text(json.dumps(settings))

    receipt = desktop_status(client)["postings"][key]
    assert receipt["retry_check_id"] == lookup["id"]
    approval = dict(post_id=receipt["id"], check_id=lookup["id"], confirmed_parse_rejection=True)
    for headers in ({"office-role":"tech"}, {"office-role":"office"}, {"workspace":"sdc"}):
        assert client.post(url + "/retry", json=approval, headers=headers).status_code == 403
    assert client.post(url + "/retry", json=dict(approval, check_id='0'*32)).status_code == 409
    assert client.post(url + "/retry", json=dict(approval, confirmed_parse_rejection=False)).status_code == 422
    assert client.post(url + "/retry", json=approval).json() == {"state":"queued"}
    assert client.post(url + "/retry", json=approval).status_code == 409
    retry = stored(posting_path)["items"][key]
    assert retry["attempts"] == [original_post] and retry["id"] != receipt["id"]
    assert "ids" not in retry and "submitted_at" not in retry
    assert retry["used_check_id"] == lookup["id"]
    assert retry["actor"] and retry["values"] == original_post["values"]

    ticket, _ = begin(client, auth)
    queries = poll(client, ticket)
    assert [q.tag for q in queries] == ["PurchaseOrderQueryRq", "VendorQueryRq", "ItemQueryRq"]
    assert respond(client, ticket, check_replies(queries)) == "95"
    raw = rpc(client, "sendRequestXML", ticket=ticket, strCompanyFileName=FILE)
    assert raw.isascii()
    add = ET.fromstring(raw)[0][0]
    doc = add.find("PurchaseOrderAdd")
    assert doc.findtext("ExternalGUID") == original.findtext("ExternalGUID")
    assert doc.findtext("PurchaseOrderLineAdd/Rate") == "490.00"
    assert doc.findtext("IsToBeEmailed") == "false" and doc.find("RefNumber") is None
    assert poll(client, ticket) is None
    rs = response(add, statusSeverity="Info")
    element(rs, "PurchaseOrderRet", {"TxnDate":DAY, "TxnID":"fixture-txn", "RefNumber":"QB-451",
            "VendorRef":{"ListID":"v1"}, "TotalAmount":"490.00"})
    assert accept(client, ticket, rs) == "100"
    close(client, ticket)
    receipt = desktop_status(client)["postings"][key]
    assert receipt["reference"] == "QB-451" and "retry_check_id" not in receipt
    assert client.post(number_url + "/confirm", json={"check_id":receipt["id"]}).json() == {"number":"QB-451"}


@pytest.mark.parametrize("post_change,check_change", [
    ({"connector_error":"0x80040410"}, {}), ({"message":"Connection lost"}, {}),
    ({"state":"issued"}, {}), ({"returned_txn":"txn"}, {}), ({"used_check_id":"lookup"}, {}),
    ({}, {"post_attempt_id":"different"}), ({}, {"state":"matched"}), ({}, {"no_rows":False}),
    ({}, {"scope":"different"}), ({}, {"reference":"001"}), ({}, {"total":"450.00"}),
    ({}, {"kind":"invoice"}), ({}, {"txn":"txn"}),
])
def test_inconclusive_or_stale_lookup_cannot_release_write(post_change, check_change):
    facts = dict(total="490.00", date=DAY, party="vendor")
    post = dict(kind="supplier_po", scope="company", id="post", check=facts, state="uncertain",
                submitted_at="2026-12-02T12:09:11", message=posting.LEGACY_CONNECTOR_ERROR)
    check = dict(facts, id="lookup", state="review", scope="company", kind="supplier_po",
                 reference="", no_rows=True)
    assert posting.can_retry_rejected_xml(post, check)
    assert not posting.can_retry_rejected_xml({**post, **post_change}, {**check, **check_change})


def test_duplicate_created_after_lookup_stops_retry_before_add(client, ready):
    auth, number, url, payload = setup_post(client, ready, "supplier_po")
    key = "supplier_po:" + number
    assert client.post(url, json=payload).is_success
    ticket, _ = begin(client, auth)
    assert respond(client, ticket, check_replies(poll(client, ticket))) == "95"
    assert poll(client, ticket)[0].tag == "PurchaseOrderAddRq"
    progress = rpc(client, "receiveResponseXML", ticket=ticket, response="", hresult="0x80040400")
    assert finish_header_refresh(client, ticket, progress) == "100"
    close(client, ticket)
    lookup = client.post(BASE + "/numbers/supplier_po/" + number + "/check", json={}).json()
    ticket, _ = begin(client, auth)
    assert accept(client, ticket, response(poll(client, ticket)[0], statusSeverity="Info")) == "100"
    close(client, ticket)
    receipt = desktop_status(client)["postings"][key]
    assert receipt["retry_check_id"] == lookup["id"]
    approval = dict(post_id=receipt["id"], check_id=lookup["id"], confirmed_parse_rejection=True)
    assert client.post(url + "/retry", json=approval).is_success
    ticket, _ = begin(client, auth)
    assert respond(client, ticket, check_replies(poll(client, ticket), duplicate=True)) == "100"
    stopped = desktop_status(client)["postings"][key]
    assert stopped["state"] == "blocked" and "Possible existing transaction" in stopped["message"]
    assert poll(client, ticket) is None


@pytest.mark.parametrize("field", ["null\x00byte", "lone surrogate\ud800", "bad XML\uffff"])
def test_control_characters_are_rejected_before_submission(field):
    with pytest.raises(HTTPException) as error:
        posting.text_field(field, 200, "line description")
    assert error.value.status_code == 422
