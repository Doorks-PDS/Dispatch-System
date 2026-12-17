"""PDS finalization to simulated Desktop, with a captured mail transport."""
from concurrent.futures import ThreadPoolExecutor
import json
from types import SimpleNamespace

import pytest

from app.routers import pds_purchase_orders as orders
from app.services import moses_pds_document_email as mail, moses_po_delivery as po_mail
from app.services import pds_desktop_auto as auto, pds_desktop_posting as posting
from app.services import pds_quickbooks_bridge as qb, pds_sent_handoffs as handoff
from test_moses_document_email_format_608 import make_context
from test_pds_desktop_matching_639 import (
    BASE, DAY, accept, begin, catalog, client, close, desktop_status, element, link, ready, response, send,
)
from test_pds_desktop_posting_640 import poll, respond, check_replies
from test_desktop_dependencies_800 import pending_item


def inventory(client, auth, count=1):
    assert client.post(BASE + "/items/read", json={"confirm": True}).is_success
    ticket, _ = begin(client, auth)
    rs = response(send(client, ticket), iteratorRemainingCount="0", statusSeverity="Info")
    for i in range(count):
        element(rs, "ItemNonInventoryRet", {"FullName": ("Other:" if i else "Hardware:") + "Closer",
                                             "ListID": "other" if i else "hardware"})
    element(rs, "ItemSalesTaxRet", {"FullName": "Sales Tax", "ListID": "district", "TaxRate": "7.75"})
    assert accept(client, ticket, rs) == "100"
    close(client, ticket)


def invoice(client, ready, make_context, *, learned=True, role="office_admin", count=1):
    auth, local = ready
    catalog(client, auth)
    link(client, "customers", local["id"])
    inventory(client, auth, count)
    ctx = make_context("invoice", role)
    req = ctx.request
    req.app = client.app
    store = req.app.state.documents_store
    source = store.list_documents()[0]
    source["items"][0]["item"] = "Closer"
    source["service_address"] = "10 Example Way, Sample City, CA 00000"
    store.update_document(source["filename"], source)
    job = req.app.state.calendar_store.list_jobs()[0]
    job.update(customer_id=local["id"], contact_email="site@example.test", status="Complete")
    req.app.state.calendar_store.get_job = lambda _: job
    req.app.state.calendar_store.update_job = lambda _, changes: job.update(changes) or job
    if learned:
        history = dict(state="created", scope=desktop_status(client)["company_scope"], kind="invoice",
                       reference="00021", txn="old", check={"party": "cu1"},
                       ids={"terms": "terms", "taxable_code": "code", "tax_item": "district"},
                       values=dict(lines=[dict(item="Old", taxable=True)], terms="Net 30",
                                   taxable_code="Tax", tax_rate="7.75", site=source["service_address"]))
        qb._save(posting.journal(req), {"version": 1, "items": {"invoice:JS00001": history}})
    return ctx, source["number"]


def test_first_invoice_send_queues_and_checks_receipt(client, ready, make_context):
    ctx, number = invoice(client, ready, make_context)
    req = ctx.request
    key = "invoice:" + number
    proposed = mail.propose(req, "invoice", number)["proposal"]
    assert key not in desktop_status(client)["postings"]
    result = mail.decide(req, proposed["id"], True)
    assert result["sent"] and result["quickbooks"]["state"] == "queued", result
    post = qb._load(posting.journal(req))["items"][key]
    assert post["queue_trigger"] == "accepted_email"
    assert post["values"]["expected_ids"] == {
        "item:Hardware:Closer": "hardware", "terms": "terms", "taxable_code": "code", "tax_item": "district"}
    assert not post.get("reference") and len(ctx.calls) == 1
    ticket, _ = begin(client, ready[0])
    queries = poll(client, ticket)
    assert queries[0].tag == "InvoiceQueryRq"
    assert respond(client, ticket, check_replies(queries)) == "95"
    add, = poll(client, ticket)
    assert add.tag == "InvoiceAddRq"
    assert poll(client, ticket) is None
    rs = response(add, statusSeverity="Info")
    element(rs, "InvoiceRet", dict(TxnDate=DAY, TxnID="new", RefNumber="8956",
                                   CustomerRef={"ListID": "cu1"}, Subtotal="100.00", SalesTaxTotal="7.75"))
    accept(client, ticket, rs)
    close(client, ticket)
    assert client.get("/pds-quickbooks/invoices").json()["invoices"][0]["quickbooks_number"] == "8956"


@pytest.mark.parametrize("scenario", ["office", "internal", "ambiguous", "missing", "terms", "scope", "outage",
                                      "cancelled", "old_labels", "unconfirmed"])
def test_uncertain_or_unauthorized_invoices_never_autoqueue(client, ready, make_context, scenario, monkeypatch):
    ctx, number = invoice(client, ready, make_context, learned=scenario != "terms",
                          role="office" if scenario == "office" else "office_admin",
                          count={"ambiguous": 2, "unconfirmed": 2, "missing": 0}.get(scenario, 1))
    if scenario == "scope":
        monkeypatch.setattr(auto, "active_scope", lambda *args: "a" * 64)
    if scenario == "outage":
        def failed(*args, **kwargs):
            raise OSError("Simulated read failure")
        monkeypatch.setattr(posting, "enqueue", failed)
    req = ctx.request
    if scenario == "cancelled":
        from app.services import moses_email_transport
        captured = moses_email_transport.send_resend_attachment
        def cancel_during_delivery(*args, **kwargs):
            req.app.state.calendar_store.list_jobs()[0].update(status="Cancelled")
            return captured(*args, **kwargs)
        monkeypatch.setattr(moses_email_transport, "send_resend_attachment", cancel_during_delivery)
    if scenario == "old_labels":
        ledger = qb._load(posting.journal(req))
        ledger["items"]["invoice:JS00001"]["ids"].pop("terms")
        qb._save(posting.journal(req), ledger)
    if scenario == "unconfirmed":
        # Before a new catalog read the earlier automatic selection was unique.
        # A second active Closer now exists, so the new invoice needs review.
        ledger = qb._load(posting.journal(req))
        ledger["items"]["invoice:JS00002"] = dict(kind="invoice", number="JS00002", id="pending",
            state="queued", message="Waiting", queue_trigger="office", scope=desktop_status(client)["company_scope"],
            values=dict(lines=[dict(item="Hardware:Closer", code="Closer")],
                        expected_ids={"item:Hardware:Closer": "hardware"}))
        qb._save(posting.journal(req), ledger)
    options = dict(to=["office@prioritydoors.com"]) if scenario == "internal" else None
    proposed = mail.propose(req, "invoice", number, options)["proposal"]
    result = mail.decide(req, proposed["id"], True)
    assert result["sent"] and len(ctx.calls) == 1
    if scenario not in ("office", "internal"):
        assert result["quickbooks"]["state"] == "needs_review", result
    req.state.auth_role = "office_admin"
    handoff.reconcile(req)
    assert "invoice:" + number not in desktop_status(client)["postings"]


def supplier(client, ready, tmp_path):
    auth, _ = ready
    catalog(client, auth)
    link(client, "suppliers", "s1")
    inventory(client, auth)
    req = SimpleNamespace(app=client.app, session={"active_platform": "pds"},
        state=SimpleNamespace(auth_role="office_admin", auth_user=dict(id="office", role="office_admin",
                               name="Sender", email="sender@example.test")))
    path = tmp_path / "pds_purchase_orders/records.json"
    job = client.app.state.calendar_store.list_jobs()[0]
    calendar = tmp_path / "jobs.json"
    calendar.write_text(json.dumps({"jobs": [job]}))
    client.app.state.calendar_store.path = calendar
    source, = json.loads(path.read_text())
    source.update(status="Draft")
    path.write_text(json.dumps([source]))
    return req, source


@pytest.mark.parametrize("scenario", ["order", "save", "mail", "confirm_then_mail", "cancelled", "draft", "edit",
                                      "moses_order", "moses_replay", "confirm_edit_mail"])
def test_only_first_po_finalization_queues(client, ready, tmp_path, monkeypatch, scenario):
    req, source = supplier(client, ready, tmp_path)
    if scenario in ("mail", "confirm_then_mail", "confirm_edit_mail"):
        for key, value in {"MOSES_PO_SEND_ENABLED": "true", "MOSES_EMAIL_PROVIDER": "resend",
            "RESEND_API_KEY": "re_offline_test", "MOSES_DOCUMENTS_FROM": "office@example.test",
            "MOSES_PURCHASING_REPLY_TO": "purchasing@example.test"}.items():
            monkeypatch.setenv(key, value)
        monkeypatch.setattr(po_mail, "_transmit", lambda *_: "mock-only")
        if scenario.startswith("confirm_"):
            row = client.get("/pds-quickbooks/purchase-orders").json()["purchase_orders"][0]
            body = dict(company_scope=desktop_status(client)["company_scope"], fingerprint=row["fingerprint"])
            prepared = client.post("/pds-quickbooks/prepare-batch", json=dict(confirm=True,
                company_scope=body["company_scope"], documents=[dict(kind="supplier_po", number=row["number"],
                    without_email=True, fingerprint=row["fingerprint"])]))
            assert prepared.json()["documents"][0]["result"] == "Prepared"
            url = BASE + "/posting/supplier_po/" + row["number"]
            assert client.post(url + "/queue-ready", json=body).json()["state"] == "queued"
            original = desktop_status(client)["postings"]["supplier_po:" + row["number"]]["id"]
            if scenario == "confirm_edit_mail":
                source.update(notes="Different instructions")
                (tmp_path / "pds_purchase_orders/records.json").write_text(json.dumps([source]))
        prop = po_mail.propose(req, "pds", "po1")["proposal"]
        result = po_mail.decide(req, "pds", prop["id"], True)
        assert result["sent"]
    elif scenario == "order":
        source.update(status="Ordered")
        result = orders.create_order(orders.POInput(data=source), req)
    elif scenario.startswith("moses_"):
        source.update(status="Ordered")
        (tmp_path / "pds_purchase_orders/records.json").write_text(json.dumps([source]))
        result = orders._order_response(req, dict(source, moses_replayed=scenario == "moses_replay"),
                                        desktop_status(client)["company_scope"])
    else:
        if scenario == "edit":
            source.update(status="Ordered")
            (tmp_path / "pds_purchase_orders/records.json").write_text(json.dumps([source]))
        state = {"draft": "Draft", "cancelled": "Cancelled"}.get(scenario, "Ordered")
        result = orders.update_order("po1", orders.POInput(data={"status": state}), req)
    if scenario in ("edit", "cancelled", "draft", "moses_replay"):
        assert not desktop_status(client)["postings"]
        return
    if scenario == "confirm_edit_mail":
        assert result["quickbooks"]["state"] == "needs_review"
        ticket, _ = begin(client, ready[0])
        assert not poll(client, ticket)
        assert desktop_status(client)["postings"]["supplier_po:" + row["number"]]["state"] == "blocked"
        return
    assert result["quickbooks"]["state"] == "queued", result
    key = "supplier_po:" + result["quickbooks"]["number"]
    assert list(desktop_status(client)["postings"]) == [key]
    assert not any(row.get("quickbooks") for row in json.loads((tmp_path/"pds_purchase_orders/records.json").read_text()))
    if scenario == "confirm_then_mail":
        assert desktop_status(client)["postings"][key]["id"] == original
        ticket, _ = begin(client, ready[0])
        queries = poll(client, ticket)
        assert queries[0].tag == "PurchaseOrderQueryRq"
        assert respond(client, ticket, check_replies(queries)) == "95"
        assert poll(client, ticket)[0].tag == "PurchaseOrderAddRq"


def test_versioned_queue_behind_one_pending_item_is_idempotent_and_cannot_reopen_cancel(client, ready):
    auth, number, url, _ = pending_item(client, ready, "supplier_po")
    review = client.get(url).json()
    body = {"company_scope": review["company_scope"], "fingerprint": review["document_version"]}
    def submit(**overrides):
        return client.post(url + "/queue-ready", json=body | overrides).json()
    for headers in ({"office-role": "office"}, {"office-role": "tech"}, {"workspace": "sdc"}):
        assert client.post(url + "/queue-ready", json=body, headers=headers).status_code == 403
    assert submit(company_scope="0" * 64)["state"] == submit(fingerprint="0" * 64)["state"] == "needs_review"
    assert not desktop_status(client)["postings"]
    with ThreadPoolExecutor(max_workers=3) as pool:
        responses = list(pool.map(lambda _: submit(), range(4)))
    assert all(r["state"] == "queued" and r["waiting_items"] == ["New Fixture"] for r in responses), responses
    key = "supplier_po:" + number
    post = desktop_status(client)["postings"][key]
    assert client.post(url + "/cancel", json={"check_id": post["id"]}).is_success
    assert submit()["state"] == "needs_review"
    assert desktop_status(client)["postings"][key]["state"] == "cancelled"


def test_changed_line_selection_between_preflight_and_add_blocks_the_order(client, ready, tmp_path):
    from app.services.pds_desktop_directory import connection
    req, source = supplier(client, ready, tmp_path)
    result = orders.update_order("po1", orders.POInput(data={"status": "Ordered"}), req)
    assert result["quickbooks"]["state"] == "queued"
    scope = desktop_status(client)["company_scope"]
    ticket, _ = begin(client, ready[0])
    assert respond(client, ticket, check_replies(poll(client, ticket))) == "95"
    with connection(req) as db:
        db.execute("INSERT INTO desktop_charge_matches VALUES (?,?,?,?,?)",
                   (scope, "code:closer", "different", "editor", "today"))
    assert not poll(client, ticket)
    close(client, ticket)
    assert desktop_status(client)["postings"]["supplier_po:" + source["po_number"]]["state"] == "blocked"


def test_document_waits_for_verified_item_before_first_add(client, ready):
    from test_office_revision_692 import checks
    auth, number, url, _ = pending_item(client, ready, "supplier_po")
    review = client.get(url).json()
    body = {"company_scope": review["company_scope"], "fingerprint": review["document_version"]}
    result = client.post(url + "/queue-ready", json=body).json()
    assert result["waiting_items"] == ["New Fixture"]
    ticket, _ = begin(client, auth)
    assert respond(client, ticket, checks(poll(client, ticket))) == "80"
    add, = poll(client, ticket)
    assert add.tag == "ItemNonInventoryAddRq"
    rs = response(add, statusSeverity="Info")
    element(rs, "ItemNonInventoryRet", dict(Name="New Fixture", ListID="hardware", IsActive="true"))
    assert accept(client, ticket, rs) == "90"
    assert respond(client, ticket, check_replies(poll(client, ticket))) == "95"
    order, = poll(client, ticket)
    assert order.findtext("PurchaseOrderAdd/PurchaseOrderLineAdd/ItemRef/ListID") == "hardware"
    assert poll(client, ticket) is None
