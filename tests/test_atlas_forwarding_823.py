"""Synthetic sender approvals, held receipts, duplicate costs and aggregate evidence."""

import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from app.services import atlas_forwarders, mail_finance
from test_atlas_receipts_822 import (
    BILL,
    FORWARD,
    RECEIPT,
    SENDER,
    SUBJECT,
    SUMMARY,
    ads,
    atlas,
    incoming,
    old,
    records,
)
from test_pds_conversation_615 import ctx as ctx
from test_sdc_atlas_inbox_772 import req as req

ADDRESS = "forward@example.test"
SENDER_COPY = "Bookkeeper <" + ADDRESS + ">"
META_ADDRESS = "ads-noreply@support.facebookmail.com"
TRANSACTION = "887733332211-443322109000"
ENV = "SDC_ATLAS_RECEIPT_FORWARDERS"


def copy(index):
    return FORWARD + SUMMARY.replace(TRANSACTION, str(887733330000 + index) + "-443322109000")


def previously_held(req, index, reason, verified=False):
    body = copy(index)
    ident = old(req, sender=SENDER_COPY, body=body, version=1)
    fields = ads.read("Fwd: " + SUBJECT, body, SENDER_COPY)
    fields.update(amount="", date="", auto_reason=reason)
    if verified:
        fields["meta_forward_verified"] = True
    with atlas.database(req) as db:
        db.execute("UPDATE tickets SET fields=?,kind='Expense receipt' WHERE id=?", (json.dumps(fields), ident))
    return ident


def retry(req):
    mail_finance.process(req, "sdc", None, recover_meta=True)


def audit(req):
    counts = ads.diagnostics(req.app.state.data_dir, app=req.app)
    assert all(type(v) is int for v in counts.values())
    return counts


def test_ten_forwarded_receipts_reverify_only_unproven_copies(req, monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    vendors = (
        "Meta for Business",
        SENDER,
        META_ADDRESS,
        "From: " + SENDER,
        ADDRESS,
        SENDER_COPY,
        "Bookkeeper",
        "",
    )
    for i, label in enumerate(vendors):
        old(req, sender=SENDER_COPY, body=copy(i), vendor=label)
    flagged = [previously_held(req, i, reason) for i, reason in enumerate(sorted(ads.RETRY_REASONS)[:2], 8)]
    retry(req)
    assert not records(req)
    before = audit(req)
    assert before["verified_forwards"] == 8 and before["unique_authenticated_forwarders"] == 1
    assert before["unique_untrusted_forwarders"] == 1 and before["approval_eligible"] == 0
    monkeypatch.setenv(ENV, ADDRESS.upper())
    assert audit(req)["approval_eligible"] == 8
    retry(req)
    assert len(records(req)) == 8
    assert audit(req)["review"] == 2
    with atlas.database(req) as db:
        for ident in flagged:
            assert atlas.ticket(db, ident)["state"] == "Review"
            db.execute(
                "UPDATE tickets SET fields=json_set(fields,'$.meta_forward_verified',json('true')) WHERE id=?",
                (ident,),
            )
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(lambda _: retry(req), range(3)))
    after = audit(req)
    assert after["review"] == after["duplicate_flags"] == after["unique_untrusted_forwarders"] == 0
    assert after["created_expenses"] == after["distinct_expenses"] == after["unique_transactions"] == 10
    assert after["retry_created"] == len(records(req)) == 10
    assert all(row["authorization_status"] == "Pending Authorization" for row in records(req))
    with atlas.database(req) as db:
        assert all(not atlas.ticket(db, ident)["fields"].get("auto_reason") for ident in flagged)


@pytest.mark.parametrize("reason", sorted(ads.RETRY_REASONS))
def test_held_v1_reverified_and_retry_does_not_duplicate(req, monkeypatch, reason):
    monkeypatch.setenv(ENV, ADDRESS)
    previously_held(req, 10, reason, verified=True)
    previously_held(req, 10, reason, verified=True)
    retry(req)
    retry(req)
    totals = audit(req)
    assert len(records(req)) == totals["distinct_expenses"] == totals["unique_transactions"] == 1
    assert totals["retry_created"] == totals["retry_linked"] == totals["duplicate_transactions"] == 1


@pytest.mark.parametrize("subject", ["FW: " + SUBJECT, SUBJECT])
def test_unknown_authenticated_sender_office_approval(req, monkeypatch, subject):
    monkeypatch.delenv(ENV, raising=False)
    hold = incoming(req, monkeypatch, copy(2), sender=SENDER_COPY, subject=subject)
    assert hold["state"] == "Review" and hold["fields"]["meta_forward_verified"] is True
    assert hold["version"] == 1 and not records(req)
    with atlas.database(req) as db:
        assert atlas_forwarders.option(req, db, hold["id"]) == {"trust_forwarder": ADDRESS}
    atlas_forwarders.decide(req, hold["id"], SimpleNamespace(sender=ADDRESS, version=1), True)
    assert len(records(req)) == 1
    again = incoming(req, monkeypatch, copy(3), sender=SENDER_COPY, subject=subject)
    assert again["state"] == "Filed" and len(records(req)) == 2


@pytest.mark.parametrize(
    "auth,extra",
    [("fail", ""), (None, ""), ("pass", "Payment failed"), ("pass", "Customer: PDS"), ("pass", "Hold this")],
)
def test_no_verification_from_display_headers_or_unclear_copy(req, monkeypatch, auth, extra):
    hold = incoming(
        req, monkeypatch, copy(2) + "\n" + extra, sender=SENDER_COPY, subject="FW: " + SUBJECT, auth=auth
    )
    assert hold["state"] == "Review" and not hold["fields"].get("meta_forward_verified")
    monkeypatch.setenv(ENV, ADDRESS)
    retry(req)
    assert not records(req)


@pytest.mark.parametrize("document,book", [(RECEIPT, "expenses"), (BILL, "bills")])
def test_ordinary_approved_receipts_and_bills(req, monkeypatch, document, book):
    monkeypatch.setenv(ENV, ADDRESS)
    row = incoming(
        req,
        monkeypatch,
        "From: Shop <sales@example.test>\nSubject: Document\n\n" + document,
        subject="Fwd: Document",
        sender=SENDER_COPY,
    )
    assert row["state"] == "Filed", row
    assert row["fields"]["auto_filing"]["collection"] == book
    assert row["fields"]["direct_delivery"] is True
    assert not row["fields"].get("atlas_forward")


@pytest.mark.parametrize(
    "field,value",
    [
        ("payment_method", "Visa ••4477"),
        ("reference", "T4333"),
        ("vendor", "Other Shop"),
        ("date", "2026-10-10"),
        ("amount", "24.95"),
        ("auto_reason", "Ask office to check"),
        ("notes", "Office edited"),
    ],
)
def test_preexisting_conflicts_do_not_retry(req, monkeypatch, field, value):
    monkeypatch.setenv(ENV, ADDRESS)
    hold = previously_held(req, 22, ads.FORWARD_REASON, verified=True)
    with atlas.database(req) as db:
        data = atlas.ticket(db, hold)["fields"]
        data[field] = value
        db.execute("UPDATE tickets SET fields=? WHERE id=?", (json.dumps(data), hold))
    retry(req)
    assert not records(req)


@pytest.mark.parametrize(
    "extra", [("87654321", "65432987"), ("25.00", "24.00"), ("MasterCard · 1234", "Visa · 8252")]
)
def test_conflicting_same_transaction_never_double_books(req, monkeypatch, extra):
    monkeypatch.setenv(ENV, ADDRESS)
    old(req, sender=SENDER_COPY, body=copy(2))
    conflicting = old(req, sender=SENDER_COPY, body=copy(2).replace(*extra))
    if extra[0] == "87654321":
        with atlas.database(req) as db:
            db.execute(
                "UPDATE tickets SET subject=? WHERE id=?", ("FW: " + SUBJECT.replace(*extra), conflicting)
            )
    retry(req)
    assert not records(req)
    totals = audit(req)
    assert totals["retry_held"] == totals["duplicate_flags"] == 2
    assert totals["conflicting_accounts"] == int(extra[0] == "87654321")
    assert totals["duplicate_transactions"] == totals["unique_transactions"] == 1


def test_approved_sender_preview_requires_original_mailbox(req, monkeypatch):
    ident = old(req, sender=SENDER_COPY, body=copy(2))
    spoof = old(
        req, sender=SENDER_COPY, body=copy(3).replace("support.facebookmail.com", "outside.example.test")
    )
    monkeypatch.setenv(ENV, ADDRESS)
    with atlas.database(req) as db:
        assert not ads.suggestions(db, ident)
        assert ads.suggestions(db, ident, app=req.app)[ident]["meta_transaction"]
        assert not ads.suggestions(db, spoof, app=req.app)
    assert not records(req)
