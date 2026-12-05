"""Release checks for PDS purchasing, product-page suggestions and phone messages."""
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.routers import data, pds_phone_intake as phone, pds_purchase_orders as po, pds_supplier_quotes as quotes
from app.services.pds_product_metadata import extract
from test_pds_phone_and_chat_660 import calls


@pytest.fixture
def office(tmp_path, monkeypatch):
    monkeypatch.setenv("DOORKS_DATA_DIR", str(tmp_path))
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path, project_root=tmp_path)),
                           state=SimpleNamespace(auth_user={"id":"office-test","name":"Office Test"}, auth_role="office_admin"),
                           session={"active_platform":"pds"})


def test_new_intake_requires_both_prices_and_links_supplier(office):
    supplier = po.create_supplier(po.POInput(data={"name":"Example Hardware"}), office)["item"]
    fields = {"part_number":"EX-1", "description":"Test closer", "price":80, "supplier":"example hardware"}
    for missing in ["price","supplier_rate"]:
        invalid = dict(fields, supplier_rate=0)
        del invalid[missing]
        with pytest.raises(HTTPException, match="required"):
            data.create_catalog_intake(office, data.PartPayload(**invalid))
    item = data.create_catalog_intake(office, data.PartPayload(**fields, supplier_rate=0))["item"]
    assert item["supplier_id"] == supplier["id"] and item["supplier_rate"] == 0
    po.update_supplier(supplier["id"], po.POInput(data={"name":"Renamed Hardware"}), office)
    edited = data.update_part(office, item["id"], data.PartPayload(**{"description":"New description"}))["item"]
    assert edited["supplier"] == "Renamed Hardware" and edited["supplier_id"] == supplier["id"]
    assert edited["price"] == 80 and po.list_supplier_parts(supplier["id"],office)["items"][0]["id"] == item["id"]
    with pytest.raises(HTTPException,match="linked parts"):
        po.delete_supplier(supplier["id"],office)


def test_legacy_catalog_can_be_browsed_by_supplier(office):
    supplier = po.create_supplier(po.POInput(data={"name":"Parts House"}), office)["item"]
    data._parts_path(office).write_text(json.dumps({"items":[{"id":"legacy","supplier":"parts house","part_number":"X-10"}]}))
    po.update_supplier(supplier["id"],po.POInput(data={"name":"New Parts House"}),office)
    po.create_supplier(po.POInput(data={"name":"Parts House"}),office)
    assert po.list_supplier_parts(supplier["id"],office)["items"][0]["id"] == "legacy"


def test_only_unsent_quote_drafts_can_be_discarded(office):
    draft = quotes.create_quote(quotes.QuoteDraft(description="Sample hinge",supplier_name="Example Supply"), office)["item"]
    assert quotes.discard_draft(draft["id"],office)["ok"]
    assert quotes.discard_draft(draft["id"],office)["ok"]
    assert not quotes.list_quotes(office)["items"]
    with quotes._locked(office) as path:
        rows=quotes._read(path)
        assert rows[0]["history"][-1]["action"]=="discarded"
        rows[0].update(status="sent", id="sent", discarded_at=None)
        quotes._save(path,rows)
    with pytest.raises(HTTPException, match="unsent"):
        quotes.discard_draft("sent",office)


def test_product_reader_nested_graph_and_variant():
    product={"@graph":[{"@type":"Brand","@id":"#brand","name":"Example"},
                       {"@type":"Product","url":"/products/left","name":"Left hinge","sku":"LH"},
                       {"@type":"Product","url":"/products/right","name":"Right hinge","mpn":"RH-2",
                        "brand":{"@id":"#brand"},"image":{"url":"/media/right.jpg"}}]}
    html="<script type='application/ld+json'>"+json.dumps(product)+"</script>"
    fields=extract(html,"https://example.test/products/right")
    assert (fields["part_number"], fields["manufacturer"], fields["image_url"]) == ("RH-2","Example","https://example.test/media/right.jpg")
    assert not extract(html,"https://example.test/products")["part_number"]


def test_product_spec_table_and_malformed_optional_image():
    html="<meta property='og:image' content='https://[bad'><h1>Closer &amp; arm</h1><dl><dt>Part number</dt><dd>X-2</dd></dl><table><tr><th>Manufacturer</th><td>Acme</td></tr></table>"
    assert extract(html,"https://example.test/x")=={"description":"Closer & arm","manufacturer":"Acme","part_number":"X-2","image_url":"","supplier":""}


@pytest.mark.parametrize("kind", ["voicemail","inquiry"])
def test_callback_practice_save_retry_and_office_handling(calls, office, kind):
    client, body, headers, store = calls
    client.app.state.data_dir = office.app.state.data_dir
    office.app.state.calendar_store = store
    body["args"]={"kind":kind,"contact":"Pat","phone":"619-555-0123","message":"Please call back","confirmed":True}
    assert client.post("/pds-phone/message",json=body).status_code==403
    assert client.post("/pds-phone/practice-message",json=body,headers=headers).json()["saved"] is False
    assert phone.office_status(office)["messages"]==[]
    for _ in range(2):
        assert client.post("/pds-phone/message",json=body,headers=headers).is_success
    result=phone.office_status(office)
    assert len(result["messages"])==1 and result["received"]==0
    body["args"]["message"]="Conflicting message"
    assert client.post("/pds-phone/message",json=body,headers=headers).status_code==409
    ident=result["messages"][0]["id"]
    office.state.auth_role="tech"
    with pytest.raises(HTTPException):phone.handle_message(ident,office)
    office.state.auth_role="office_admin"
    assert phone.handle_message(ident,office)["handled"] and not phone.office_status(office)["messages"]
