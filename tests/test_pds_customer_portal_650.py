from concurrent.futures import ThreadPoolExecutor
import json
from uuid import uuid4
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from app.routers import pds_customer_portal, pds_business_mail, moses_pds_document_email
from app.services import pds_customer_portal as portal, moses_pds_document_email as documents
from app.services.calendar_store import CalendarStore
from app.services.documents_store import DocumentsStore
from app.services.crm_store import CRMStore
from app.services.moses_resend_events import EVENT_STATES

BASE = "https://portal.example.test"
PORT = "/pds-portal"
OFF = {"role": "office_admin"}


@pytest.fixture
def setup_portal(monkeypatch, tmp_path):
    for k, v in dict(
        DOORKS_DATA_DIR=str(tmp_path),
        PDS_CUSTOMER_PORTAL_ORIGIN=BASE,
        MOSES_DOCUMENTS_FROM="pds@example.test",
        MOSES_EMAIL_PROVIDER="resend",
        RESEND_API_KEY="re_test_only",
        MOSES_PDS_DOCUMENT_SEND_ENABLED="true",
        MOSES_PDS_INVOICES_REPLY_TO="ar@example.test",
        MOSES_PDS_ESTIMATES_REPLY_TO="sales@example.test",
    ).items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = FastAPI()
    app.state.data_dir = tmp_path
    app.state.project_root = tmp_path
    for key, store in [("crm", CRMStore), ("documents", DocumentsStore), ("calendar", CalendarStore)]:
        setattr(app.state, key + "_store", store(tmp_path))

    @app.middleware("http")
    async def staff(req: Request, call_next):
        role = req.headers.get("role", "")
        req.state.auth_role = role
        req.state.auth_user = dict(id=req.headers.get("actor", "test"), role=role) if role else None
        req.scope["session"] = dict(active_platform="pds") if role else {}
        return await call_next(req)

    for mod in (pds_customer_portal, pds_business_mail, moses_pds_document_email):
        app.include_router(mod.router)
    sent = []

    def send(message, *args, **kwargs):
        sent.append(dict(message))
        return "qa-" + str(len(sent))

    monkeypatch.setattr(portal.transport, "send_resend", send)
    monkeypatch.setattr(portal.transport, "send_resend_attachment", send)
    client = TestClient(app, base_url=BASE, headers={"origin": BASE})
    accounts = []
    for n, company in enumerate(["Doors North", "Doors South"]):
        crm = app.state.crm_store.create_customer(
            dict(company_name=company, email=f"user{n}@example.test", invoice_email=f"ap{n}@example.test")
        )
        job = app.state.calendar_store.create_job(
            dict(
                date="2026-12-03",
                customer=company,
                customer_id=crm["id"],
                email=crm["email"],
                address=f"{n+10} Door Street",
                job_notes="Check closer",
                office_notes="PRIVATE margin 12 percent",
            )
        )
        doc = app.state.documents_store.create_pdf(
            "invoice",
            dict(
                job_id=job["id"],
                customer_id=crm["id"],
                customer=company,
                job_number=job["job_number"],
                date="2026-12-03",
                items=[dict(description="Door closer", qty=1, rate=100)],
            ),
        )
        accounts.append((crm, job, doc))
    return client, accounts, sent


def issue(client, doc, recipients):
    url = "/moses-pds-email/invoice/" + doc["number"]
    prop = client.post(url + "/proposal", json=recipients, headers=OFF)
    assert prop.is_success, prop.text
    result = client.post(
        "/moses-pds-email/proposals/" + prop.json()["proposal"]["id"] + "/decision",
        json={"approve": True},
        headers=OFF,
    )
    assert result.is_success and result.json()["sent"], result.text


def sign(client, sent, email):
    assert client.post(PORT + "/login", json={"email": email}).is_success
    token = sent[-1]["text"].split("#token=")[1].split()[0]
    verified = client.post(PORT + "/verify", json={"token": token})
    assert verified.is_success, verified.text
    assert "HttpOnly" in verified.headers["set-cookie"] and "Secure" in verified.headers["set-cookie"]
    assert client.post(PORT + "/verify", json={"token": token}).status_code == 401
    me = client.get(PORT + "/me").json()
    return me, {"X-Portal-CSRF": me["csrf"]}


def test_email_invitation_does_not_grant_forwarded_cc_or_other_accounts(setup_portal):
    client, accounts, sent = setup_portal
    a, job, doc = accounts[0]
    b, other, foreign = accounts[1]
    issue(client, doc, dict(to=[a["email"], a["invoice_email"]], cc="forward@example.test"))
    issue(client, foreign, dict(to=b["email"]))
    assert all(PORT in m["text"] and "#token=" not in m["text"] for m in sent)
    outcome = client.post(PORT + "/login", json={"email": "forward@example.test"})
    assert outcome.is_success and len(sent) == 2
    me, hdr = sign(client, sent, a["invoice_email"])
    assert [j["id"] for j in me["jobs"]] == [job["id"]]
    assert "margin" not in str(me) and me["documents"][0]["filename"] == doc["filename"]
    assert client.get(me["documents"][0]["download"]).content.startswith(b"%PDF")
    assert client.get(PORT + "/documents/" + foreign["filename"]).status_code == 404
    assert (
        client.post(
            PORT + "/requests",
            json=dict(
                kind="reschedule", job_id=other["id"], address="", details="Friday", request_key=uuid4().hex
            ),
            headers=hdr,
        ).status_code
        == 404
    )
    assert client.get("/pds-business-mail/activity?start=2026-11-01&end=2026-12-31").status_code == 401
    assert client.post(PORT + "/logout", json={}, headers=hdr).is_success
    assert client.get(PORT + "/me").status_code == 401


def test_written_customer_conversation_create_then_move_and_review(setup_portal):
    client, accounts, sent = setup_portal
    a, job, doc = accounts[0]
    me, hdr = sign(client, sent, a["email"])
    answers = [
        "Start a new work order at 51 Oak St; the front door is dragging.",
        "We need service at 51 Oak St; the door is not working.",
        "Create a service call at 51 Oak St; the closer is broken.",
    ]
    for message in answers:
        res = client.post(PORT + "/moses", json={"text": message}, headers=hdr)
        assert res.is_success, res.text
        draft = res.json()["draft"]
        assert draft["address"] == "51 Oak St" and draft["kind"] == "dispatch"
    assert len(client.app.state.calendar_store.list_jobs()) == 2
    payload = dict(**draft, request_key=uuid4().hex)
    assert client.post(PORT + "/requests", json=payload).status_code == 403
    assert (
        client.post(
            PORT + "/requests", json=payload, headers={**hdr, "origin": "https://wrong.example.test"}
        ).status_code
        == 403
    )
    with ThreadPoolExecutor(2) as pool:
        results = list(
            pool.map(lambda _: client.post(PORT + "/requests", json=payload, headers=hdr).json(), range(2))
        )
    assert results[0] == results[1] and results[0]["status"] == "Ready to schedule"
    assert (
        client.post(PORT + "/requests", json=dict(payload, details="different"), headers=hdr).status_code
        == 409
    )
    new = client.app.state.calendar_store.get_job(results[0]["job_id"])
    assert portal.awaits_crew(new) and new["customer_id"] == a["id"] and new["address"] == "51 Oak St"
    m = client.post(
        PORT + "/moses", json={"text": "Move " + new["job_number"] + " to next Friday"}, headers=hdr
    ).json()
    assert m["draft"]["job_id"] == new["id"]
    change = client.post(
        PORT + "/requests", json=dict(**m["draft"], request_key=uuid4().hex), headers=hdr
    ).json()
    assert (
        change["status"] == "Awaiting office review"
        and client.app.state.calendar_store.get_job(new["id"])["date"] == new["date"]
    )
    view = client.get("/pds-office/customer-requests", headers=OFF).json()
    assert view["items"][0]["id"] == change["id"]
    path = "/pds-office/customer-requests/" + change["id"]
    assert client.post(path, json={"status": "Reviewed by dispatch"}).status_code == 401
    assert client.post(path, json={"status": "Reviewed by dispatch"}, headers=OFF).is_success
    assert client.post(path, json={"status": "Declined by dispatch"}, headers=OFF).status_code == 409
    assert "Reviewed by dispatch" in client.get(PORT + "/me").text


def test_reassignment_invalidates_session_and_document_revision(setup_portal):
    client, accounts, sent = setup_portal
    a, job, doc = accounts[0]
    issue(client, doc, dict(to=a["email"]))
    me, hdr = sign(client, sent, a["email"])
    url = me["documents"][0]["download"]
    (client.app.state.documents_store.dir / doc["filename"]).write_bytes(b"%PDF-other revision")
    assert client.get(url).status_code == 409
    client.app.state.crm_store.update_customer(a["id"], dict(a, email="replacement@example.test"))
    assert client.get(url).status_code == 403


def test_mail_workspace_real_saved_contacts_send_and_dates(setup_portal):
    client, accounts, sent = setup_portal
    a, job, doc = accounts[0]
    client.app.state.crm_store.create_contact(
        dict(name="Alex", company_name=a["company_name"], customer_id=a["id"], email="alex@example.test")
    )
    directory = client.get("/pds-business-mail/customers", headers=OFF).json()["items"]
    customer = next(r for r in directory if r["id"] == a["id"])
    assert job["address"] in customer["addresses"] and "alex@example.test" in [
        r["email"] for r in customer["contacts"]
    ]
    m = client.post(
        "/pds-business-mail/compose-assist",
        json=dict(instruction="Draft an email saying the closer is ready for pickup", customer_id=a["id"]),
        headers=OFF,
    )
    assert m.is_success and "closer" in m.json()["body"] and not sent
    path = "/pds-business-mail/" + uuid4().hex
    draft = client.put(path, json=dict(to=a["email"], **m.json()), headers=OFF)
    assert draft.is_success, draft.text
    activity = "/pds-business-mail/activity?start=2000-01-01&end=2099-12-31"
    assert not client.get(activity, headers=OFF).json()["items"]
    result = client.post(
        path + "/send", json=dict(approve=True, version=draft.json()["version"]), headers=OFF
    )
    assert result.is_success, result.text
    issue(client, doc, dict(to=a["email"]))
    (Path(client.app.state.data_dir) / "moses_resend_delivery_events.json").write_text(
        json.dumps(
            [
                dict(
                    provider_message_id="qa-1",
                    delivery_status=EVENT_STATES["email.bounced"],
                    occurred_at="2026-12-03T09:02:00Z",
                    event_id="evt-1",
                )
            ]
        )
    )
    items = client.get(activity, headers=OFF).json()["items"]
    assert len(items) == 2 and {x["status"] for x in items} == {"Bounced", "Accepted by provider"}
    assert not client.get(activity, headers={"role": "lead", "actor": "second"}).json()["items"]
    assert client.get(activity.replace("2099-12-31", "2001-01-01"), headers=OFF).json()["items"] == []


@pytest.mark.parametrize(
    "utterance,expected",
    [
        ("How much do we owe?", "Balance awaiting QuickBooks"),
        ("Has this been paid?", "Balance awaiting QuickBooks"),
        ("Show open invoices", "Balance awaiting QuickBooks"),
        ("Show my proposals", "no issued estimates"),
        ("When is my appointment?", "10 Door Street"),
        ("Show work order 0199-999", "could not find"),
        ("Which invoices include JS987654?", "no issued invoices"),
        ("Can I request a new dispatch at 17 Market St; the door is broken?", "started a work order"),
        ("Could you reschedule the visit?", "Dispatch will confirm"),
        ("Can you change the appointment?", "Dispatch will confirm"),
        ("Show tomorrow’s schedule", "no confirmed visits on"),
        ("Tell me about my payments", "Balance awaiting QuickBooks"),
    ],
)
def test_moses_spoken_questions(setup_portal, utterance, expected):
    client, accounts, sent = setup_portal
    a, job, doc = accounts[0]
    issue(client, doc, dict(to=a["email"]))
    me, hdr = sign(client, sent, a["email"])
    reply = client.post(PORT + "/moses", json={"text": utterance}, headers=hdr)
    assert expected in reply.json()["reply"]
    assert len(client.app.state.calendar_store.list_jobs()) == 2
    assert not client.get("/pds-office/customer-requests", headers=OFF).json()["items"]


def test_expiry_throttling_and_duplicate_primary_mailboxes(setup_portal):
    client, accounts, sent = setup_portal
    account = accounts[0][0]
    for _ in range(8):
        assert client.post(PORT + "/login", json={"email": account["email"]}).is_success
    assert len(sent) == 4
    import sqlite3

    token = sent[-1]["text"].split("#token=")[1].split()[0]
    with sqlite3.connect(client.app.state.data_dir / "pds_customer_portal.sqlite3") as db:
        assert token not in str(db.execute("SELECT * FROM challenges").fetchall())
        db.execute("UPDATE challenges SET expires=0")
    assert client.post(PORT + "/verify", json={"token": token}).status_code == 401
    b = accounts[1][0]
    client.app.state.crm_store.create_customer(dict(company_name="Separate account", email=b["email"]))
    assert client.post(PORT + "/login", json={"email": b["email"]}).is_success and len(sent) == 5
    assert sent[-1]["text"].count("#token=") == 2


def test_office_moses_reads_customer_requests_and_limits_field_access(setup_portal):
    from app.routers import doorks_assistant

    client, accounts, sent = setup_portal
    client.app.include_router(doorks_assistant.router)
    a, job, _ = accounts[0]
    me, hdr = sign(client, sent, a["email"])
    data = dict(kind="reschedule", job_id=job["id"], details="Friday after 2 pm", request_key=uuid4().hex)
    assert client.post(PORT + "/requests", json=data, headers=hdr).is_success
    url = "/doorks-assistant/chat"
    query = dict(message="Show me the customer portal schedule change requests")
    reply = client.post(url, json=query, headers=OFF)
    assert reply.is_success, reply.text
    assert reply.json()["read_only"] and "Friday after 2 pm" in reply.json()["answer"]
    assert client.post(url, json=query, headers={"role": "tech"}).status_code == 403
    assert client.post(url, json=query).status_code == 401


def test_two_property_managers_same_site_and_separate_payables(setup_portal, monkeypatch):
    client, accounts, sent = setup_portal
    a, job1, invoice = accounts[0]
    state = client.app.state
    second = "second-manager@example.test"
    state.crm_store.create_contact(
        dict(name="Beth", company_name=a["company_name"], customer_id=a["id"], email=second)
    )
    job2 = state.calendar_store.create_job(
        dict(
            kind="dispatch",
            date="2026-12-05",
            customer=a["company_name"],
            customer_id=a["id"],
            email=second,
            address=job1["address"],
        )
    )
    estimates = []
    for job in (job1, job2):
        doc = state.documents_store.create_pdf(
            "estimate",
            dict(
                customer_id=a["id"],
                customer=a["company_name"],
                job_id=job["id"],
                job_number=job["job_number"],
                date="2026-12-03",
                items=[dict(qty=1, rate=25, description="Repair")],
            ),
        )
        estimates.append(doc)
        prop = client.post("/moses-pds-email/estimate/" + doc["number"] + "/proposal", headers=OFF)
        assert prop.is_success, prop.text
        result = client.post(
            "/moses-pds-email/proposals/" + prop.json()["proposal"]["id"] + "/decision",
            json=dict(approve=True),
            headers=OFF,
        )
        assert result.is_success and result.json()["sent"], result.text
        assert sent[-1]["to"] == job["email"]
    url = "/moses-pds-email/invoice/" + invoice["number"]
    prop = client.post(url + "/proposal", headers=OFF)
    assert prop.is_success, prop.text
    assert client.post(
        "/moses-pds-email/proposals/" + prop.json()["proposal"]["id"] + "/decision",
        json={"approve": True},
        headers=OFF,
    ).json()["sent"]
    assert sent[-1]["to"] == a["invoice_email"]
    monkeypatch.setattr(
        portal,
        "invoice_data",
        lambda *a: dict(
            pay_url="https://connect.intuit.com/portal/app/CommerceNetwork/view/testinvoice",
            balance="100.00",
            as_of="2026-12-03",
            payments=[],
        ),
    )
    for email, job, doc, other_doc, can_pay in [
        (a["email"], job1, estimates[0], invoice, False),
        (second, job2, estimates[1], estimates[0], False),
        (a["invoice_email"], job1, invoice, estimates[0], True),
    ]:
        actor = TestClient(client.app, base_url=BASE, headers={"origin": BASE})
        me, hdr = sign(actor, sent, email)
        assert me["company"] == a["company_name"] and [j["id"] for j in me["jobs"]] == [job["id"]]
        assert [d["filename"] for d in me["documents"]] == [doc["filename"]]
        assert bool(me["documents"][0].get("pay_url")) == can_pay
        assert actor.get(PORT + "/documents/" + other_doc["filename"]).status_code == 404
        response = actor.post(PORT + "/moses", json={"text": "What do we owe?"}, headers=hdr)
        assert ("100.00" in response.json()["reply"]) == can_pay
        actor.post(
            PORT + "/requests",
            json=dict(
                kind="reschedule",
                job_id=job["id"],
                details="Please contact " + email,
                request_key=uuid4().hex,
            ),
            headers=hdr,
        )
        own = actor.get(PORT + "/me").json()["requests"]
        assert len(own) == 1 and email in own[0]["details"]


def test_shared_ap_company_links_and_stale_tab_writes(setup_portal):
    client, accounts, sent = setup_portal
    a, job_a, doc_a = accounts[0]
    b, job_b, doc_b = accounts[1]
    email = "payables@example.test"
    for account, _, doc in accounts:
        client.app.state.crm_store.update_customer(account["id"], dict(invoice_email=email))
        issue(client, doc, dict(to=email))
    assert client.post(PORT + "/login", json={"email": email}).is_success
    links = sent[-1]["text"]
    previous = None
    for account, job, doc in accounts:
        token = links.split(account["company_name"] + "\n" + BASE + PORT + "#token=")[1].split()[0]
        assert client.post(PORT + "/verify", json={"token": token}).is_success
        me = client.get(PORT + "/me").json()
        assert me["company"] == account["company_name"] and [d["number"] for d in me["documents"]] == [
            doc["number"]
        ]
        assert [j["id"] for j in me["jobs"]] == [job["id"]]
        if previous:
            attempt = client.post(
                PORT + "/requests",
                json=dict(
                    kind="dispatch", address="1 Shared St", details="Wrong tab", request_key=uuid4().hex
                ),
                headers={"X-Portal-CSRF": previous},
            )
            assert attempt.status_code == 403
        previous = me["csrf"]


def test_saved_contact_fallback_for_small_customer_without_ap(setup_portal):
    client, accounts, sent = setup_portal
    a, job, doc = accounts[0]
    client.app.state.crm_store.update_customer(a["id"], {"invoice_email": ""})
    prop = client.post("/moses-pds-email/invoice/" + doc["number"] + "/proposal", headers=OFF)
    assert prop.is_success, prop.text
    assert client.post(
        "/moses-pds-email/proposals/" + prop.json()["proposal"]["id"] + "/decision",
        json={"approve": True},
        headers=OFF,
    ).json()["sent"]
    assert sent[-1]["to"] == a["email"]


def test_site_specific_ap_priority_and_ordinary_calendar_permissions(setup_portal):
    from app.routers import calendar

    client, accounts, sent = setup_portal
    client.app.include_router(calendar.router)
    client.app.state.require_key = lambda *args: "office"
    a, job, doc = accounts[0]
    path = "/calendar/jobs/" + job["id"]
    site_ap = "site-billing@example.test"
    assert client.put(path, json=dict(invoice_email=site_ap), headers={"role": "tech"}).status_code == 403
    assert client.put(path, json=dict(invoice_email=None), headers={"role": "tech"}).status_code == 403
    updated = client.put(path, json=dict(invoice_email=site_ap), headers=OFF)
    assert updated.is_success, updated.text
    proposal = client.post("/moses-pds-email/invoice/" + doc["number"] + "/proposal", headers=OFF)
    assert proposal.is_success, proposal.text
    assert client.post(
        "/moses-pds-email/proposals/" + proposal.json()["proposal"]["id"] + "/decision",
        json={"approve": True},
        headers=OFF,
    ).json()["sent"]
    assert sent[-1]["to"] == site_ap
    me, _ = sign(client, sent, site_ap)
    assert [i["number"] for i in me["documents"]] == [doc["number"]]
    me, _ = sign(client, sent, a["invoice_email"])
    assert not me["documents"]
    b = accounts[1][0]
    client.app.state.calendar_store.update_job(
        job["id"], dict(customer=b["company_name"], customer_id=b["id"], invoice_email=site_ap)
    )
    assert not client.app.state.calendar_store.get_job(job["id"]).get("invoice_email")

def test_document_and_job_same_name_different_customer_ids_hold_delivery(setup_portal):
    client, accounts, sent = setup_portal
    company, job, doc = accounts[0]
    client.app.state.calendar_store.update_job(job["id"], dict(customer=company["company_name"], customer_id=accounts[1][0]["id"]))
    proposal = client.post("/moses-pds-email/invoice/" + doc["number"] + "/proposal", headers=OFF)
    assert proposal.status_code == 409 and not sent

def test_estimate_without_site_contact_uses_primary_and_never_guesses_ap(setup_portal):
    client, accounts, sent = setup_portal
    account, job, _ = accounts[0]
    app = client.app.state
    app.calendar_store.update_job(job["id"], dict(email="", invoice_email="site-ap@example.test"))
    estimate = app.documents_store.create_pdf("estimate", dict(
        customer=account["company_name"], customer_id=account["id"], job_id=job["id"], job_number=job["job_number"],
        items=[dict(description="Repair closer", qty=1, rate=100)]))
    url = "/moses-pds-email/estimate/" + estimate["number"] + "/proposal"
    proposal = client.post(url, headers=OFF)
    assert proposal.is_success, proposal.text
    assert client.post("/moses-pds-email/proposals/" + proposal.json()["proposal"]["id"] + "/decision", json={"approve": True}, headers=OFF).json()["sent"]
    assert sent[-1]["to"] == account["email"]
    app.crm_store.update_customer(account["id"], dict(email=""))
    assert client.post(url, headers=OFF).status_code == 409


OFFICE_VIEW = "/pds-office/portal-manager"
PM_ADMIN = {"role": "office_admin", "X-PDS-Portal-Office": "1", "actor": "office-a"}
PM_STAFF = {"role": "office", "X-PDS-Portal-Office": "1", "actor": "staff-a"}


def test_manager_counts_successful_verifications_and_shows_both_views(setup_portal):
    client, accounts, sent = setup_portal
    customer = accounts[0][0]
    email = customer["email"]
    assert client.get(OFFICE_VIEW).status_code == 401
    assert client.get(OFFICE_VIEW, headers={"role": "lead"}).status_code == 403
    initial = client.get(OFFICE_VIEW, headers=PM_STAFF)
    assert initial.is_success and initial.headers["cache-control"] == "no-store"
    assert initial.json()["verified"] == 0 and initial.json()["public_url"] == BASE + PORT
    assert client.post(PORT + "/login", json={"email": email}).is_success
    assert client.get(OFFICE_VIEW, headers=PM_ADMIN).json()["newest"] == []
    for _ in range(2):
        sign(client, sent, email)
    summary = client.get(OFFICE_VIEW, headers=PM_STAFF).json()
    assert summary["verified"] == summary["new_30d"] == 1
    assert summary["recent"][0]["sign_ins"] == 2 and not summary["can_manage"]
    assert summary["recent"][0]["company"] == customer["company_name"]


def test_manager_preview_maps_to_exact_mailbox_and_company_without_customer_actions(
    setup_portal, monkeypatch
):
    client, accounts, sent = setup_portal
    customer, job, invoice = accounts[0]
    ap = customer["invoice_email"]
    issue(client, invoice, {"to": ap, "cc": customer["email"]})
    monkeypatch.setattr(
        portal,
        "invoice_data",
        lambda *args: {
            "balance": "45.00",
            "pay_url": "https://connect.intuit.com/portal/app/CommerceNetwork/view/secret-link",
        },
    )
    assert client.get("/pds-office/portal-preview").status_code == 401
    assert client.get("/pds-office/portal-preview", headers=PM_STAFF).status_code == 200
    for email in (customer["email"], ap):
        subject = {"email": email, "customer_id": customer["id"]}
        lookup = client.post(OFFICE_VIEW + "/lookup", json={"email": email}, headers=PM_STAFF).json()
        assert [row["customer_id"] for row in lookup["items"]] == [customer["id"]]
        res = client.post(OFFICE_VIEW + "/preview", json=subject, headers=PM_STAFF)
        assert res.is_success, res.text
        assert len(res.json()["documents"]) == (1 if email == ap else 0)
        assert [j["id"] for j in res.json()["jobs"]] == [job["id"]]
        assert all(key not in res.text for key in ("csrf", "download", "secret-link", "pay_url", "PRIVATE"))
        assert "set-cookie" not in res.headers
        res = client.post(
            OFFICE_VIEW + "/preview",
            json={**subject, "customer_id": accounts[1][0]["id"]},
            headers=PM_STAFF,
        )
        assert res.status_code == 404
    assert client.get(PORT + "/me").status_code == 401
    assert len(sent) == 1
    history = client.get(OFFICE_VIEW, headers=PM_ADMIN).json()["activity"]
    assert len(history) == 2 and all(
        r["actor"] == "staff-a" and r["action"] == "Viewed read-only preview" for r in history
    )
    monkeypatch.delenv("PDS_CUSTOMER_PORTAL_ORIGIN")
    assert client.get(OFFICE_VIEW, headers=PM_STAFF).json()["public_url"] == ""
    assert client.get(PORT).status_code == 404
    assert client.get("/pds-office/portal-preview", headers=PM_STAFF).status_code == 200


def test_pause_mailbox_scoped_to_company_including_preissued_tokens_and_restore(setup_portal):
    client, accounts, sent = setup_portal
    account, other = accounts[0][0], accounts[1][0]
    email = "shared-ap@example.test"
    for company in [account, other]:
        client.app.state.crm_store.update_customer(company["id"], dict(invoice_email=email))

    def links():
        assert client.post(PORT + "/login", json=dict(email=email)).is_success
        body = sent[-1]["text"]
        return {
            company["id"]: body.split(company["company_name"] + "\n" + BASE + PORT + "#token=")[1].split()[
                0
            ]
            for company in [account, other]
            if company["company_name"] + "\n" in body
        }

    tokens = links()
    assert client.post(PORT + "/verify", json=dict(token=tokens[account["id"]])).is_success
    tokens = links()
    subject = dict(customer_id=account["id"], email=email, paused=True)
    for headers in ({}, PM_STAFF, OFF, {**PM_ADMIN, "origin": "https://other.example.test"}):
        assert client.post(OFFICE_VIEW + "/access", json=subject, headers=headers).status_code in (401, 403)
    for _ in range(2):
        assert client.post(OFFICE_VIEW + "/access", json=subject, headers=PM_ADMIN).json() == {
            "paused": True
        }
    assert client.get(PORT + "/me").status_code == 401
    assert client.post(PORT + "/verify", json={"token": tokens[account["id"]]}).status_code == 401
    assert client.post(PORT + "/verify", json={"token": tokens[other["id"]]}).is_success
    assert client.get(PORT + "/me").json()["company"] == other["company_name"]
    assert set(links()) == {other["id"]}
    assert client.post(OFFICE_VIEW + "/preview", json=subject, headers=PM_ADMIN).status_code == 404
    state = client.get(OFFICE_VIEW, headers=PM_ADMIN).json()
    assert len(state["paused"]) == 1 and len(state["activity"]) == 1
    assert client.post(
        OFFICE_VIEW + "/access", json=dict(subject, paused=False), headers=PM_ADMIN
    ).is_success
    assert set(links()) == {account["id"], other["id"]}


def test_portal_dialogue_followup_document_scope_ambiguous_move_and_confirm(setup_portal):
    client, accounts, sent = setup_portal
    app = client.app.state
    customer, first, doc = accounts[0]
    other_job = app.calendar_store.create_job(
        dict(
            customer=customer["company_name"],
            customer_id=customer["id"],
            email=customer["email"],
            address="165 Cypress Way",
            job_number="1226-10",
            date="2026-12-03",
        )
    )
    other_doc = app.documents_store.create_pdf(
        "invoice",
        dict(
            customer=customer["company_name"],
            customer_id=customer["id"],
            job_id=other_job["id"],
            job_number=other_job["job_number"],
            items=[dict(description="Patch hinge", qty=1, rate=30)],
        ),
    )
    for issued in [doc, other_doc]:
        issue(client, issued, dict(to=customer["email"]))
    me, hdr = sign(client, sent, customer["email"])

    def ask(text, context=""):
        response = client.post(PORT + "/moses", json=dict(text=text, context=context), headers=hdr)
        assert response.is_success, response.text
        return response.json()

    focused = ask("When is work order " + other_job["job_number"] + " scheduled?")
    assert other_job["address"] in focused["reply"] and first["address"] not in focused["reply"]
    docs = ask("Is there an invoice for that?", focused["context"])
    assert other_doc["number"] in docs["reply"] and doc["number"] not in docs["reply"]
    change = ask("Could you push that back to Friday?", docs["context"])
    assert change["draft"]["job_id"] == other_job["id"] and "Friday" in change["draft"]["details"]
    assert ask("How about Tuesday instead?", focused["context"])["draft"]["job_id"] == other_job["id"]
    missing = ask("Move the appointment at 909 Missing Street to Thursday", focused["context"])
    assert "draft" not in missing and "could not find" in missing["reply"]
    options = ask("Move our appointment to Friday afternoon")
    assert "Which work order" in options["reply"] and "draft" not in options
    listed_second = options["reply"].splitlines()[2].split(" · ")[0].split(". ")[1]
    chosen = ask("The second one", options["context"])
    target = next(j for j in me["jobs"] if j["number"] == listed_second)
    assert chosen["draft"]["job_id"] == target["id"] and "Friday afternoon" in chosen["draft"]["details"]
    assert not client.get(PORT + "/me").json()["requests"]
    confirm = client.post(
        PORT + "/requests", json=dict(**chosen["draft"], request_key=uuid4().hex), headers=hdr
    )
    assert confirm.is_success and confirm.json()["job_id"] == target["id"]
    assert len(client.get(PORT + "/me").json()["requests"]) == 1
    assert ask("Start over", focused["context"])["context"] == ""
    assert "draft" not in ask("Move it to 0199-789", focused["context"])
    tampered = (
        focused["context"][:5] + ("A" if focused["context"][5] != "A" else "B") + focused["context"][6:]
    )
    assert "draft" not in ask("Move it to Friday", tampered)
    client.post(PORT + "/logout", json={}, headers=hdr)
    assert (
        client.post(
            PORT + "/moses", json=dict(text="Move it", context=focused["context"]), headers=hdr
        ).status_code
        == 401
    )
    _, hdr = sign(client, sent, accounts[1][0]["email"])
    fresh = ask("Move it to Friday", focused["context"])
    assert "no longer selected" in fresh["reply"] and "draft" not in fresh
    assert other_job["address"] not in str(fresh)
