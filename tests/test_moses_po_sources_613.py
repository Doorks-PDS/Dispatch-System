"""PDS PO source review never writes an order or turns unknown cost into zero."""
from copy import deepcopy
import json
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from app.services import moses_pds_po_sources_613 as po


class Jobs:
    def __init__(self):
        self.rows = [{"id": "job-1", "job_number": "1126-76", "customer": "Saved Customer",
                      "address": "100 Saved Street", "po_number": "CUSTOMER-PO-7"}]

    def list_jobs(self):
        return deepcopy(self.rows)


@pytest.fixture
def source(tmp_path):
    suppliers = [{"id": "home", "name": "The Home Depot, Inc.", "address": "100 Supplier Road"},
                 {"id": "seclock", "name": "SecLock", "address": "200 Supplier Road"}]
    supplier_path = tmp_path / "pds_suppliers" / "records.json"
    supplier_path.parent.mkdir()
    supplier_path.write_text(json.dumps(suppliers))
    catalog_path = tmp_path / "parts_catalog.json"
    catalog_path.write_text(json.dumps({"items": [
        {"id": "part-1", "part_number": "HD-01", "description": "Saved fastener kit",
         "supplier": "Home Depot", "supplier_rate": "12.50", "price": "99.00"},
        {"id": "part-2", "part_number": "8600", "description": "Saved exit device",
         "supplier": "SecLock", "supplier_rate": "300.00", "price": "631.00"},
        {"id": "part-3", "part_number": "PRICE-ONLY", "description": "Retail price only", "price": "120"},
        {"id": "misc", "part_number": "Miscellaneous parts", "description": "Old misc description",
         "item_type": "service", "supplier_rate": "20", "price": "50"},
    ]}))
    request = SimpleNamespace(state=SimpleNamespace(auth_user={"id": "admin", "name": "Office User"},
        auth_role="office_admin", moses_user_inputs=[]), session={"active_platform": "pds"},
        app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path, calendar_store=Jobs())))
    return request, tmp_path, supplier_path, catalog_path


def build(source, **details):
    request = source[0]
    return po.build_purchase_order(request, {"id": "job-1", "customer": "Forged client name"}, details)


def test_supplier_search_normalizes_names_without_selecting_or_creating(source):
    request, root, path, _ = source
    rows = json.loads(path.read_text())
    rows += [{"id": "archived", "name": "Home Depot", "supplier_archived": True},
             {"id": "inactive", "name": "Home Depot", "active": False}]
    path.write_text(json.dumps(rows))
    before = {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    result = po.search_suppliers(request, "Home Depot LLC")
    assert result["matching_count"] == 1
    assert result["matches"][0]["id"] == "home"
    assert result["matches"][0]["exact_name_match"]
    assert result["read_only"]
    assert before == {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_supplier_search_is_bounded_and_preserves_ambiguous_choices(source):
    request, _, path, _ = source
    rows = [{"id": f"supplier-{i}", "name": f"Home Depot Branch {i}"} for i in range(15)]
    path.write_text(json.dumps(rows))
    result = po.search_suppliers(request, "Home Depot")
    assert result["matching_count"] == 15
    assert len(result["matches"]) == 12 and result["truncated"]
    assert "supplier_id" not in result


def test_missing_supplier_store_stays_missing(tmp_path):
    request = SimpleNamespace(state=SimpleNamespace(auth_user={"id": "admin"}, auth_role="office_admin"),
        session={"active_platform": "pds"}, app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path)))
    assert po.search_suppliers(request, "Home Depot")["matching_count"] == 0
    assert list(tmp_path.iterdir()) == []


def test_duplicate_supplier_ids_stop_safely(source):
    request, _, path, _ = source
    path.write_text(json.dumps([{"id": "home", "name": "Home Depot"}, {"id": "home", "name": "Other"}]))
    with pytest.raises(HTTPException) as exc:
        po.search_suppliers(request, "Home Depot")
    assert exc.value.status_code == 503


def test_miscellaneous_request_is_nonstock_unpriced_and_has_real_job_context(source):
    result = build(source, supplier_id="home", scope="I need miscellaneous parts")
    editor = result["editor"]
    assert editor["customer"] == "Saved Customer" and editor["work_order"] == "1126-76"
    assert editor["vendor"] == "The Home Depot, Inc."
    assert editor["status"] == "Draft" and "po_number" not in editor
    assert editor["line_items"] == [{"item": "Miscellaneous parts", "description": po.MISC_DESCRIPTION,
        "quantity": None, "rate": None, "unit": "", "nonstock": True}]
    assert editor["total"] is None and editor["tax"] is None and editor["shipping"] is None
    assert "Line 1 supplier cost" in result["missing_fields"]
    assert result["draft_only"] and not result["sent"] and not result["number_allocated"]


def test_model_prices_and_quantities_without_user_evidence_stay_unknown(source):
    request = source[0]
    request.state.moses_user_inputs = ["Job 75 needs a Home Depot purchase order for miscellaneous parts."]
    result = build(source, supplier_id="home", parts=[{"item": "Miscellaneous parts", "quantity": 75, "unit_cost": 75}])
    assert result["editor"]["line_items"][0]["quantity"] is None
    assert result["editor"]["line_items"][0]["rate"] is None


def test_explicit_user_amounts_build_reviewable_total_without_writes(source):
    request, root, _, _ = source
    before = {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    request.state.moses_user_inputs = "Miscellaneous parts, quantity 2, unit cost $75.00; tax $10; shipping $0"
    result = build(source, supplier_id="home", parts=[{"item": "Miscellaneous parts", "quantity": 2, "unit_cost": 75}], tax=10, shipping=0)
    assert result["editor"]["total"] == 160
    assert result["missing_fields"] == []
    assert result["sources"]["parts"][0]["cost_source"] == "user_statement"
    assert before == {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    assert request.app.state.calendar_store.rows[0]["po_number"] == "CUSTOMER-PO-7"


def test_latest_explicit_correction_wins_and_percentage_is_not_tax_amount(source):
    request = source[0]
    request.state.moses_user_inputs = ["Miscellaneous parts quantity 1, unit cost $50", "Change unit cost to $75; tax 7.75%"]
    result = build(source, supplier_id="home", parts=[{"item": "Miscellaneous parts", "quantity": 1, "unit_cost": 75}], tax=7.75)
    assert result["editor"]["line_items"][0]["rate"] == 75
    assert result["editor"]["line_items"][0]["quantity"] == 1
    assert result["editor"]["tax"] is None
    assert result["editor"]["total"] is None


def test_multiline_amounts_need_one_item_per_statement(source):
    request = source[0]
    request.state.moses_user_inputs = ["Miscellaneous parts and PRICE-ONLY quantity 2, unit cost $10"]
    details = {"supplier_id": "home", "parts": [
        {"item": "Miscellaneous parts", "quantity": 2, "unit_cost": 10},
        {"part_id": "part-3", "quantity": 2, "unit_cost": 10}]}
    mixed = build(source, **details)
    assert all(line["rate"] is None and line["quantity"] is None for line in mixed["editor"]["line_items"])
    request.state.moses_user_inputs = ["Miscellaneous parts quantity 2, unit cost $10; PRICE-ONLY quantity 2, unit cost $10"]
    separate = build(source, **details)
    assert all(line["rate"] == 10 and line["quantity"] == 2 for line in separate["editor"]["line_items"])


def test_catalog_purchase_cost_does_not_use_customer_price(source):
    request = source[0]
    request.state.moses_user_inputs = ["Buy two HD-01 kits"]
    result = build(source, supplier_id="home", parts=[{"part_id": "part-1", "quantity": 2, "unit_cost": 99}])
    line = result["editor"]["line_items"][0]
    assert line["item"] == "HD-01" and line["quantity"] == 2 and line["rate"] == 12.5
    assert result["sources"]["parts"][0]["cost_source"] == "saved_catalog:supplier_rate"


def test_different_supplier_cost_is_not_reused_for_home_depot(source):
    result = build(source, supplier_id="home", parts=[{"part_id": "part-2"}])
    assert result["editor"]["line_items"][0]["rate"] is None
    assert result["sources"]["parts"][0]["cost_source"] == "Catalog price belongs to another supplier"


def test_retail_only_price_and_miscellaneous_fixed_price_are_not_purchase_cost(source):
    for ident in ("part-3", "misc"):
        result = build(source, supplier_id="home", parts=[{"part_id": ident}])
        assert result["editor"]["line_items"][0]["rate"] is None
    assert build(source, supplier_id="home", parts=[{"part_id": "misc"}])["editor"]["line_items"][0]["description"] == po.MISC_DESCRIPTION


@pytest.mark.parametrize("field,value", [("quantity", -1), ("quantity", True), ("quantity", "NaN"), ("unit_cost", "Infinity"), ("unit_cost", -5)])
def test_invalid_numeric_inputs_fail_before_any_order_write(source, field, value):
    with pytest.raises(HTTPException) as exc:
        build(source, supplier_id="home", parts=[{"item": "Miscellaneous parts", field: value}])
    assert exc.value.status_code == 422
    assert not (source[1] / "pds_purchase_orders").exists()


def test_exact_ids_and_archived_suppliers_are_enforced(source):
    request, _, path, _ = source
    with pytest.raises(HTTPException):
        build(source, supplier_id="Home Depot", parts=[])
    with pytest.raises(HTTPException):
        po.build_purchase_order(request, {"id": "job-does-not-exist"}, {})
    rows = json.loads(path.read_text()); rows[0]["supplier_archived"] = True
    path.write_text(json.dumps(rows))
    with pytest.raises(HTTPException):
        build(source, supplier_id="home")


def test_sources_change_when_saved_record_changes(source):
    request, _, path, catalog = source
    details = {"supplier_id": "home", "parts": [{"part_id": "part-1"}]}
    original = build(source, **details)["sources"]
    rows = json.loads(path.read_text()); rows[0]["address"] = "Updated address"; path.write_text(json.dumps(rows))
    doc = json.loads(catalog.read_text()); doc["items"][0]["supplier_rate"] = "15"; catalog.write_text(json.dumps(doc))
    request.app.state.calendar_store.rows[0]["customer"] = "Changed customer"
    updated = build(source, **details)["sources"]
    assert original["job"]["fingerprint"] != updated["job"]["fingerprint"]
    assert original["supplier"]["fingerprint"] != updated["supplier"]["fingerprint"]
    assert original["parts"][0]["fingerprint"] != updated["parts"][0]["fingerprint"]


def test_duplicate_parts_and_unknown_detail_fields_are_rejected(source):
    with pytest.raises(HTTPException):
        build(source, supplier_id="home", parts=[{"part_id": "part-1"}, {"part_id": "part-1"}])
    with pytest.raises(HTTPException):
        build(source, supplier_id="home", status="Ordered")
    with pytest.raises(HTTPException):
        build(source, supplier_id="home", parts=[], line_items=[])


@pytest.mark.parametrize("workspace,role,user", [("sdc", "office_admin", {"id": "admin"}), ("pds", "tech", {"id": "tech"}), ("pds", "office_admin", None)])
def test_scope_and_auth_apply_to_both_helpers(source, workspace, role, user):
    request = source[0]
    request.session["active_platform"] = workspace
    request.state.auth_role = role
    request.state.auth_user = user
    for call in (lambda: po.search_suppliers(request, "Home Depot"), lambda: build(source, supplier_id="home")):
        with pytest.raises(HTTPException) as exc:
            call()
        assert exc.value.status_code == (401 if user is None else 403)


def test_http_form_amounts_require_exact_line_attestation(source):
    request = source[0]
    details = {"supplier_id": "home", "scope": "Miscellaneous parts", "parts": [
        {"item": "Miscellaneous parts", "quantity": 1, "unit_cost": 42.5}], "tax": 0, "shipping": 0}
    request.state.moses_document_human_details = deepcopy(details)
    result = build(source, **details)
    assert result["editor"]["total"] == 42.5
    assert result["sources"]["parts"][0]["quantity_source"] == "human_form"
    assert result["editor"]["tax"] == result["editor"]["shipping"] == 0
    changed = deepcopy(details)
    changed["parts"][0]["unit_cost"] = 75
    result = build(source, **changed)
    assert result["editor"]["line_items"][0]["quantity"] is None
    assert result["editor"]["line_items"][0]["rate"] is None


def test_http_form_evidence_does_not_move_between_purchase_items(source):
    request = source[0]
    first = {"item": "One off hardware", "quantity": 3, "unit_cost": 12}
    second = {"item": "Other hardware", "quantity": 7, "unit_cost": 22}
    request.state.moses_document_human_details = {"parts": [deepcopy(first), deepcopy(second)]}
    result = build(source, supplier_id="home", parts=[second, first])
    assert all(row["quantity"] is None and row["rate"] is None for row in result["editor"]["line_items"])


def test_production_job_snapshot_never_calls_migrating_list(source):
    request, root, _, _ = source
    store = request.app.state.calendar_store
    store.path = root / "calendar_jobs.json"
    store.path.write_text(json.dumps({"jobs": store.rows}))
    def forbidden():
        raise AssertionError("Read-only draft must not run legacy job migration")
    store.list_jobs = forbidden
    before = store.path.read_bytes()
    result = build(source, supplier_id="home", scope="Miscellaneous parts")
    assert result["editor"]["customer"] == "Saved Customer"
    assert store.path.read_bytes() == before
    store.path.write_text('{"jobs": "invalid"}')
    with pytest.raises(HTTPException) as exc:
        build(source, supplier_id="home", scope="Miscellaneous parts")
    assert exc.value.status_code == 503
