"""Local approval and replay of customer corrections in both office inboxes."""
import json
from types import SimpleNamespace as NS
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.routers import pds_moses_center as moses, workspaces
from app.services import customer_updates, sdc_mail_intake as atlas
from app.services.crm_store import CRMStore
from app.services.pricing_store import PricingStore

OWNER = "owner@sampleco.test"
NEW_ADDRESS = "invoices@sampleco.test"
TERMS = "Please change our payment terms from Net 30 to Net 45."
BILLING = f"Please send all future invoices to {NEW_ADDRESS}."


@pytest.fixture(params=["pds", "sdc"])
def office(request, tmp_path, monkeypatch):
    monkeypatch.setenv("DOORKS_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    platform = request.param
    stores = NS(data_dir=tmp_path, project_root=tmp_path,
                crm_store=CRMStore(tmp_path), pricing_store=PricingStore(tmp_path))
    req = NS(app=NS(state=stores), state=NS(auth_role="office_admin", auth_user=dict(id="reviewer")),
             session=dict(active_platform=platform))
    fields = dict(email=OWNER, invoice_email="ap@sampleco.test",
                  invoice_cc="copies@sampleco.test", payment_terms="Net 30")
    pds = stores.crm_store.create_customer(dict(company_name="Sample Company", **fields))
    sdc = dict(id=uuid4().hex, name="Sample Company", **fields)
    sdc_path = workspaces.location(req, "sdc", "customers")
    workspaces.save(sdc_path, [sdc])
    if platform == "pds":
        customer = pds
        stores.customer_path = stores.crm_store.customers_path
        stores.customers = stores.crm_store.list_customers
        stores.update = lambda changes: stores.crm_store.update_customer(pds["id"], changes)
        stores.duplicate = lambda: stores.crm_store.create_customer(dict(company_name="Duplicate", **fields))
    else:
        customer = sdc
        stores.customer_path = sdc_path
        stores.customers = lambda: workspaces.load(sdc_path)
        stores.update = lambda changes: workspaces.save(sdc_path, [dict(sdc, **changes)])
        stores.duplicate = lambda: workspaces.save(sdc_path, [sdc, dict(sdc, id=uuid4().hex)])

    def receive(body, sender=OWNER):
        ident, source = uuid4().hex, uuid4().hex
        subject = "Re: Invoice #1001"
        if platform == "pds":
            case = dict(id=ident, subject=subject, body=body, sender=sender, state="Review", version=1,
                        kind="Invoice correspondence", channel="Email")
            with moses.database(req) as db:
                db.execute("INSERT INTO cases VALUES (?,?,?)", (ident, source, json.dumps(case)))
        else:
            with atlas.database(req) as db:
                db.execute("""INSERT INTO tickets(id,source,subject,sender,original_sender,body,kind,fields,warnings)
                              VALUES (?,?,?,?,?,?,'Inquiry','{}','[]')""", (ident, source, subject, sender, sender, body))
        return (req, platform, ident)
    yield stores, customer, receive
    if platform == "pds":
        assert workspaces.load(sdc_path) == [sdc]
    else:
        assert stores.crm_store.list_customers() == [pds]


@pytest.mark.parametrize("body,field,value", [
    (TERMS, "payment_terms", "Net 45"), (BILLING, "invoice_email", NEW_ADDRESS)])
def test_review_and_apply_once(office, body, field, value):
    stores, before, receive = office
    message = receive(body)
    pricing = stores.pricing_store.load()
    assert "Net 45" not in pricing["billing_terms"]
    preview = customer_updates.preview(*message)
    assert preview.get("token"), preview
    assert stores.customers() == [before]
    assert stores.pricing_store.load() == pricing
    approval = customer_updates.approve(*message, preview["token"])
    assert approval["applied"] and value in approval["draft"]
    after, = stores.customers()
    assert after[field] == value
    for key in before:
        if key != field:
            assert after[key] == before[key]
    result = stores.pricing_store.load()
    if message[1] == "pds" and field == "payment_terms":
        assert result["billing_terms"].count("Net 45") == 1
        assert result["default_terms"] == pricing["default_terms"]
    else:
        assert result == pricing
    paths = [stores.customer_path, stores.pricing_store.path]
    modified = [p.stat().st_mtime_ns for p in paths]
    replay = customer_updates.approve(*message, preview["token"])
    assert replay["applied"] and replay["draft"] == approval["draft"]
    assert [p.stat().st_mtime_ns for p in paths] == modified
    assert stores.customers() == [after]
    req, platform, ident = message
    with (moses if platform == "pds" else atlas).database(req) as db:
        decisions = db.execute("SELECT message,customer,field,old_value,new_value,actor FROM customer_decisions")
        assert [tuple(row) for row in decisions] == [(ident, before["id"], field, before[field], value, "reviewer")]


@pytest.mark.parametrize("body,field,changed", [
    (TERMS, "payment_terms", "Net 60"), (BILLING, "invoice_email", "other@sampleco.test")])
def test_customer_modified_after_preview(office, body, field, changed):
    stores, _, receive = office
    message = receive(body)
    token = customer_updates.preview(*message)["token"]
    assert token
    stores.update({field: changed})
    with pytest.raises(HTTPException) as exc:
        customer_updates.approve(*message, token)
    assert exc.value.status_code == 409
    assert stores.customers()[0][field] == changed
    assert "Net 45" not in stores.pricing_store.load()["billing_terms"]


@pytest.mark.parametrize("body,sender", [
    (TERMS.replace("Net 30", "Net 15"), OWNER),
    ("Can you confirm if our terms are Net 30 or Net 45?", OWNER),
    (BILLING.replace("sampleco.test", "different.test"), OWNER),
    (BILLING, "unknown@sampleco.test"),
])
def test_unsafe_update_has_no_approval(office, body, sender):
    stores, customer, receive = office
    assert not customer_updates.preview(*receive(body, sender)).get("token")
    assert stores.customers() == [customer]


def test_duplicate_customer_match(office):
    stores, _, receive = office
    stores.duplicate()
    assert not customer_updates.preview(*receive(TERMS)).get("token")


@pytest.mark.parametrize("change,status", [
    ("other_message", 409), ("other_admin", 409), ("office", 403), ("tech", 403), ("wrong_workspace", 403)])
def test_approval_bound_to_admin_message_and_workspace(office, change, status):
    stores, customer, receive = office
    message = receive(BILLING)
    req, platform, _ = message
    token = customer_updates.preview(*message)["token"]
    if change == "other_message":
        message = receive(BILLING)
    elif change == "other_admin":
        req.state.auth_user["id"] = "other-admin"
    elif change == "wrong_workspace":
        req.session["active_platform"] = "pds" if platform == "sdc" else "sdc"
    else:
        req.state.auth_role = change
    with pytest.raises(HTTPException) as exc:
        customer_updates.approve(*message, token)
    assert exc.value.status_code == status
    assert stores.customers() == [customer]


def test_ap_only_sender_can_reopen_confirmation(office):
    stores, customer, receive = office
    message = receive(BILLING, customer["invoice_email"])
    result = customer_updates.approve(*message,customer_updates.preview(*message)["token"])
    assert customer_updates.preview(*message)["draft"]==result["draft"]
    stores.update({"invoice_email":"corrected@sampleco.test"})
    assert not customer_updates.preview(*message).get("draft")


@pytest.mark.parametrize("sender", ["visitor@unrelated.test","shopper@public.test"])
def test_cannot_redirect_to_sender_across_domains(office, sender, monkeypatch):
    monkeypatch.setattr(customer_updates, "PUBLIC_MAIL", {"public.test"})
    stores, customer, receive = office
    stores.update({"email":sender})
    message = receive("Send future invoices to this email.",sender)
    assert not customer_updates.preview(*message).get("token")


@pytest.mark.parametrize("trusted,cover", [(True,""),(True,"Do not make this change."),(False,"")])
def test_trusted_forward_only_without_competing_instructions(office,trusted,cover):
    stores, customer, receive=office
    req,platform,_=receive(TERMS)
    source=uuid4().hex
    item=moses.Input(subject="Fw: Invoice terms",sender="office@office.test",
                     body=f"{cover}\n-----Forwarded Message-----\nFrom: {OWNER}\nTo: office@office.test\nSubject: Invoice terms\n\n{TERMS}")
    if platform=="pds":
        ident=moses.store(req,item,source,auto_route=True,mail={"mail_trust":"office" if trusted else ""})
    else:
        ident=atlas.ingest(req,source,item,[],[],automatic=True if trusted else "direct")
    decision=customer_updates.preview(req,platform,ident)
    assert bool(decision.get("token"))==bool(trusted and not cover),decision
    if trusted and not cover:
        assert decision["forwarded"] and decision["sender"]==OWNER and decision["value"]=="Net 45"
    assert stores.customers()==[customer]
