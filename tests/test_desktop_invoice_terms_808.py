"""Simulated terms changes on one verified invoice. No live connector or mail."""
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest
from fastapi import HTTPException
from app.services import pds_desktop_invoice_terms as terms, pds_desktop_numbers as numbers
from app.services.invoice_terms import due_date
from test_pds_desktop_posting_640 import (BASE, DAY, accept, begin, check_invoice_balance, check_replies, client, close,
    desktop_status, element, poll, ready, respond, response, setup_post)
from test_desktop_waiting_808 import allow_admin


def fields(term="Net 30", edit="1"):
    return dict(TxnID="txn1", RefNumber="INVTEST", CustomerRef={"ListID": "cu1"}, TxnDate=DAY,
                Subtotal="100.00", SalesTaxTotal="7.75", BalanceRemaining="107.75", EditSequence=edit,
                TermsRef=dict(ListID="id" + term[-2:], FullName=term), DueDate=due_date(term, DAY))


@pytest.fixture
def linked(client, ready):
    auth, number, url, payload = setup_post(client, ready, "invoice")
    assert client.post(url, json=payload).is_success
    ticket, _ = begin(client, auth)
    queries = poll(client, ticket)
    assert respond(client, ticket, check_replies(queries)) == "95"
    add, = poll(client, ticket)
    rs = response(add, statusSeverity="Info")
    element(rs, "InvoiceRet", fields())
    assert accept(client, ticket, rs) == "100"
    close(client, ticket)
    receipt = desktop_status(client)["postings"]["invoice:" + number]
    assert client.post(BASE + "/numbers/invoice/" + number + "/confirm", json={"check_id": receipt["id"]}).is_success
    allow_admin(client)
    req = SimpleNamespace(app=client.app, session={"active_platform":"pds"},
                          state=SimpleNamespace(auth_user={"id":"office", "role":"office_admin"}, auth_role="office_admin"))
    store = client.app.state.documents_store
    before = store.get_document(number + ".pdf")
    store.update_document(number + ".pdf", {"terms": "Net 45"})
    return req, auth, number, before, BASE + "/invoice-terms/" + number


def retry(term="Net 45"):
    return dict(terms=term, due_date=due_date(term, DAY), qb_number="INVTEST", confirm=True)


def check(client, ticket, invoice, *, term="Net 45", active="true", days=None):
    queries = poll(client, ticket)
    assert [rq.tag for rq in queries] == ["InvoiceQueryRq", "TermsQueryRq"]
    assert queries[0].findtext("TxnID") == "txn1"
    assert queries[1].findtext("FullName") == term
    replies = ET.Element("QBXMLMsgsRs")
    for rq in queries:
        replies.append(response(rq, statusSeverity="Info"))
    element(replies[0], "InvoiceRet", invoice)
    element(replies[1], "StandardTermsRet", dict(ListID="id"+term[-2:], Name=term, IsActive=active,
                                               StdDueDays=days or term[-2:]))
    return respond(client, ticket, replies)


@pytest.mark.parametrize("scenario", ["edit", "retry", "newer", "already", "lost_receipt"])
def test_terms_header_only_and_verified_pdf(client, linked, scenario):
    req, auth, number, before, url = linked
    term = "Net 45"
    if scenario == "retry":
        response1 = client.post(url + "/queue", json=retry())
        assert response1.is_success, response1.text
        result = response1.json()
    else:
        result = terms.queue(req, number, expected_terms=term, expected_due=due_date(term, DAY), before=before)
    assert result["state"] == "queued"
    assert client.post(url + "/queue", json=retry()).json()["id"] == result["id"]
    ticket, _ = begin(client, auth)
    if scenario == "newer":
        assert check(client, ticket, fields()) == "95"
        store = client.app.state.documents_store
        old = store.get_document(number + ".pdf")
        term = "Net 60"
        store.update_document(number + ".pdf", {"terms":term})
        new = terms.queue(req, number, expected_terms=term, expected_due=due_date(term, DAY), before=old)
        assert new["id"] != result["id"]
    if scenario == "already":
        assert check(client, ticket, fields(term, "2")) == "90"
    else:
        progress = check(client, ticket, fields(), term=term)
        assert progress == "95", desktop_status(client)["invoice_terms"]
        mod, = poll(client, ticket)
        assert mod.tag == "InvoiceModRq"
        header = mod.find("InvoiceMod")
        assert [x.tag for x in header] == ["TxnID", "EditSequence", "TermsRef", "DueDate"]
        assert header.findtext("TxnID") == "txn1" and header.findtext("EditSequence") == "1"
        assert header.findtext("TermsRef/ListID") == "id" + term[-2:]
        assert header.findtext("DueDate") == due_date(term, DAY)
        assert poll(client, ticket) is None
        assert desktop_status(client)["invoice_terms"][number]["state"] == "issued"
        if scenario == "lost_receipt":
            close(client, ticket)
            ticket, _ = begin(client, auth)
            assert check(client, ticket, fields(term, "2")) == "90"
        else:
            reply = response(mod, statusSeverity="Info")
            element(reply, "InvoiceRet", fields(term, "2"))
            assert accept(client, ticket, reply) == "90"
    check_invoice_balance(client, ticket, fields(term, "2"))
    assert poll(client, ticket) is None
    status = desktop_status(client)["invoice_terms"][number]
    assert status["state"] == "synced", status
    assert numbers.invoice_attachment(req, number + ".pdf")[1] == "INVTEST"


@pytest.mark.parametrize("case", ["wrong_id", "customer", "date", "total", "partial", "edit", "remote",
                                  "days", "inactive", "stop", "stale", "demoted", "conflict", "bad_receipt"])
def test_review_or_stop_keeps_old_verified_reference(client, linked, case):
    req, auth, number, before, url = linked
    original = numbers.scoped_refs(req)
    result = terms.queue(req, number, expected_terms="Net 45", expected_due=due_date("Net 45", DAY), before=before)
    ticket, _ = begin(client, auth)
    remote = fields()
    overrides = {"wrong_id": dict(TxnID="another"), "customer": dict(CustomerRef={"ListID":"other"}),
                 "total": dict(Subtotal="11"), "partial": dict(BalanceRemaining="99"), "date":dict(TxnDate="2025-01-01"),
                 "edit": dict(EditSequence=""), "remote": dict(DueDate=due_date("Net 60", DAY))}
    remote.update(overrides.get(case, {}))
    progress = check(client, ticket, remote, active="false" if case == "inactive" else "true",
                     days="30" if case=="days" else "45")
    if case in ("stop", "stale", "demoted", "conflict", "bad_receipt"):
        assert progress == "95"
        if case == "stop":
            assert client.post(url+"/stop", json={"check_id":"a"*32}).status_code == 409
            stop = client.post(url+"/stop", json={"check_id":result["id"]})
            assert stop.json()["state"] == "stopped"
        elif case == "demoted":
            allow_admin(client, role="office")
        elif case == "stale":
            client.app.state.documents_store.update_document(number+".pdf", {"work": "Changed text"})
        else:
            mod, = poll(client, ticket)
            rs = response(mod, statusSeverity="Info")
            element(rs, "InvoiceRet", fields("Net 60", "3"))
            if case == "conflict":
                rs.set("statusCode", "3200")
                rs.set("statusSeverity", "Error")
            assert accept(client, ticket, rs) == "100"
    else:
        assert progress == "100"
    # A changed, unverified local copy cannot enroll a new portal balance.
    assert poll(client, ticket) is None
    assert desktop_status(client)["invoice_terms"][number]["state"] == ("stopped" if case=="stop" else "review")
    assert numbers.scoped_refs(req) == original


def test_office_admin_scope_and_saved_revision_guards(client, linked):
    req, auth, number, before, url = linked
    for headers in ({"office-role":"tech"}, {"office-role":"office"}, {"workspace":"sdc"}):
        assert client.post(url+"/queue", headers=headers, json=retry()).status_code == 403
    for data in (retry("Net 60"), dict(retry(), confirm=False), dict(retry(), due_date=DAY), dict(retry(), qb_number="OTHER")):
        assert client.post(url+"/queue", json=data).status_code == 409
    client.app.state.documents_store.update_document(number+".pdf", {"work":"Different work"})
    assert client.post(url+"/queue", json=retry()).status_code == 409
    with pytest.raises(HTTPException) as exc:
        terms.queue(req, number, expected_terms="Net 45", expected_due=due_date("Net 45", DAY), before=before)
    assert exc.value.status_code == 409
    assert not desktop_status(client)["invoice_terms"]


def test_unlinked_invoices_are_never_selected_by_a_terms_edit(client, ready):
    request = SimpleNamespace(app=client.app)
    number = client.app.state.documents_store.list_documents()[0]["number"]
    assert terms.queue(request, number, expected_terms="Net 45", expected_due=due_date("Net 45", DAY), before={}) is None
    assert desktop_status(client)["invoice_terms"] == {}
