"""Exercise the actual Windows connector RPCs, bulk import and email/portal receipts with disposable data."""

import pytest

from test_pds_desktop_matching_639 import BASE, accept, begin, client, close, element, ready, response, send
from test_pds_customer_portal_650 import OFF, PORT, setup_portal, sign


def read_names(client, auth):
    assert client.post(BASE + "/directory/read", json={"confirm": True}).is_success
    ticket, progress = begin(client, auth)
    assert progress == "1"
    query = send(client, ticket)
    assert {"Email", "Cc"} <= {x.text for x in query.findall("IncludeRetElement")}
    rows = response(query, iteratorRemainingCount="0")
    for data in [
        dict(
            ListID="c-pds",
            FullName="PDS Fixture Customer",
            Email="billing@example.test",
            Cc="cc@example.test; finance@example.test",
        ),
        dict(ListID="c-unlinked", FullName="Other Co", Email="other@example.test"),
        dict(
            ListID="c-child", FullName="PDS Fixture Customer:Site", Sublevel="1", Email="site@example.test"
        ),
    ]:
        element(rows, "CustomerRet", data)
    assert accept(client, ticket, rows) == "50"
    vendor_query = send(client, ticket)
    assert "Cc" not in {x.text for x in vendor_query.findall("IncludeRetElement")}
    assert accept(client, ticket, response(vendor_query, iteratorRemainingCount="0")) == "100"
    close(client, ticket)


def apply(client, source, plan, selected, replace=()):
    return client.post(
        BASE + "/billing/apply",
        json={**source, "revision": plan["revision"], "selected": selected, "replace": list(replace)},
    )


def test_soap_link_fill_and_existing_batch(client, ready):
    auth, local = ready
    crm = client.app.state.crm_store
    read_names(client, auth)
    batch = BASE + "/billing/preview"
    source = {"source": "desktop"}
    assert client.post(batch, json=source).json()["items"] == []
    endpoint = BASE + "/directory/customers"
    ident = local["id"]
    review = client.get(endpoint, params=dict(local=ident)).json()
    params = dict(
        local=ident,
        name=local["company_name"],
        run=review["run"],
        remote="c-pds",
        previous="",
        copy_billing=True,
    )
    assert client.post(endpoint + "/link", json=params).json()["billing"] == "Review change"
    assert crm.list_customers()[0]["invoice_email"] == "ap@example.test"
    plan = client.post(batch, json=source).json()
    assert [r["id"] for r in plan["items"]] == [ident] and plan["items"][0]["status"] == "Review change"
    assert apply(client, source, plan, [ident]).status_code == 422
    crm.update_customer(ident, {"invoice_email": ""})
    assert apply(client, source, plan, [ident], [ident]).status_code == 409
    result = client.post(endpoint + "/link", json={**params, "previous": "c-pds"})
    assert result.json()["billing"] == "Ready"
    row = crm.list_customers()[0]
    assert row["email"] == "old@example.test"
    assert (
        row["invoice_email"] == "billing@example.test"
        and row["invoice_cc"] == "cc@example.test; finance@example.test"
    )
    assert client.post(batch, json=source).json()["items"][0]["status"] == "Up to date"
    for headers in [{"office-role": "tech"}, {"workspace": "sdc"}, {"office-role": ""}]:
        assert client.post(batch, json=source, headers=headers).status_code == 403


def test_csv_preview_batch_preserves_conflicts_and_ambiguous_customers(client, ready):
    _, one = ready
    crm = client.app.state.crm_store
    other = crm.create_customer(dict(company_name="Another LLC", email="pm@example.test"))
    crm.create_customer(dict(company_name="Same Name"))
    crm.create_customer(dict(company_name="Same Name"))
    source = {
        "source": "csv",
        "csv_text": "\ufeffCompany Name,AP Email,CC Email\nPDS Fixture Customer,new@example.test,\nAnother LLC,ap-other@example.test,cc-other@example.test\nSame Name,not-allowed@example.test,\nUnknown,else@example.test,\n",
    }
    p = client.post(BASE + "/billing/preview", json=source)
    assert p.is_success, p.text
    plan = p.json()
    assert [x["status"] for x in plan["items"]] == ["Review change", "Ready", "Unmatched", "Unmatched"]
    assert apply(client, source, plan, [one["id"], other["id"]]).status_code == 422
    assert apply(client, source, plan, [other["id"]]).json() == {"updated": 1}
    assert apply(client, source, plan, [one["id"]], [one["id"]]).status_code == 409
    fresh = client.post(BASE + "/billing/preview", json=source).json()
    assert apply(client, source, fresh, [one["id"]], [one["id"]]).is_success
    rows = {r["id"]: r for r in crm.list_customers()}
    assert (
        rows[other["id"]]["email"] == "pm@example.test"
        and rows[one["id"]]["invoice_email"] == "new@example.test"
    )
    assert rows[other["id"]]["invoice_cc"] == "cc-other@example.test"


@pytest.mark.parametrize(
    "csv_text,expected",
    [
        ("Company Name,Email,AP Email\nA,a@b.test,a@b.test", 422),
        ("Company Name,CC\nA,b,c", 422),
        ("Company Name,Email\n", 422),
        ("Company Name,Email\nPDS Fixture Customer,bad", "Check email format"),
        (
            "Company Name,Email\nPDS Fixture Customer,a@test.test\nPDS Fixture Customer,b@test.test",
            "Duplicate source",
        ),
        ("Doorks ID,Company Name,Email\nunknown,PDS Fixture Customer,ap@example.test", "Unmatched"),
        ("Company Name,Email\nPDS Fixture Cust,ap@example.test", "Unmatched"),
        ("Company Name,CC\nPDS Fixture Customer,", "No billing email"),
    ],
)
def test_csv_invalid_and_inexact(client, ready, csv_text, expected):
    preview = client.post(BASE + "/billing/preview", json=dict(source="csv", csv_text=csv_text))
    if isinstance(expected, int):
        assert preview.status_code == expected
    else:
        assert preview.json()["items"][0]["status"] == expected


def test_customer_invoice_cc_delivery_site_override_and_portal_access(setup_portal):
    client, accounts, sent = setup_portal
    a, job, doc = accounts[0]
    app = client.app.state
    cc = "carbon@example.test"
    app.crm_store.update_customer(a["id"], dict(invoice_cc=cc + "; " + a["invoice_email"]))

    def issue(kind, doc):
        r = client.post("/moses-pds-email/" + kind + "/" + doc["number"] + "/proposal", headers=OFF)
        assert r.is_success, r.text
        assert client.post(
            "/moses-pds-email/proposals/" + r.json()["proposal"]["id"] + "/decision",
            headers=OFF,
            json={"approve": True},
        ).json()["sent"]

    issue("invoice", doc)
    assert (
        sent[-1]["to"] == a["invoice_email"]
        and cc in sent[-1]["cc"]
        and a["invoice_email"] not in sent[-1]["cc"]
    )
    before = len(sent)
    assert client.post(PORT + "/login", json={"email": cc}).is_success and len(sent) == before
    me, _ = sign(client, sent, a["invoice_email"])
    assert [d["number"] for d in me["documents"]] == [doc["number"]]
    assert cc not in str(me)

    def make(kind):
        return app.documents_store.create_pdf(
            kind,
            dict(
                customer=a["company_name"],
                customer_id=a["id"],
                job_id=job["id"],
                job_number=job["job_number"],
                items=[dict(description="Second opening", qty=1, rate=80)],
            ),
        )

    issue("estimate", make("estimate"))
    assert cc not in sent[-1]["cc"]
    app.calendar_store.update_job(job["id"], dict(invoice_email="local-site-ap@example.test"))
    issue("invoice", make("invoice"))
    assert sent[-1]["to"] == "local-site-ap@example.test" and cc not in sent[-1]["cc"]


def test_optional_desktop_exact_match_uses_distinct_names_without_relinking_books(client, ready):
    auth, local = ready
    crm = client.app.state.crm_store
    read_names(client, auth)
    crm.create_customer(dict(company_name="Other Co"))
    crm.create_customer(dict(company_name="other CO"))
    source = dict(source="desktop", include_names=True)
    plan = client.post(BASE + "/billing/preview", json=source).json()
    assert [(item["id"], item["match"]["how"]) for item in plan["items"]] == [
        (local["id"], "Exact company name")
    ]
    assert plan["unmatched_desktop"] == 1
    assert apply(client, source, plan, [local["id"]], [local["id"]]).json() == {"updated": 1}
    match = client.get(BASE + "/directory/customers", params={"local": local["id"]}).json()
    assert not match["linked_id"]
    assert crm.list_customers()[-1]["invoice_cc"] == "cc@example.test; finance@example.test"
