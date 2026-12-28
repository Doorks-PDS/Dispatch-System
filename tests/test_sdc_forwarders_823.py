"""Exercise sender onboarding and verified Atlas rechecks without contacting a mailbox."""

import json
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException
import pytest

from app.services import atlas_forwarders as trust, mail_finance
from test_atlas_receipts_822 import (
    old,
    FORWARD,
    SUMMARY,
    SUBJECT,
    SENDER,
    records,
    incoming,
    atlas,
    center,
    routes,
    ads,
)
from test_pds_conversation_615 import ctx as ctx
from test_sdc_atlas_inbox_772 import req as req


KEY = "SDC_ATLAS_RECEIPT_FORWARDERS"
OWNER = "office823@example.test"
LABEL = "Billing Owner <" + OWNER + ">"
TEXT = FORWARD + SUMMARY


def marker(req, idx=0):
    ident = uuid4().hex
    ref = "8181" + str(idx) + "993"
    fields = dict(
        meta_ad_receipt=True,
        meta_transaction=True,
        vendor=ads.VENDOR,
        reference=ref + "2211-443322109000",
        payment_method="Mastercard ••1234",
        date="",
        amount="",
        auto_reason="Check the paid USD amount on the Meta receipt. A budget or billing threshold is insufficient.",
    )
    raw = TEXT.replace("88773333", ref)
    source = str(uuid4())
    with atlas.database(req) as db:
        db.execute(
            """INSERT INTO tickets (id,source,received,subject,sender,original_sender,body,
            kind,fields,warnings) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (
                ident,
                source,
                "2026-12-25",
                "FW: " + SUBJECT,
                LABEL,
                SENDER,
                raw,
                "Expense receipt",
                json.dumps(fields),
                "[]",
            ),
        )
    return ident, dict(
        id=source,
        subject="FW: " + SUBJECT,
        text=raw,
        authentication={"dmarc": "pass"},
        received_for=[atlas.receiving_address()],
        **{"from": LABEL},
    )


def decision(row, **changes):
    return routes.ForwarderDecision(**dict(dict(version=row["version"], sender=OWNER), **changes))


def test_ten_historical_receipts_include_two_missing_provider_verdicts(req, monkeypatch):
    monkeypatch.setenv(KEY, "Other@example.test, " + OWNER.upper())
    old_ids = [old(req, body=TEXT.replace("88773333", "1883333" + str(i)), sender=LABEL) for i in range(8)]
    meta = [marker(req, i) for i in range(2)]
    sources = {m["id"]: m for _, m in meta}
    calls = []

    def received(ident):
        calls.append(ident)
        return sources[ident]

    monkeypatch.setattr(center, "provider", received)
    actor = SimpleNamespace(app=req.app, state=SimpleNamespace())
    mail_finance.process(actor, "sdc", None, recover_meta=True)
    assert len(records(req)) == 8
    assert trust.verify_previous(req.app)["verified"] == 2
    mail_finance.process(actor, "sdc", None, recover_meta=True)
    assert len(records(req)) == 10
    assert trust.verify_previous(req.app)["eligible"] == 0
    assert sorted(calls) == sorted(sources)
    assert all(routes.mail_ticket(req, i)["state"] == "Filed" for i in old_ids + [r[0] for r in meta])
    assert ads.diagnostics(req.app.state.data_dir, app=req.app)["expenses"] == 10


@pytest.mark.parametrize(
    "sender",
    [
        OWNER + "x",
        "another@example.test",
        "a@bad.test, " + OWNER,
        "B <" + OWNER + ">;other@example.test",
        "Billing <fake@elsewhere.test>",
        OWNER + "\n",
        OWNER + ".co",
    ],
)
def test_sender_exact_only(req, monkeypatch, sender):
    monkeypatch.setenv(KEY, OWNER)
    assert not trust.trusted(None, LABEL)
    assert trust.trusted(req.app, LABEL)
    assert not trust.trusted(req.app, sender)


@pytest.mark.parametrize(
    "bad",
    ["auth", "missing", "attachment", "from", "id", "subject", "text", "to", "provider", "changed", "html"],
)
def test_original_provider_copy_must_agree_with_untouched_source(req, monkeypatch, bad):
    monkeypatch.setenv(KEY, OWNER)
    ident, original = marker(req)

    def provider(key):
        assert key == original["id"]
        if bad == "provider":
            raise HTTPException(503)
        if bad == "changed":
            with atlas.database(req) as db:
                db.execute("UPDATE tickets SET reviewed_by='office' WHERE id=?", (ident,))
        changes = dict(
            auth=dict(authentication={"dmarc": "fail"}),
            missing=dict(authentication=None),
            attachment=dict(attachments=[{}]),
            to=dict(received_for=["different@example.test"]),
            id=dict(id=str(uuid4())),
            text=dict(text=original["text"] + "Hold"),
            subject=dict(subject="Mismatch"),
            html=dict(html="<div>Amount billed: $125.00 USD</div>"),
        )
        return {**original, **changes.get(bad, {"from": "other@example.test"} if bad == "from" else {})}

    monkeypatch.setattr(center, "provider", provider)
    assert not trust.verify_previous(req.app)["verified"]
    assert not records(req)
    assert not routes.mail_ticket(req, ident)["fields"].get("meta_forward_verified")


def test_approve_verified_unknown_and_revoke(req, monkeypatch):
    monkeypatch.delenv(KEY, raising=False)
    row = incoming(req, monkeypatch, TEXT, sender=LABEL, subject="Fwd: " + SUBJECT)
    assert row["trust_forwarder"] == OWNER and not records(req)
    ident = row["id"]
    for invalid in (dict(sender="another@example.test"), dict(version=17)):
        with pytest.raises(HTTPException) as error:
            routes.trust_forwarder(req, ident, decision(row, **invalid))
        assert error.value.status_code == 409
    posted = routes.trust_forwarder(req, ident, decision(row))
    assert posted["state"] == "Filed" and posted["trusted_forwarder"] == OWNER
    assert trust.trusted(req.app, LABEL) and len(records(req)) == 1
    routes.untrust_forwarder(req, ident, decision(posted))
    assert not trust.trusted(req.app, LABEL)
    assert len(records(req)) == 1
    with atlas.database(req) as db:
        assert [r[0] for r in db.execute("SELECT allowed FROM forwarding_permissions ORDER BY rowid")] == [
            1,
            0,
        ]


def test_env_approval_can_be_revoked_and_does_not_trust_failed_auth(req, monkeypatch):
    monkeypatch.setenv(KEY, OWNER)
    failed = incoming(req, monkeypatch, TEXT, sender=LABEL, subject="Fwd: " + SUBJECT, auth="fail")
    assert failed["state"] == "Review" and "trust_forwarder" not in failed and not records(req)
    row = incoming(
        req, monkeypatch, TEXT.replace("88773333", "99887733"), sender=LABEL, subject="Fwd: " + SUBJECT
    )
    assert row["state"] == "Filed" and row["trusted_forwarder"] == OWNER
    routes.untrust_forwarder(req, row["id"], decision(row))
    assert not trust.trusted(req.app, LABEL)


@pytest.mark.parametrize("role,ws", [("office", "sdc"), ("tech", "sdc"), ("office_admin", "pds")])
def test_no_permission_across_workspaces(req, role, ws):
    ident = old(req, sender=LABEL)
    req.state.auth_role = role
    req.session["active_platform"] = ws
    with pytest.raises(HTTPException) as exc:
        routes.trust_forwarder(req, ident, routes.ForwarderDecision(version=2, sender=OWNER))
    assert exc.value.status_code == 403


def test_duplicate_across_old_and_current_formats_is_one_expense(req, monkeypatch):
    monkeypatch.setenv(KEY, OWNER)
    monkeypatch.setenv("RENDER", "true")
    ident, source = marker(req)
    other = old(req, sender=LABEL, body=source["text"])
    monkeypatch.setattr(center, "provider", lambda i: source)
    trust.catch_up(req.app)
    trust.catch_up(req.app)
    rows = [routes.mail_ticket(req, i) for i in (ident, other)]
    assert {r["state"] for r in rows} == {"Filed", "Linked expense"}
    assert len(records(req)) == 1
    assert trust.reconcile(req.app) == dict(register_expenses=1, receipts_matched=2, register_mismatch=0)
    with atlas.database(req) as db:
        db.execute("UPDATE tickets SET fields=json_set(fields,'$.amount','1.00') WHERE id=?", (ident,))
    assert trust.reconcile(req.app)["register_mismatch"] == 1


def test_provider_authentication_alone_never_grants_approval(req, monkeypatch):
    monkeypatch.delenv(KEY, raising=False)
    monkeypatch.setenv("RENDER", "true")
    ident, source = marker(req)
    calls = []

    def provider(key):
        calls.append(key)
        if len(calls) == 1:
            raise HTTPException(503)
        return source

    monkeypatch.setattr(center, "provider", provider)
    trust.catch_up(req.app)
    assert len(calls) == 2 and not records(req)
    row = routes.mail_ticket(req, ident)
    assert row["trust_forwarder"] == OWNER and row["state"] == "Review"
    assert not trust.trusted(req.app, LABEL)
    routes.trust_forwarder(req, ident, decision(row))
    assert len(records(req)) == 1
