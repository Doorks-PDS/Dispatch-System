"""Drive real multi-request SOAP sessions against isolated Doorks data."""

import json
from xml.etree import ElementTree as ET

import pytest
from test_pds_desktop_matching_639 import (
    BASE,
    DAY,
    accept,
    begin,
    catalog,
    client,
    close,
    element,
    link,
    prepare,
    ready,
    response,
    send,
)
from test_pds_desktop_posting_640 import poll, respond


def seed(client, ready, tmp_path, kind, flavor="part"):
    auth, _ = ready
    catalog(client, auth)
    if kind == "parts":
        client.app.state.project_root = tmp_path
        (tmp_path / "parts_catalog.json").write_text(
            json.dumps(
                {
                    "items": [
                        dict(
                            id="test",
                            item_type=flavor,
                            part_number="Closer 950",
                            description="Heavy duty closer",
                            price="120.50",
                            supplier_rate=69,
                        )
                    ]
                }
            )
        )
        assert client.post(BASE + "/items/read", json={"confirm": True}).is_success
        ticket, _ = begin(client, auth)
        assert (
            accept(
                client,
                ticket,
                response(send(client, ticket), iteratorRemainingCount="0", statusSeverity="Info"),
            )
            == "100"
        )
        close(client, ticket)
    elif kind == "customers":
        client.app.state.crm_store.create_customer(
            dict(company_name="New Door Customer", email="new@example.test", address="1 Main")
        )
    elif kind == "vendors":
        folder = tmp_path / "pds_service_vendors"
        folder.mkdir(exist_ok=True)
        (folder / "records.json").write_text(json.dumps([dict(id="vnew", name="New Service Vendor")]))
    term = {
        "parts": "Closer 950",
        "suppliers": "Test Door",
        "vendors": "New Service",
        "customers": "New Door",
    }[kind]
    result = client.get(BASE + "/masters", params={"kind": kind, "term": term})
    assert result.is_success, result.text
    local = result.json()["items"][0]
    return auth, dict(
        local=local["id"],
        name=local["name"],
        kind=kind,
        revision=local["revision"],
        confirm=True,
        income_account="Sales" if kind == "parts" else "",
        expense_account="COGS" if flavor == "part" and kind == "parts" else "",
    )


def checks(sent, *, existing=False, bad_account=False):
    replies = ET.Element("QBXMLMsgsRs")
    for q in sent:
        rs = response(q, statusSeverity="Info")
        target = q.findtext("FullName")
        if target:
            typ = {"Sales": "Income", "COGS": "CostOfGoodsSold", "Stock": "OtherCurrentAsset"}[target]
            element(
                rs,
                "AccountRet",
                dict(
                    Name=target,
                    ListID="ID-" + target,
                    AccountType="Bank" if bad_account else typ,
                    IsActive="true",
                ),
            )
        elif existing and q == sent[0]:
            element(
                rs,
                q.tag.replace("QueryRq", "Ret"),
                dict(ListID="existing", Name="Prior match", IsActive="false"),
            )
        replies.append(rs)
    return replies


@pytest.mark.parametrize(
    "kind,flavor,entity",
    [
        ("customers", "", "Customer"),
        ("suppliers", "", "Vendor"),
        ("vendors", "", "Vendor"),
        ("parts", "service", "ItemService"),
        ("parts", "part", "ItemNonInventory"),
        ("parts", "inventory", "ItemInventory"),
    ],
)
def test_real_master_roundtrip(client, ready, tmp_path, kind, flavor, entity):
    auth, payload = seed(client, ready, tmp_path, kind, "part" if flavor == "inventory" else flavor)
    if flavor == "inventory":
        payload.update(inventory=True, asset_account="Stock")
    api = BASE + "/masters"
    assert client.post(api, json=payload, headers={"office-role": "office"}).status_code == 403
    assert client.post(api, json=dict(payload, confirm=False)).status_code == 422
    assert client.post(api, json=dict(payload, revision="0" * 64)).status_code == 409
    assert client.post(api, json=payload).json() == {"status": "queued"}
    assert client.post(api, json=payload).json() == {"status": "queued"}
    ticket, progress = begin(client, auth)
    assert progress == "90"
    lookup = poll(client, ticket)
    assert lookup[0].findtext("ActiveStatus") == "All"
    assert respond(client, ticket, checks(lookup)) == "80"
    add = poll(client, ticket)[0]
    assert add.tag == entity + "AddRq" and add[0].findtext("Name") == payload["name"]
    if kind == "parts":
        item = add[0]
        values = item if flavor == "inventory" else item[0 + 1]
        assert values.findtext("SalesPrice" if flavor != "service" else "Price") == "120.50"
        if flavor != "service":
            assert values.findtext("PurchaseCost") == "69"
        if flavor == "inventory":
            assert (
                values.findtext("AssetAccountRef/ListID") == "ID-Stock"
                and values.find("QuantityOnHand") is None
            )
    assert poll(client, ticket) is None
    rs = response(add, statusSeverity="Info")
    element(rs, entity + "Ret", dict(Name=payload["name"], ListID="new-list-id", IsActive="true"))
    assert accept(client, ticket, rs) == "100"
    assert accept(client, ticket, rs) == "100"
    close(client, ticket)
    assert (
        client.get(api, params=dict(kind=kind, term=payload["name"])).json()["items"][0]["status"]
        == "linked"
    )
    ticket, progress = begin(client, auth)
    assert progress == "100"
    close(client, ticket)


@pytest.mark.parametrize(
    "failure", ["duplicate", "account", "changed", "lost", "rejected", "wrong_receipt"]
)
def test_quarantine_and_retry(client, ready, tmp_path, failure):
    auth, payload = seed(client, ready, tmp_path, "parts")
    url = BASE + "/masters"
    assert client.post(url, json=payload).is_success
    ticket, _ = begin(client, auth)
    q = poll(client, ticket)
    progress = respond(
        client, ticket, checks(q, existing=failure == "duplicate", bad_account=failure == "account")
    )
    if failure in ("duplicate", "account"):
        assert progress == "100" and not poll(client, ticket)
    else:
        if failure == "changed":
            file = tmp_path / "parts_catalog.json"
            file.write_text(file.read_text().replace("120.50", "144.00"))
        add = poll(client, ticket)
        if failure == "changed":
            assert add is None
        elif failure != "lost":
            rs = response(add[0], statusSeverity="Error" if failure == "rejected" else "Info")
            if failure == "rejected":
                rs.set("statusCode", "3100")
            else:
                rs.set("requestID", "unrelated-receipt")
            assert accept(client, ticket, rs) == "100"
    close(client, ticket)
    assert begin(client, auth)[1] == "100"
    status = client.get(url, params={"kind": "parts"}).json()["recent"][0]["state"]
    assert (
        status
        == {
            "duplicate": "blocked",
            "account": "blocked",
            "changed": "blocked",
            "lost": "issued",
            "wrong_receipt": "issued",
            "rejected": "rejected",
        }[failure]
    )


def test_invoice_payment_balance_roundtrip(client, ready):
    auth, customer = ready
    catalog(client, auth)
    link(client, "customers", customer["id"])
    number = prepare(client, "invoice")
    path = BASE + "/numbers/invoice/" + number
    check = client.post(path + "/check", json={"reference": "006240"}).json()
    ticket, _ = begin(client, auth)
    rs = response(send(client, ticket))
    fields = {
        "TxnDate": DAY,
        "CustomerRef": {"ListID": "cu1"},
        "RefNumber": "006240",
        "TxnID": "t-104",
        "Subtotal": "100",
        "SalesTaxTotal": "7.75",
    }
    element(rs, "InvoiceRet", fields)
    assert accept(client, ticket, rs) == "100"
    close(client, ticket)
    assert client.post(path + "/confirm", json={"check_id": check["id"]}).is_success
    payload = dict(
        number=number,
        confirm=True,
        pay_url="https://connect.intuit.com/portal/app/CommerceNetwork/view/qa-specific",
    )
    assert (
        client.post(
            BASE + "/portal-invoice", json=dict(payload, pay_url="https://example.test/payment")
        ).status_code
        == 422
    )
    assert client.post(BASE + "/portal-invoice", json=payload).is_success
    for balance, party, payment in [("57.75", "cu1","50.00"), ("0.00", "cu1","50.00"), ("0.00","cu1","107.75"), ("0.00", "other","107.75")]:
        ticket, progress = begin(client, auth)
        query = send(client, ticket)
        assert query.findtext("TxnID") == "t-104" and query.findtext("IncludeLinkedTxns") == "true"
        rs = response(query, statusSeverity="Info")
        ret = element(
            rs, "InvoiceRet", dict(fields, BalanceRemaining=balance, CustomerRef={"ListID": party})
        )
        # Repeated links in a single invoice response must count only once.
        for _ in range(2):
            element(ret, "LinkedTxn", dict(TxnID="receipt-1", TxnType="ReceivePayment", TxnDate=DAY, Amount="-"+payment))
        assert accept(client, ticket, rs) == "100"
        close(client, ticket)
        rec = json.loads((client.app.state.data_dir / "pds_quickbooks_desktop.json").read_text())["items"]
        saved = next(iter(rec["portal_invoices"].values()))
        assert saved["balance"] == (balance if party == "cu1" else None)
        assert saved["payments"] == ([dict(date=DAY, amount=payment)] if party == "cu1" else [])
        from types import SimpleNamespace
        from app.services import pds_customer_portal as portal

        doc = client.app.state.documents_store.get_document(number + ".pdf")
        from app.services.pds_paid_invoices import paid_records
        office = SimpleNamespace(app=client.app, session={'active_platform':'pds'},
                state=SimpleNamespace(auth_user={'id':'office'}, auth_role='office'))
        paid = paid_records(office)
        assert bool(paid) == (balance=='0.00' and payment=='107.75' and party=='cu1')
        if paid:
            assert (paid[0]['local'], paid[0]['number'], paid[0]['amount'])==(number,'006240','107.75')
            office.state.auth_role='tech'
            assert paid_records(office)==[]
        public = portal.invoice_data(SimpleNamespace(app=client.app), doc, customer["id"])
        if party == "cu1":
            assert public["balance"] == balance and public["payments"] == saved["payments"]
            assert public["pay_url"] == (payload["pay_url"] if balance == "57.75" else "")
        else:
            assert not public


def test_future_customer_policy_excludes_old_records_handles_collisions_and_disable(
    client, ready, tmp_path
):
    auth, payload = seed(client, ready, tmp_path, "customers")
    cfg = dict(kind="customers", enabled=True, previous="", confirm=True)
    url = BASE + "/master-policy"
    assert client.post(url, json=cfg, headers={"office-role": "tech"}).status_code == 403
    assert client.post(url, json=dict(cfg, confirm=False)).status_code == 422
    rule = client.post(url, json=cfg).json()
    assert rule["enabled"] and client.post(url, json=cfg).status_code == 409
    crm = client.app.state.crm_store
    for name in ("A Future Door", "B Future Door", "Same Company LLC", "Same Company Inc"):
        crm.create_customer(dict(company_name=name))
    ticket, progress = begin(client, auth)
    assert progress == "90"
    probes = poll(client, ticket)
    assert probes[0].findtext("NameFilter/Name") == "A Future Door"
    assert respond(client, ticket, checks(probes)) == "80"
    add = poll(client, ticket)[0]
    rs = response(add, statusSeverity="Info")
    element(rs, "CustomerRet", dict(ListID="c-future", Name="A Future Door"))
    assert accept(client, ticket, rs) == "90"
    probes = poll(client, ticket)
    assert probes[0].findtext("NameFilter/Name") == "B Future Door"
    disable = client.post(url, json=dict(cfg, enabled=False, previous=rule["revision"]))
    assert disable.is_success
    # Disabling after the read-only probes were sent must never issue a new Add.
    respond(client, ticket, checks(probes))
    assert poll(client, ticket) is None
    close(client, ticket)
    recent = client.get(BASE + "/masters?kind=customers").json()["recent"]
    assert {r["name"] for r in recent} == {
        "A Future Door",
        "B Future Door",
        "Same Company LLC",
        "Same Company Inc",
    }
    assert {r["state"] for r in recent if "Same Company" in r["name"]} == {"blocked"}
    crm.create_customer(dict(company_name="After disabled"))
    assert begin(client, auth)[1] == "100"


def test_automatic_inventory_and_service_use_distinct_accounts(client, ready, tmp_path):
    auth, _ = seed(client, ready, tmp_path, "parts")
    url = BASE + "/master-policy"
    cfg = dict(
        kind="parts",
        enabled=True,
        previous="",
        confirm=True,
        inventory=True,
        income_account="Sales",
        expense_account="COGS",
    )
    assert client.post(url, json=cfg).status_code == 422
    result = client.post(url, json=dict(cfg, asset_account="Stock"))
    assert result.is_success, result.text
    path = tmp_path / "parts_catalog.json"
    file = json.loads(path.read_text())
    file["items"] += [
        dict(id="new-door", item_type="part", part_number="Door 1", price="14", supplier_rate="8"),
        dict(id="new-labor", item_type="service", part_number="Service A", price="120"),
    ]
    path.write_text(json.dumps(file))
    ticket, _ = begin(client, auth)
    for typ, name, page in [("ItemInventory", "Door 1", "90"), ("ItemService", "Service A", "100")]:
        probes = poll(client, ticket)
        assert len(probes) == (4 if typ == "ItemInventory" else 2)
        assert respond(client, ticket, checks(probes)) == "80"
        add = poll(client, ticket)[0]
        assert add.tag == typ + "AddRq"
        rs = response(add, statusSeverity="Info")
        element(rs, typ + "Ret", dict(ListID="id-" + typ, Name=name))
        assert accept(client, ticket, rs) == page
    close(client, ticket)


def test_automatic_sessions_are_bounded_and_resume(client, ready, tmp_path):
    auth, _ = seed(client, ready, tmp_path, "customers")
    assert client.post(
        BASE + "/master-policy", json=dict(kind="customers", enabled=True, confirm=True, previous="")
    ).is_success
    for i in range(17):
        client.app.state.crm_store.create_customer(dict(company_name=f"New Branch {i:02}"))
    for size in (15, 2):
        ticket, _ = begin(client, auth)
        for i in range(size):
            probes = poll(client, ticket)
            assert respond(client, ticket, checks(probes)) == "80"
            add = poll(client, ticket)[0]
            name = add[0].findtext("Name")
            rs = response(add, statusSeverity="Info")
            element(rs, "CustomerRet", dict(ListID="customer-" + name[-2:], Name=name))
            assert accept(client, ticket, rs) == ("100" if i == size - 1 else "90")
        close(client, ticket)
    assert begin(client, auth)[1] == "100"


def test_approved_item_with_short_name_reused_on_later_document(client, ready, tmp_path):
    from types import SimpleNamespace
    from app.services import (
        pds_desktop_directory as directory,
        pds_desktop_items as items,
        pds_desktop_references as refs,
    )

    auth, payload = seed(client, ready, tmp_path, "parts")
    payload["name"] = "QBD Short Alias"
    assert client.post(BASE + "/masters", json=payload).is_success
    ticket, _ = begin(client, auth)
    assert respond(client, ticket, checks(poll(client, ticket))) == "80"
    add = poll(client, ticket)[0]
    rs = response(add, statusSeverity="Info")
    element(rs, "ItemNonInventoryRet", dict(ListID="item-alias", Name=payload["name"]))
    assert accept(client, ticket, rs) == "100"
    close(client, ticket)
    req = SimpleNamespace(
        app=client.app,
        state=SimpleNamespace(auth_user={"id": "d"}, auth_role="office_admin"),
        session={"active_platform": "pds"},
    )
    alias = refs.catalog_aliases(req, [{"id": "test", "part_number": "Closer 950"}])
    assert alias["test"][0]["list_id"] == "item-alias"
    record = refs.profile(req)
    for kind in ("invoice", "supplier_po"):
        lines = [dict(local_id="test", description="Different from saved item name")]
        with directory.connection(req) as db:
            items.suggestions(db, record, {"items": {}}, kind, lines)
        assert lines[0]["match"]["id"] == "item-alias"


def test_confirmed_invoice_enrolls_for_balance_without_a_payment_link(client, ready, monkeypatch):
    auth, customer = ready
    catalog(client, auth)
    link(client, "customers", customer["id"])
    number = prepare(client, "invoice")
    path = BASE + "/numbers/invoice/" + number
    check = client.post(path + "/check", json={"reference": "006241"}).json()
    ticket, _ = begin(client, auth)
    rs = response(send(client, ticket))
    element(
        rs,
        "InvoiceRet",
        dict(
            TxnDate=DAY,
            CustomerRef={"ListID": "cu1"},
            RefNumber="006241",
            TxnID="t-auto",
            Subtotal="100",
            SalesTaxTotal="7.75",
        ),
    )
    assert accept(client, ticket, rs) == "100"
    close(client, ticket)
    assert client.post(path + "/confirm", json={"check_id": check["id"]}).is_success
    monkeypatch.setenv("PDS_CUSTOMER_PORTAL_ORIGIN", "https://portal.example.test")
    ticket, progress = begin(client, auth)
    assert progress == "90"
    read = send(client, ticket)
    assert read.tag == "InvoiceQueryRq" and read.findtext("TxnID") == "t-auto"


def test_sales_lead_to_desktop_customer_without_reentering_or_converting_ticket(client, ready, tmp_path):
    from app.services.calendar_store import CalendarStore

    auth, _ = ready
    catalog(client, auth)
    calendar = client.app.state.calendar_store = CalendarStore(tmp_path)
    lead = calendar.create_job(
        dict(
            kind="sales_lead",
            date=DAY,
            customer="Prospect & Co",
            email="manager@example.test",
            contact="Site Manager",
            address="15 Site Ave",
            phone="555-1234",
        )
    )
    url = BASE + "/lead-customer/" + lead["id"]
    assert client.get(url, headers={"office-role":"office"}).status_code == 200
    for role in ("tech", "lead", "hybrid"):
        assert client.get(url, headers={"office-role":role}).status_code == 403
    before = client.get(url).json()
    assert (
        before["company"] == "Prospect & Co"
        and before["customer_id"] == ""
        and before["address"] == "15 Site Ave"
    )
    payload = dict(
        revision=before["revision"],
        customer_id="",
        create=True,
        account_name="Prospect & Co",
        qb_name="Prospect & Co",
        billing_email="ap-prospect@example.test",
        billing_address="2 Billing Ave",
        phone="555-2345",
        confirm=True,
    )
    assert client.post(url, json=payload, headers={"office-role": "tech"}).status_code == 403
    post = client.post(url, json=payload)
    assert post.is_success, post.text
    customer = post.json()["customer_id"]
    assert customer and post.json()["status"] == "queued"
    assert client.post(url, json=payload).json() == post.json()
    job = calendar.get_job(lead["id"])
    assert (
        job["customer_id"] == customer and job["kind"] == "sales_lead" and job["address"] == "15 Site Ave"
    )
    crm = [r for r in client.app.state.crm_store.list_customers() if r["company_name"] == "Prospect & Co"]
    assert len(crm) == 1 and crm[0]["invoice_email"] == "ap-prospect@example.test" and not crm[0]["email"]
    ticket, _ = begin(client, auth)
    assert respond(client, ticket, checks(poll(client, ticket))) == "80"
    add = poll(client, ticket)[0]
    assert add.tag == "CustomerAddRq" and add[0].findtext("BillAddress/Addr1") == "2 Billing Ave"
    assert add[0].findtext("Email") == "ap-prospect@example.test"
    rs = response(add, statusSeverity="Info")
    element(rs, "CustomerRet", dict(ListID="prospect-qb-id", Name="Prospect & Co"))
    assert accept(client, ticket, rs) == "100"
    close(client, ticket)
    assert client.get(url).json()["linked"]
    assert (
        client.get(BASE + "/directory/customers", params=dict(local=customer)).json()["linked_id"]
        == "prospect-qb-id"
    )


def test_lead_select_existing_duplicate_name_and_changed_lead(client, ready, tmp_path):
    from app.services.calendar_store import CalendarStore

    auth, customer = ready
    catalog(client, auth)
    calendar = client.app.state.calendar_store = CalendarStore(tmp_path)
    lead = calendar.create_job(
        dict(kind="sales_lead", date=DAY, customer=customer["company_name"], address="1 Field")
    )
    url = BASE + "/lead-customer/" + lead["id"]
    view = client.get(url).json()
    payload = dict(
        revision=view["revision"],
        create=True,
        customer_id="",
        account_name=customer["company_name"],
        qb_name=customer["company_name"],
        confirm=True,
    )
    assert client.post(url, json=payload).status_code == 409
    payload.update(create=False, customer_id=customer["id"])
    calendar.update_job(lead["id"], {"address": "2 Field"})
    assert client.post(url, json=payload).status_code == 409
    payload["revision"] = client.get(url).json()["revision"]
    done = client.post(url, json=payload)
    assert done.is_success and done.json()["status"] == "needs_match"
    assert calendar.get_job(lead["id"])["customer_id"] == customer["id"]
    assert begin(client, auth)[1] == "100"


def test_link_existing_part_from_parts_list(client, ready, tmp_path):
    auth, local = seed(client, ready, tmp_path, 'parts')
    assert client.post(BASE+'/items/read', json={'confirm': True}).is_success
    ticket,_ = begin(client,auth)
    rs = response(send(client,ticket),iteratorRemainingCount='0',statusSeverity='Info')
    element(rs,'ItemNonInventoryRet',{'ListID':'qb-950','FullName':'Hardware:Closer 950'})
    assert accept(client,ticket,rs)=='100'
    close(client,ticket)
    url=BASE+'/parts/test/match'
    result=client.get(url,params={'term':'950'}).json()
    assert result['items'][0]['id']=='qb-950' and result['previous']==''
    payload=dict(local=local['local'],remote='qb-950',run=result['run'],revision=result['revision'],previous='')
    assert client.post(BASE+'/parts/link',json=payload,headers={'office-role':'tech'}).status_code==403
    assert client.post(BASE+'/parts/link',json={**payload,'revision':'0'*64}).status_code==409
    assert client.post(BASE+'/parts/link',json=payload).is_success
    assert client.get(url).json()['previous']=='qb-950'
    part=client.get(BASE+'/masters',params={'kind':'parts','term':'950'}).json()['items'][0]
    assert part['status']=='linked' and 'Hardware:Closer 950' in part['detail']

def test_inventory_uses_verified_chart_numbers(client, ready, tmp_path):
    auth, payload = seed(client, ready, tmp_path, "parts")
    payload.update(inventory=True, income_account="4100", expense_account="5000", asset_account="1205")
    assert client.post(BASE + "/masters", json=payload).json() == {"status": "queued"}
    ticket, _ = begin(client, auth)
    lookup = poll(client, ticket)
    replies = checks(lookup)
    for query, reply in zip(lookup[1:], list(replies)[1:]):
        assert query.findtext("ActiveStatus") == "ActiveOnly"
        for number, kind in (("4100", "Income"), ("5000", "CostOfGoodsSold"), ("1205", "OtherCurrentAsset")):
            element(reply, "AccountRet", dict(Name="Ledger " + number, AccountNumber=number, AccountType=kind, ListID="ID-" + number))
    assert respond(client, ticket, replies) == "80"
    add = poll(client, ticket)[0].find("ItemInventoryAdd")
    assert add.findtext("IncomeAccountRef/ListID") == "ID-4100"
    assert add.findtext("COGSAccountRef/ListID") == "ID-5000"
    assert add.findtext("AssetAccountRef/ListID") == "ID-1205"
