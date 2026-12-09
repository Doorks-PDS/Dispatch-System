import json
from uuid import uuid4
import pytest
from fastapi import HTTPException
from app.routers import pds_purchase_orders as po, data
from test_moses_receiving_actions import req, seed


@pytest.mark.parametrize("legacy",[False,True])
def test_split_delivery_and_retry(tmp_path,legacy,monkeypatch):
    monkeypatch.setattr(data,"_parts_path",lambda request:tmp_path/"parts_catalog.json")
    request=req(tmp_path)
    request.state.auth_user={"id":"qa","name":"Warehouse","role":"office_admin"}
    request.app.state.project_root=tmp_path
    path=seed(tmp_path,"pds")
    orders=json.loads(path.read_text())
    orders[0]["line_items"]=json.dumps([dict(part_id=k,item=k,description=k,quantity=q) for k,q in zip("ABC",[5,2,1])])
    path.write_text(json.dumps(orders))
    (tmp_path/"parts_catalog.json").write_text(json.dumps({"items":[{"id":k,"item_type":"part"} for k in "ABC"]}))
    prior=""
    if legacy:
        old=po.receive_po("pds","po-1",po.ReceiveInput(quantity=7,request_id="old"),request)
        prior=old["event"]["id"]
    def receipt(values,backorder=False):
        rows=po.list_receiving("pds",request)["orders"][0]["lines"]
        return po.Delivery(request_id=uuid4(),lines=[po.DeliveryLine(key=r["key"],quantity=q,backorder=backorder and not q,stock=bool(q)) for r,q in zip(rows,values)])
    first=receipt([5,2,0],True)
    first.allocate_event=prior
    po.receive_lines("po-1",first,request)
    assert po.receive_lines("po-1",first,request)["duplicate"]
    row=po.list_receiving("pds",request)["orders"][0]
    assert [r["remaining"] for r in row["lines"]]==[0,0,1] and row["received"]==7
    assert row["lines"][2]["backorder"] and not row["unallocated_received"]
    assert data._pds_stock_balances(request)=={"A":5,"B":2}
    with pytest.raises(HTTPException):
        po.receive_lines("po-1",receipt([1,0,0]),request)
    po.receive_lines("po-1",receipt([0,0,1]),request)
    assert po.list_receiving("pds",request)["orders"][0]["receiving_status"]=="Received"
    assert data._pds_stock_balances(request)=={"A":5,"B":2,"C":1}


def test_old_unstocked_delivery_links_once_and_ambiguous_sku_requires_selection(tmp_path,monkeypatch):
    from app.services import pds_delivery_lines as delivery
    monkeypatch.setattr(data,"_parts_path",lambda _:tmp_path/"parts_catalog.json")
    request=req(tmp_path)
    request.state.auth_user={"id":"warehouse","role":"office_admin","name":"Warehouse"}
    path=seed(tmp_path,"pds")
    orders=json.loads(path.read_text())
    orders[0]["line_items"]=[{"item":"A X 49","quantity":2,"description":"Sensor"}]
    path.write_text(json.dumps(orders))
    catalog=[{"id":"sensor","part_number":"AX-49","item_type":"part"}]
    (tmp_path/"parts_catalog.json").write_text(json.dumps({"items":catalog}))
    row=po.list_receiving("pds",request)["orders"][0]["lines"][0]
    assert row["part_id"]=="sensor"
    payload=po.Delivery(request_id=uuid4(),lines=[po.DeliveryLine(key=row["key"],quantity=2)])
    po.receive_lines("po-1",payload,request)
    event=po._receive_events(request,"pds")[0]
    link=po.ReceiptStockLink(part_id="sensor",line_key=row["key"])
    po.stock_previous_receipt(event["id"],link,request)
    assert po.stock_previous_receipt(event["id"],link,request)["duplicate"]
    assert data._pds_stock_balances(request)=={"sensor":2}
    index=delivery.number_index({"sensor":catalog[0],"second":{"part_number":"AX49"}})
    assert not delivery.resolve_part({"sku":"AX49"},{},index)
