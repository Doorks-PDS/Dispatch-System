"""Verify Business Hub summaries with temporary PDS and SDC records and check field-role isolation."""

import json
from io import BytesIO
from urllib.parse import urlsplit

from browser_field_scope_797 import login
from browser_moses_office_662 import FIXTURE_SERVER, run_fixture
from browser_moses_roles_695 import SEED
from playwright.sync_api import expect, sync_playwright
from pypdf import PdfReader

CUSTOMER = "North Terrace Center"
SUPPLIER = "Pacific Hardware Supply"
DATE = "2026-12-29"
SITE = "1428 Palm Avenue, San Diego, CA"
SECTIONS = ("Estimates", "Invoices", "Purchase Orders")


def seed(api, base):
    def create(path, data):
        response = api.post(base + path, data=data)
        assert response.ok, (path, response.text())
        return response.json()

    def verify_pdf(path, total):
        response = api.get(base + path)
        assert response.ok and response.body().startswith(b"%PDF-"), path
        pdf = PdfReader(BytesIO(response.body()))
        text = "\n".join(p.extract_text() for p in pdf.pages)
        assert total in text, (path, text[-250:])

    job = create(
        "/calendar/jobs", {"kind": "dispatch", "customer": CUSTOMER, "date": DATE, "address": SITE}
    )["job"]
    common = {"job_id": job["id"], "customer": CUSTOMER, "date": DATE}
    results = {}
    for kind, qty, amount in (("estimate", 2, "$1,246.67"), ("invoice", 1, "$979.99")):
        # Labor, travel and fuel are non-taxable. Tax only the hardware.
        items = [
            {
                "kind": "part",
                "code": "DC-824",
                "description": "Heavy-duty surface closer",
                "qty": qty,
                "rate": 247.50,
                "taxable": True,
            },
            {
                "kind": "labor",
                "code": "LABOR",
                "description": "Installation labor",
                "qty": 2.5,
                "rate": 175,
                "taxable": False,
            },
            {
                "kind": "service",
                "code": "TRIP",
                "description": "Service call",
                "qty": 1,
                "rate": 175,
                "taxable": False,
            },
            {
                "kind": "service",
                "code": "FUEL",
                "description": "Fuel surcharge",
                "qty": 1,
                "rate": 20,
                "taxable": False,
            },
            {
                "kind": "part",
                "code": "BK-380",
                "description": "Parallel arm bracket",
                "qty": 2,
                "rate": 37.50,
                "taxable": True,
            },
        ]
        work = (
            "Furnish and install new door closers at the north entry."
            if kind == "estimate"
            else "Replaced the north entry door closer and adjusted the closing speed."
        )
        doc = create(
            "/documents/" + kind,
            dict(
                **common,
                address=SITE,
                service_address=SITE,
                job_number=job["job_number"],
                work=work,
                terms="Net 30",
                po_number="NT-2918",
                completed_by="Jordan Cole",
                tax_rate=7.75,
                items=items,
            ),
        )["doc"]
        verify_pdf(doc["download_url"], amount)
        results[kind.title() + "s"] = (doc["number"], amount, "BK-380", "Parallel arm bracket", 5)
        # A second record makes filtering mistakes visible.
        create(
            "/documents/" + kind,
            {
                "customer": "Oak Landing",
                "address": "420 South Road, Carlsbad, CA",
                "completed_by": "Casey Miller",
                "date": DATE,
                "terms": "Net 30",
                "tax_rate": 0,
                "items": [
                    {
                        "kind": "labor",
                        "code": "ADJ-1",
                        "description": "Align west lobby door",
                        "qty": 1,
                        "rate": 175,
                        "taxable": False,
                    }
                ],
            },
        )
    supplier = create("/pds-purchase-orders/suppliers", {"data": {"name": SUPPLIER}})["item"]
    lines = [
        {"item": "DC-824", "description": "Heavy-duty surface closer", "quantity": 2, "rate": 132.50},
        {"item": "DH-905", "description": "Ball bearing hinge", "quantity": 3, "rate": 14},
        {"item": "PS-29", "description": "Pair of mounting plates", "quantity": 2, "rate": 24},
        {"item": "TH-973", "description": "Threshold sweep", "quantity": 1, "rate": 15},
    ]
    po = create(
        "/pds-purchase-orders",
        {
            "data": dict(
                **common,
                work_order=job["job_number"],
                work_order_number=job["job_number"],
                service_address=SITE,
                vendor=SUPPLIER,
                supplier_id=supplier["id"],
                status="Ordered",
                line_items=json.dumps(lines),
                tax="28.68",
                shipping="14.00",
                total="412.68",
            )
        },
    )
    verify_pdf("/pds-purchase-orders/" + po["id"] + "/document.pdf", "$412.68")
    results["Purchase Orders"] = (po["po_number"], "$412.68", "TH-973", "Threshold sweep", 4)
    create(
        "/pds-purchase-orders",
        {
            "data": {
                "vendor": "West Parts",
                "status": "Draft",
                "quantity": 3,
                "description": "Pivot cover",
                "unit_cost": 20,
                "total": 60,
            }
        },
    )
    return results


def go_to_hub(page, base):
    page.goto(base + "/ui")
    page.locator("#navEstimateInvoice").evaluate("b=>b.click()")
    expect(page.locator("#pdsBusinessCards")).to_be_visible()


def fits(node):
    dimensions = node.evaluate("""el=>{const box=el.getBoundingClientRect();
      return [Math.round(box.left), Math.round(box.right), window.innerWidth, el.clientWidth, el.scrollWidth]}""")
    left, right, viewport, client, scroll = dimensions
    assert left >= -1 and right <= viewport + 1 and scroll <= client + 1, (
        dimensions,
        node.inner_text()[:120],
    )


def capture(card, path):
    # Let transient feedback close and capture the real controls with assistants enabled.
    if card.page.viewport_size["width"] < 720:
        expect(card.page.locator("#doorks-operation-feedback")).to_be_hidden()
    card.evaluate("el=>el.scrollIntoView({block:'center',behavior:'instant'})")
    card.screenshot(path=path)


def check_office(ctx, base, data, role, screenshots):
    page = ctx.new_page()
    errors, mutations, downloads = [], [], []
    page.on("pageerror", lambda err: errors.append(str(err)))

    def watch(req):
        path = urlsplit(req.url).path
        if path.startswith(("/documents", "/pds-purchase-orders")):
            if req.method in {"POST", "PUT", "PATCH", "DELETE"}:
                mutations.append((req.method, path))
            elif "/download/" in path or path.endswith(".pdf"):
                downloads.append(path)

    page.on("request", watch)
    for group in SECTIONS:
        go_to_hub(page, base)
        page.locator("#pdsBusinessCards").get_by_text(group, exact=True).click()
        purchase = group == "Purchase Orders"
        search = page.locator("#upoSearch" if purchase else "#doc_list_search")
        listings = page.locator("#upoList" if purchase else "#workspaceBody")
        number, amount, code, label, line_count = data[group]
        summaries = listings.locator(".hub-summary")
        expect(summaries).to_have_count(2)
        search.fill("missing-hardware-824")
        expect(summaries).to_have_count(0)
        for value in (number, code.lower(), label.lower(), SUPPLIER if purchase else CUSTOMER):
            search.fill(value)
            expect(summaries).to_have_count(1)
            expect(summaries.locator(".hub-summary-total")).to_contain_text(amount)
            if value in (code.lower(), label.lower()):
                # Results matching a folded line must show that item without another click.
                expect(summaries.locator(".hub-line-match:visible")).to_contain_text(label)
        foot = summaries.locator(".hub-summary-foot")
        expect(foot).to_contain_text(
            {"Estimates": "$44.17", "Invoices": "$24.99", "Purchase Orders": "$28.68"}[group]
        )
        if purchase:
            expect(foot).to_contain_text("$14.00")
        else:
            expect(summaries).to_contain_text("2.5")
            expect(summaries).to_contain_text("$437.50")
            scope = summaries.locator(".hub-summary-scope")
            scope.locator("summary").click()
            expect(scope).to_contain_text("north entry")
            scope.locator("summary").click()

        expect(summaries).to_contain_text("Heavy-duty surface closer")
        expect(summaries).to_contain_text("Ball bearing hinge" if purchase else "Installation labor")
        more = summaries.locator(".hub-summary-more > summary")
        expect(more).to_be_visible()
        card = summaries.locator("xpath=..")
        expect(card).to_contain_text(number)
        for node in (summaries, card):
            fits(node)
        viewport = "phone" if role == "office" else "desktop"
        stem = group.replace(" ", "-").lower() + "-" + viewport
        if screenshots:
            capture(card, screenshots / (stem + ".png"))
        more.click()
        expect(summaries.locator(".hub-summary-line:visible")).to_have_count(line_count)
        expect(summaries).to_contain_text(label)
        for node in (summaries, card):
            fits(node)
        if screenshots:
            capture(card, screenshots / (stem + "-expanded.png"))
        # Test hit targets without printing, sending or modifying a document.
        card.locator(".pds-ticket-print").click(trial=True)
        more.click()
        expect(summaries.locator(".hub-summary-line:visible")).to_have_count(3)
        card.get_by_role("button", name="Edit", exact=True).click(trial=True)
        if purchase:
            card.get_by_role("button", name="View PO", exact=True).click()
            expect(page.locator("#upoDetailsTitle")).to_contain_text(number)
            page.locator("#upoDetailsClose").click()
        else:
            card.get_by_role("link", name="Open", exact=True).click(trial=True)
            card.get_by_role("button", name="Email", exact=True).click(trial=True)
        assert len(ctx.pages) == 1 and not downloads and not mutations and not errors, (
            downloads,
            mutations,
            errors,
        )
    page.close()
    print(
        role,
        "PDF amounts, code and line searches, inline expansion, layout, preserved controls and read-only lookup passed.",
        flush=True,
    )


def check_field(ctx, base, data):
    page = ctx.new_page()
    go_to_hub(page, base)
    expect(page.locator("#navEstimateInvoice")).to_contain_text("Tech Hub")
    expect(page.locator(".hub-summary")).to_have_count(0)
    hub = page.locator("#pdsBusinessCards")
    for name in SECTIONS:
        expect(hub.get_by_text(name, exact=True)).to_have_count(0)
    for kind in ("estimate", "invoice"):
        assert ctx.request.get(base + "/documents?type=" + kind + "&hub_summary=1").status == 403
    orders = ctx.request.get(base + "/pds-purchase-orders?hub_summary=1")
    assert orders.status in (200, 403)
    if orders.ok:
        assert all("hub_summary" not in item and "total" not in item for item in orders.json()["items"])
        assert "132.5" not in orders.text() and "412.68" not in orders.text()
    for row in data.values():
        expect(hub).not_to_contain_text(row[1])
    print(
        "Tech Hub hides document controls and priced summaries. Field requests cannot retrieve prices.",
        flush=True,
    )


def check_imports(ctx, base):
    """Imported amounts stay distinct from internal costs and missing values."""
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    external = [
        dict(id="ext1", source="external", document_type="estimate", document_number="EXT-1",
             extracted=dict(cost="94.00", total="172.50", customer="Oak Court", scope="Replace pivot")),
        dict(id="ext2", source="external", document_type="estimate", document_number="EXT-2",
             extracted=dict(cost="49.00")),
    ]
    lines = [dict(item="AX-" + str(i), description="Panel " + str(i), quantity=1, amount="30.00")
             for i in range(1, 6)]
    estimate = dict(number="Q519", customer="Office sample", total="150.00", lines=lines)
    order = dict(id="Q610", po_number="Q610", supplier="Office sample", total="150.00", lines=lines)
    page.route("**/document-vault/pds?**", lambda route: route.fulfill(json={
        "items": external if "document_type=estimate" in route.request.url else []
    }))
    page.route("**/pds-quickbooks/desktop/estimates", lambda route: route.fulfill(json={"items": [estimate]}))
    page.route("**/pds-purchase-orders?payables=true", lambda route: route.fulfill(json={
        "items": [{"id": "Q610", "desktop_order": order}]
    }))
    go_to_hub(page, base)
    hub = page.locator("#pdsBusinessCards")
    hub.get_by_text("Estimates", exact=True).click()
    search = page.locator("#doc_list_search")
    search.fill("Oak Court")
    row = page.locator(".pds-external-ref")
    expect(row.locator(".hub-summary-total")).to_have_text("$172.50")
    expect(row.locator(".hub-summary-foot")).to_have_text("Our cost $94.00")
    search.fill("EXT-2")
    expect(row.locator(".hub-summary-total")).to_have_text("Total unavailable")
    search.fill("AX-5")
    expect(page.locator(".hub-line-match:visible")).to_contain_text("Panel 5")
    page.locator(".hub-summary-more > summary").click()
    expect(page.locator(".hub-line-name:visible")).to_have_text([line["description"] for line in lines])
    page.get_by_role("button", name="← Business Hub", exact=True).click()
    hub.get_by_text("Invoices", exact=True).click()
    expect(page.locator("#doc_list_search")).to_have_value("")
    page.get_by_role("button", name="← Business Hub", exact=True).click()
    hub.get_by_text("Purchase Orders", exact=True).click()
    page.locator("summary").filter(has_text="QuickBooks purchase orders").first.click()
    page.get_by_label("Search QuickBooks purchase orders").fill("AX-5")
    po = page.locator(".pds-breakdown-ticket")
    expect(po.locator(".hub-summary-total")).to_have_text("$150.00")
    expect(po.locator(".hub-line-match")).to_contain_text("Panel 5")
    po.get_by_role("button", name="View order details").click(trial=True)
    assert not errors, errors
    page.close()
    print("Imported references, missing prices, QuickBooks lines and cross-tab search passed.", flush=True)


def check_sdc(ctx, base, screenshots):
    assert ctx.request.post(base + "/platforms/switch", data={"platform": "sdc"}).ok
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    for group in SECTIONS:
        purchase = group == "Purchase Orders"
        kind = "purchase_orders" if purchase else "estimates_invoices"
        fields = (
            {"vendor": "Cane & Wood Supply", "total": "215.00"}
            if purchase
            else {
                "document_type": group[:-1],
                "tax_amount": "58.13",
                "amount": "808.13",
                "terms": "Net 30",
            }
        )
        fields.update(
            {
                "customer": "Hillside Studio",
                "date": DATE,
                "status": "Draft",
                "line_items": json.dumps(
                    [
                        {
                            "item": "SDC-PANTRY",
                            "description": "Rattan cane roll" if purchase else "Rattan pantry door",
                            "quantity": 1,
                            "rate": 215 if purchase else 750,
                            "taxable": True,
                        }
                    ]
                ),
            }
        )
        response = ctx.request.post(base + "/workspaces/sdc/" + kind, data={"data": fields})
        assert response.ok, response.text()
        page.goto(base + "/ui")
        page.locator("#sdcOfficeNav").get_by_text("Business Hub", exact=True).evaluate("b=>b.click()")
        page.locator("#businessHubActions").get_by_text(group, exact=True).click()
        search = page.locator("#upoSearch" if purchase else "#wedSearch")
        summary = page.locator("#workspaceBody .hub-summary")
        expect(summary).to_have_count(1)
        search.fill("SDC-PANTRY")
        expect(summary.locator(".hub-summary-total")).to_contain_text("$215.00" if purchase else "$808.13")
        expect(summary).to_contain_text("Rattan")
        card = summary.locator("xpath=..")
        for width in (1280, 390):
            page.set_viewport_size({"width": width, "height": 850})
            fits(card)
            fits(summary)
            if screenshots:
                capture(
                    card,
                    screenshots
                    / ("sdc-" + kind + "-" + group.lower().replace(" ", "-") + "-" + str(width) + ".png"),
                )
        search.fill("DC-824")
        expect(summary).to_have_count(0)
        page.set_viewport_size({"width": 1280, "height": 850})
    assert not errors, errors
    print("SDC Business Hub shows its own saved estimates, invoices and PO pricing.", flush=True)


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
        expect.set_options(timeout=15000)
        for role, width in (("office_admin", 1400), ("office", 390), ("tech", 390)):
            ctx = browser.new_context(viewport={"width": width, "height": 900})
            ctx.set_default_timeout(20000)
            ctx.set_default_navigation_timeout(60000)
            login(ctx, base, role)
            if role == "office_admin":
                data = seed(ctx.request, base)
            if role == "tech":
                check_field(ctx, base, data)
            else:
                check_office(ctx, base, data, role, screenshots)
                if role == "office_admin":
                    check_imports(ctx, base)
                    check_sdc(ctx, base, screenshots)
            ctx.close()
        browser.close()


if __name__ == "__main__":
    run_fixture(FIXTURE_SERVER.replace("uvicorn.run", SEED + "\nuvicorn.run"), check)
