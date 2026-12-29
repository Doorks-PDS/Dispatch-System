"""Office Business Hub list previews against isolated registers and the actual PDF renderers."""

from copy import deepcopy
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace

from pypdf import PdfReader
import pytest

from app.services import pds_hub_summary as hub
import test_pds_document_permissions as document_routes
import test_pds_po_price_permissions as purchase_routes


docs_api = document_routes.api
po_api = purchase_routes.api


def pdf_text(pdf):
    return "\n".join(page.extract_text() for page in PdfReader(BytesIO(pdf)).pages)


def dollars(value):
    return f"${float(value):,.2f}"


@pytest.mark.parametrize("role", ["office", "office_admin"])
@pytest.mark.parametrize("kind", ["invoice", "estimate"])
@pytest.mark.parametrize("rate,exempt", [(0, "government"), (0, "tribal"), (7.75, ""), (8.125, "")])
def test_pdf_parity_and_no_mutation(docs_api, role, kind, rate, exempt):
    docs_api.headers["role"] = role
    payload = dict(
        customer="Example Shop",
        job_id="job1",
        job_number="1226-11",
        tax_rate=rate,
        tax_exemption=exempt,
        items=[
            dict(code="LABOR", description="Labor", qty=1.75, rate=175, taxable=False),
            dict(code="TRIP", description="Trip", kind="trip", qty=1, rate=175, taxable=False),
            dict(code="FUEL", description="Fuel", kind="fuel", qty=1, rate=20, taxable=False),
            dict(code="ABC-45", description="Door closer", kind="part", qty=3, rate=316.865),
            dict(code="CO", description="Credit", kind="other", qty=1, rate=-50, taxable=True),
        ],
    )
    row = docs_api.post("/documents/" + kind, json=payload).raise_for_status().json()["doc"]
    path = Path(row["path"])
    pdf = path.read_bytes()
    index = docs_api.app.state.documents_store.index_path
    saved = index.read_bytes()
    url = f"/documents?type={kind}&job_id=job1"
    plain = docs_api.get(url).raise_for_status().json()["items"]
    assert "hub_summary" not in plain[0]
    [detail] = docs_api.get(url + "&hub_summary=1").raise_for_status().json()["items"]
    summary = detail.pop("hub_summary")
    assert [detail] == plain
    assert summary["source"] == "saved"
    assert [l["kind"] for l in summary["lines"]] == ["labor", "service", "service", "part", "other"]
    assert summary["lines"][0]["qty"] == "1.75"
    assert summary["lines"][3]["code"] == "ABC-45"
    assert summary["lines"][3]["label"] == "Door closer"
    assert summary["lines"][4]["amount"] == "-50.00"
    text = pdf_text(pdf)
    for key in ("total", "subtotal", "tax"):
        assert dollars(summary[key]) in text
    for line in summary["lines"]:
        assert dollars(line["amount"]) in text
    assert index.read_bytes() == saved and path.read_bytes() == pdf
    assert docs_api.get(url).json()["items"] == plain


@pytest.mark.parametrize("role", ["office", "office_admin"])
@pytest.mark.parametrize("legacy", [True, False])
def test_po_list_matches_printed_supplier_prices_without_writing(po_api, role, legacy):
    client, path, _ = po_api
    client.headers["role"] = role
    raw = dict(
        id="sample",
        po_number="PO-22222",
        vendor="Example Supplier",
        tax=12.50,
        shipping=15,
        total="152.505",
        description="Hinge",
        quantity=2,
        unit_cost="62.5025",
        item_type="H-35",
    )
    if not legacy:
        raw["line_items"] = json.dumps(
            [
                dict(item="H-35", description="Hinge", quantity=1.5, rate="80.00", unit="ea"),
                dict(item="BOX", description="Packaging", quantity=1, rate="5.005"),
            ]
        )
    path.write_text(json.dumps([raw]))
    saved = path.read_bytes()
    plain = client.get("/pds-purchase-orders").raise_for_status().json()["items"]
    [row] = client.get("/pds-purchase-orders?hub_summary=1").raise_for_status().json()["items"]
    summary = row.pop("hub_summary")
    assert plain == [row] and "hub_summary" not in plain[0]
    assert summary["source"] == "saved" and summary["total"] == "152.50"
    assert summary["subtotal"] == "125.00" and summary["tax"] == "12.50" and summary["shipping"] == "15.00"
    line = summary["lines"][0]
    assert line["label"] == "Hinge" and line["code"] == "H-35" and line["kind"] == "part"
    pdf = client.get("/pds-purchase-orders/sample/document.pdf").raise_for_status().content
    text = pdf_text(pdf)
    for key in ("total", "subtotal", "tax", "shipping"):
        assert dollars(summary[key]) in text
    for line in summary["lines"]:
        assert dollars(line["amount"]) in text
    assert path.read_bytes() == saved


@pytest.mark.parametrize("role", ["tech", "lead", "hybrid"])
def test_tech_cannot_opt_into_prices(docs_api, po_api, role):
    docs_api.headers["role"] = role
    for kind in ("estimate", "invoice"):
        assert (
            docs_api.get(
                "/documents?hub_summary=1&type=" + kind, headers={"x-api-key": "test-office"}
            ).status_code
            == 403
        )
    client, path, _ = po_api
    client.headers["role"] = role
    plain = client.get("/pds-purchase-orders").raise_for_status().json()
    result = client.get("/pds-purchase-orders?hub_summary=1").raise_for_status().json()
    assert result == plain
    assert all(
        k not in json.dumps(result) for k in ("hub_summary", "891", "1859", "rate", "cost", "tax", "total")
    )


@pytest.mark.parametrize(
    "role,account,platform",
    [
        ("office", "tech", "pds"),
        ("tech", "office_admin", "pds"),
        ("office", "office", "sdc"),
        ("office_admin", "office_admin", "doorks"),
        ("admin", "admin", "pds"),
        (None, None, "pds"),
    ],
)
def test_require_authenticated_pds_office(role, account, platform):
    req = SimpleNamespace(
        state=SimpleNamespace(auth_role=role, auth_user={"role": account} if account else None),
        session={"active_platform": platform},
    )
    items = [dict(type="invoice", items=[dict(qty=1, rate=100)], tax_rate=0)]
    assert hub.previews(req, items) == items
    assert hub.previews(req, items, purchases=True) == items


def test_unrelated_and_read_only_fallbacks_preserve_unknown():
    req = SimpleNamespace(
        state=SimpleNamespace(auth_role="office", auth_user={"role": "office"}),
        session={"active_platform": "pds"},
    )
    row = dict(type="invoice", items=[dict(qty=1, rate=200)], tax_rate=0)
    values = [dict(row, type="signoff"), dict(row, platform="sdc"), dict(row, workspace="doorks")]
    assert hub.previews(req, values) == values
    assert hub.document(dict(row, _read_only_pdf_fallback=True))["total"] is None
    assert hub.document(dict(row, invoice_purpose="materials_deposit"))["total"] == "200.00"


@pytest.mark.parametrize(
    "field,value",
    [
        ("qty", False),
        ("qty", ""),
        ("rate", None),
        ("rate", "n/a"),
        ("qty", None),
        ("rate", "nan"),
        ("qty", 1e300),
        ("rate", True),
        ("rate", "inf"),
        ("qty", 0),
    ],
)
def test_bad_inputs_cannot_fabricate_document_totals(field, value):
    raw = dict(qty=1, rate=1e100)
    raw[field] = value
    summary = hub.document(dict(items=[dict(code="CREW", qty=2, rate=235), raw], tax_rate=0))
    assert summary["total"] is None and summary["source"] == "unavailable"
    assert summary["lines"][0]["amount"] == "470.00" and summary["lines"][0]["kind"] == "labor"


@pytest.mark.parametrize("rate", [None, True, "NaN", -1, 101, ""])
def test_invalid_tax_is_unavailable_not_zero(rate):
    assert hub.document(dict(items=[dict(qty=1, rate=0)], tax_rate=rate))["total"] is None


def test_real_zero_remains_visible():
    zero = hub.document(dict(items=[dict(qty=1, rate=0)], tax_rate=7.75))
    assert zero["total"] == "0.00" and zero["lines"][0]["amount"] == "0.00"
    assert hub.purchase_order(dict(total="0.00"))["total"] == "0.00"


@pytest.mark.parametrize(
    "lines",
    ["invalid", "{}", "false", [], None, [None], [{"description": "Hinge", "quantity": 1}], [{"rate": 123}]],
)
def test_partial_legacy_order_does_not_invent_totals(lines):
    summary = hub.purchase_order(dict(line_items=lines))
    assert summary["total"] is summary["tax"] is summary["subtotal"] is summary["shipping"] is None
    assert summary["source"] == "unavailable"


def test_linked_desktop_order_shows_separate_source_and_no_double_count():
    desktop = dict(
        total="42.20", lines=[dict(item="QB", description="Remote", quantity=2, rate=21, amount=42)]
    )
    raw = dict(total=50, line_items=[dict(item="PDS", quantity=2, unit_price=25)], desktop_order=desktop)
    before = deepcopy(raw)
    summary = hub.purchase_order(raw)
    assert before == raw
    assert summary["total"] == "50.00" and summary["desktop_total"] == "42.20"
    assert [x["code"] for x in summary["lines"]] == ["PDS"]
    raw.pop("total")
    qb = hub.purchase_order(raw)
    assert qb["source"] == "quickbooks" and qb["total"] == "42.20" and qb["subtotal"] is None
    assert [x["code"] for x in qb["lines"]] == ["QB"] and qb["lines"][0]["amount"] == "42.00"
    assert hub.purchase_order(dict(raw, desktop_order_missing=True))["total"] is None
    assert hub.purchase_order(dict(raw, quickbooks_revision_changed=True))["total"] is None


@pytest.mark.parametrize("kind", ["invoice", "estimate"])
def test_refresh_uses_current_saved_version_and_never_saves_a_preview(docs_api, kind):
    docs_api.headers["role"] = "office"
    url = "/documents?hub_summary=1&type=" + kind
    payload = dict(
        customer="Test Co", job_id="job1", tax_rate=0, items=[dict(description="Service", qty=1, rate=25)]
    )
    saved = docs_api.post("/documents/" + kind, json=payload).raise_for_status().json()["doc"]
    assert docs_api.get(url).json()["items"][0]["hub_summary"]["total"] == "25.00"
    payload["items"][0]["qty"] = 3
    docs_api.put("/documents/" + saved["filename"], json=payload).raise_for_status()
    updated = docs_api.get(url).raise_for_status().json()["items"][0]
    assert updated["number"] == saved["number"] and updated["hub_summary"]["total"] == "75.00"
    assert "hub_summary" not in docs_api.app.state.documents_store.index_path.read_text()


def test_key_only_and_non_pds_sessions_get_no_preview(docs_api):
    docs_api.headers["role"] = "office_admin"
    payload = dict(customer="Test Co", items=[dict(description="Service", qty=1, rate=25)])
    docs_api.post("/documents/estimate", json=payload).raise_for_status()
    docs_api.headers.pop("role")
    for headers in [{"x-api-key": "test-office"}, {"role": "office_admin", "workspace": "sdc"}]:
        result = docs_api.get("/documents?hub_summary=1", headers=headers)
        assert "hub_summary" not in result.text
