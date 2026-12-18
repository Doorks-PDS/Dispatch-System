"""Document review against real temporary office directories, indexes and inboxes."""
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException, Response

from app.routers import pds_moses_center as moses, platform_layout as routes, workspaces
from app.services import document_requests as review, sdc_mail_intake as atlas
from app.services.documents_store import DocumentsStore
from test_customer_updates_805 import OWNER, office


PO_CHANGE = "Please include PO #A-201 on this invoice."
NEW_BILLING = "109 Demo Lane, Sample Town, CA 91234"
WRONG = "different@other-client.test"


@pytest.fixture
def desk(office):
    stores, customer, receive = office
    req, platform, ident = receive(PO_CHANGE)
    pds = platform == "pds"
    number = "JS10004" if pds else "INV-10004"
    key = number+".pdf" if pds else uuid4().hex
    record = dict(customer="Sample Company", customer_id=customer["id"], status="Sent",
                  po_number="A-200", updated_at="2026-12-05T18:15:00Z", platform=platform,
                  amount="215.40", service_address="70 Example Way, Sample Town, CA 91234")
    if pds:
        record.update(filename=key, number=number, type="invoice", ship_to="Prior bill-to")
        store = stores.documents_store = DocumentsStore(stores.data_dir)
        index = store.index_path

        def save(*docs):
            store._save(dict(store._load(), items=list(docs)))
    else:
        record.update(id=key, document_number=number, document_type="invoice", address="Prior bill-to")
        index = workspaces.location(req, platform, "estimates_invoices")

        def save(*docs):
            workspaces.save(index, list(docs))

    def message(**changes):
        if pds:
            with moses.database(req) as db:
                row = json.loads(db.execute("SELECT data FROM cases WHERE id=?", (ident,)).fetchone()[0])
                row.update(changes)
                db.execute("UPDATE cases SET data=? WHERE id=?", (json.dumps(row), ident))
        else:
            with atlas.database(req) as db:
                for field, value in changes.items():
                    if field == "inbox_folder":
                        db.execute("INSERT OR REPLACE INTO inbox_folders VALUES (?,?)", (ident, value))
                    elif field == "reply":
                        db.execute("INSERT OR REPLACE INTO replies VALUES (?,?)", (ident, json.dumps(value)))
                    else:
                        assert field in {"sender","original_sender","subject","body","kind","state","fields"}
                        if field == "fields":
                            value = json.dumps(value)
                        db.execute(f"UPDATE tickets SET {field}=? WHERE id=?", (value, ident))

    def directory(*rows):
        if pds:
            stores.crm_store._save_items(stores.customer_path, list(rows))
        else:
            workspaces.save(stores.customer_path, list(rows))

    save(record)
    message(subject="Re: Invoice "+number)
    return SimpleNamespace(req=req, ident=ident, platform=platform, pds=pds, key=key, number=number,
                           stores=stores, customer=customer, record=record, index=index, message=message,
                           save=save, directory=directory, case=lambda:review.from_case(req,platform,ident))


def payload(desk, **changes):
    data = dict(ident=desk.ident, stamp=review.digest(desk.record))
    data.update(changes)
    return routes.DocumentReview(**data)


def denied(desk):
    proposal = desk.case()
    assert not proposal.get("record") and not proposal.get("stamp"), proposal
    with pytest.raises(HTTPException) as conflict:
        review.open_review(desk.req, desk.platform, payload(desk))
    assert conflict.value.status_code == 409


@pytest.mark.parametrize("field", ["po_number", "billing_address", "lines"])
def test_review_resolves_the_saved_copy_without_mutation(desk, field):
    if field == "billing_address":
        desk.message(body="Please change the billing address to "+NEW_BILLING+".")
    if field == "lines":
        number = "RE10024" if desk.pds else "EST-10024"
        if desk.pds:
            desk.key = number+".pdf"
            desk.record.update(filename=desk.key, number=number, type="estimate")
        else:
            desk.record.update(document_number=number, document_type="estimate")
        desk.save(desk.record)
        desk.message(subject="Re: Estimate "+number,body="Please double the quantity of passage locks on this estimate.",
                     kind="Estimate correspondence" if desk.pds else "Inquiry")
    files = (desk.index, desk.stores.customer_path)
    before = [path.read_bytes() for path in files]
    response = Response()
    change = routes.customer_review(desk.platform, desk.ident, desk.req, response)["document"]
    assert "no-store" in response.headers["Cache-Control"]
    assert change == desk.case() and not change["reason"] and change["record"] == desk.key
    assert change["field"] == field and change["stamp"] == review.digest(desk.record)
    if field == "billing_address":
        assert change["current"] == "Prior bill-to" and change["value"] == NEW_BILLING
    if field == "po_number":
        assert change["current"] == "A-200" and change["value"] == "A-201"
    response = Response()
    result = routes.review_document_change(desk.platform, payload(desk), desk.req, response)
    assert "no-store" in response.headers["Cache-Control"]
    assert result["change"] == change
    assert result["doc"]["customer_id"] == desk.customer["id"]
    assert result["doc"]["service_address"] == desk.record["service_address"]
    assert result["doc"]["po_number"] == "A-200"
    assert [path.read_bytes() for path in files] == before


def test_direct_admin_command_uses_the_same_document_revision(desk):
    request = payload(desk,ident="",command=f"Invoice {desk.number} {PO_CHANGE}")
    assert review.open_review(desk.req,desk.platform,request)["change"]["record"] == desk.key
    for ident,command in [(desk.ident,request.command), ("","")]:
        with pytest.raises(HTTPException) as err:
            review.open_review(desk.req,desk.platform,payload(desk,ident=ident,command=command))
        assert err.value.status_code == 422
    desk.save(dict(desk.record,po_number="A-202"))
    with pytest.raises(HTTPException) as conflict:
        review.open_review(desk.req,desk.platform,request)
    assert conflict.value.status_code == 409


@pytest.mark.parametrize("issue", ["stranger", "sender-list", "ambiguous", "different-payer", "missing-customer",
                                   "deleted", "inactive", "archived", "original-sender", "wrong-workspace"])
def test_customer_must_match_one_current_sender_and_document(desk, issue):
    if issue == "stranger":
        desk.message(sender=WRONG,original_sender=WRONG)
    elif issue == "sender-list":
        desk.message(sender=OWNER+", "+WRONG,original_sender=OWNER+", "+WRONG)
    elif issue == "ambiguous":
        desk.stores.duplicate()
    elif issue == "different-payer":
        other = dict(desk.customer,id=uuid4().hex,company_name="Different",name="Different",email=WRONG)
        desk.directory(desk.customer,other)
        desk.save(dict(desk.record,customer_id=other["id"],customer="Different"))
    elif issue == "missing-customer":
        desk.directory()
    elif issue == "deleted":
        desk.directory(dict(desk.customer,deleted_at="2026-12-03T11:42:15Z"))
    elif issue == "inactive":
        desk.directory(dict(desk.customer,status="Inactive"))
    elif issue == "archived":
        desk.directory(dict(desk.customer,archived=True))
    elif issue == "original-sender":
        desk.message(original_sender=WRONG)
    else:
        desk.save(dict(desk.record,platform="sdc" if desk.pds else "pds"))
    denied(desk)


def test_unique_name_fallback_and_duplicate_names(desk):
    doc = dict(desk.record,customer_id="",customer=" SAMPLE COMPANY ")
    desk.save(doc)
    assert desk.case()["record"] == desk.key
    desk.directory(desk.customer,dict(desk.customer,id=uuid4().hex,email=WRONG))
    assert not desk.case().get("record")


def test_contact_match_and_changed_directory(desk):
    if desk.pds:
        crm=desk.stores.crm_store
        contact=crm.create_contact(dict(name="Test Accountant",customer_id=desk.customer["id"],email="desk@sampleco.test"))
        desk.message(sender="Test Accountant <desk@sampleco.test>")
        assert desk.case()["record"] == desk.key
        crm._save_items(crm.contacts_path,[dict(contact,archived_at="2026-12-07")])
    else:
        desk.message(sender="ap@sampleco.test",original_sender="ap@sampleco.test")
        assert desk.case()["record"] == desk.key
        desk.directory(dict(desk.customer,invoice_email="new-ap@sampleco.test"))
    denied(desk)


@pytest.mark.parametrize("lock", [
    {"status":"Paid"}, {"status":"Converted"}, {"status":"Voided"}, {"status":"Accepted"},
    {"paid":"0.01"}, {"approved":True}, {"signature_data":"fixture-signature"}, {"signed_at":"2026-12-07"},
    {"archived":True}, {"deleted_at":"2026-12-07"}, {"invoice_purpose":"materials_deposit"},
    {"quickbooks_verified":True}, {"quickbooks_txn_id":"test-txn"}])
def test_locked_documents_never_offer_an_editor(desk, lock):
    desk.record.update(lock)
    desk.save(desk.record)
    denied(desk)


@pytest.mark.parametrize("changed", ["amount", "removed", "duplicate", "edited-case", "wrong-stamp", "reassigned"])
def test_recheck_document_and_case_on_open(desk, changed):
    change=desk.case()
    request=payload(desk,stamp=change["stamp"])
    if changed=="amount":
        # Even if the timestamp stayed the same an office correction invalidates the preview.
        desk.save(dict(desk.record,amount="211.40"))
    elif changed=="removed":
        desk.save()
    elif changed=="duplicate":
        desk.save(desk.record,dict(desk.record,filename="another.pdf",id=uuid4().hex))
    elif changed=="edited-case":
        desk.message(state="Reviewed")
    elif changed=="wrong-stamp":
        request=payload(desk,stamp="0"*64)
    else:
        desk.directory(dict(desk.customer,email=WRONG))
    with pytest.raises(HTTPException) as conflict:
        review.open_review(desk.req,desk.platform,request)
    assert conflict.value.status_code == 409


def test_only_office_verified_forwards_can_match(desk):
    desk.message(subject="Fwd: Invoice "+desk.number,sender="office@review.test",original_sender=OWNER,
                 body=f"---------- Forwarded message ----------\nFrom: {OWNER}\nSubject: Invoice {desk.number}\n\n{PO_CHANGE}")
    denied(desk)
    desk.message(**({"mail_trust":"office"} if desk.pds else {"fields":{"office_forward":True}}))
    assert desk.case()["record"] == desk.key


@pytest.mark.parametrize("state", ["Spam", "Trash", "Reviewed", "example", "promotion", "other-kind"])
def test_excluded_inbox_items(desk, state):
    if state=="other-kind":
        desk.message(kind="Supplier bill")
    elif state in {"example","promotion"}:
        flags={"reply_example":True} if state=="example" else {"mail_signal":"promotion"}
        desk.message(**(flags if desk.pds else {"fields":flags}))
    else:
        desk.message(inbox_folder=state)
    denied(desk)


@pytest.mark.parametrize("state", ["wrong-workspace", "signed-out", "tech", "office", "missing-id", "role-downgraded"])
def test_admin_permissions_rechecked_at_each_route(desk, state):
    if state=="wrong-workspace":
        desk.req.session["active_platform"]="sdc" if desk.pds else "pds"
    elif state=="signed-out":
        desk.req.state.auth_user=None
    elif state=="missing-id":
        desk.req.state.auth_user={"name":"Admin"}
    elif state=="role-downgraded":
        desk.req.state.auth_user["role"]="tech"
    else:
        desk.req.state.auth_role=state
    for route in (lambda:routes.customer_review(desk.platform,desk.ident,desk.req,Response()),
                  lambda:routes.review_document_change(desk.platform,payload(desk),desk.req,Response())):
        with pytest.raises(HTTPException) as denied_request:
            route()
        assert denied_request.value.status_code == 403


def test_resolve_requires_a_unique_document_and_customer(desk):
    info = dict(kind="invoice", field="po_number", number=desk.number, value="A-201", reason="", instruction=PO_CHANGE)

    def resolve(sender, **changes):
        return review.resolve(desk.req, desk.platform, dict(info, **changes), sender)

    matched = resolve("Accounts <AP@sampleco.test>")
    assert matched["record"] == desk.key
    assert matched["current"] == "A-200" and matched["stamp"] == review.digest(desk.record)
    for held in (resolve(""), resolve(WRONG), resolve(OWNER, number=""), resolve(OWNER, number="JS99999"),
                 resolve(OWNER, reason="Conflicting PO numbers"), resolve(OWNER, kind="estimate", field="lines")):
        assert held["reason"]
        assert not {"record", "customer", "current", "stamp"}.intersection(held)


def test_last_read_detects_an_office_edit_between_resolution_and_open(desk, monkeypatch):
    real = review.from_case

    def edit_after_matching(*args):
        result = real(*args)
        assert result["record"] == desk.key
        desk.save(dict(desk.record,po_number="A-203"))
        return result

    monkeypatch.setattr(review,"from_case",edit_after_matching)
    with pytest.raises(HTTPException) as err:
        review.open_review(desk.req, desk.platform, payload(desk))
    assert err.value.status_code == 409


def test_excluded_sources_and_replies_in_flight(desk):
    if desk.pds:
        desk.message(moses_cc=True)
        denied(desk)
        desk.message(moses_cc=False, channel="Phone")
        denied(desk)
        desk.message(channel="Email")
        with moses.database(desk.req) as db:
            db.execute("UPDATE cases SET source=? WHERE id=?", ("manual-"+uuid4().hex,desk.ident))
        denied(desk)
    else:
        for status in ("Accepted","Sending","Check delivery"):
            desk.message(reply=dict(status=status))
            denied(desk)
