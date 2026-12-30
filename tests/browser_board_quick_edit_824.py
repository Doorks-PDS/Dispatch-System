"""Edit a quoted invoice and resume a partially checked estimate in a disposable workspace."""
import re

from playwright.sync_api import expect, sync_playwright
from browser_moses_billing_board_725 import SERVER, SETUP, TEST_PASSWORD, TEST_PIN, run_fixture


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
        ctx = browser.new_context(viewport={"width": 1320, "height": 890})
        api = ctx.request
        board = base + "/moses-action-center/pds/billing-board"

        def post(endpoint, **fields):
            response = api.post(endpoint, data=fields)
            assert response.ok, response.text()
            return response.json()

        def row(customer):
            return next(r for r in api.get(board).json()["rows"] if r["customer"] == customer)

        def prepare(customer, **fields):
            item = row(customer)
            url = board + "/" + item["kind"] + "/" + item["job_id"]
            post(url + "/prepare", revision=item["revision"], **fields)

        post(base + "/auth/login", username="documentqa", password=TEST_PASSWORD)
        post(base + "/auth/login-pin", pin=TEST_PIN)
        north = "North Entry"
        company = "Estimate Labor"
        job = next(r for r in api.get(base + "/calendar/jobs").json()["jobs"] if r["customer"] == north)
        quote = post(
            base + "/documents/estimate", job_id=job["id"], job_number=job["job_number"],
            customer_id=job["customer_id"], customer=north, terms="Net 45", tax_rate=7.75,
            work="Adjust the entry door.",
            items=[dict(code="CREW", kind="labor", description="Crew labor · Trip 1", qty=2, rate=217, taxable=False)],
        )["doc"]
        prepare(north, estimate_number=quote["number"])
        prepare(company)
        page = ctx.new_page()
        failures = []
        page.on("pageerror", lambda error: failures.append(str(error)))
        page.on("dialog", lambda d: (failures.append(d.message), d.dismiss()))
        page.on("request", lambda r: failures.append("delivery attempted") if r.url.endswith("/email/send") else None)
        queue = page.locator("#pdsMosesWorkQueue")

        def open_drafts(kind):
            page.goto(base + "/ui")
            page.locator("#workspaceMosesBubble").wait_for()
            page.evaluate("kind=>document.dispatchEvent(new CustomEvent('pds-open-draft-library',{detail:{kind}}))", kind)

        def button(container, name):
            return container.get_by_role("button", name=name, exact=True)

        def edit(customer, kind):
            ticket = queue.locator("article.billing-board-ticket").filter(has_text=customer)
            button(ticket, "Quick edit").click()
            return page.get_by_role("region", name="Quick edit " + kind)

        open_drafts("invoice")
        invoice = edit(north, "invoice")
        expect(invoice).to_contain_text("Total $434.00")
        invoice.get_by_role("button", name=re.compile("^Switch to single tech")).click()
        expect(invoice.get_by_label("Description",exact=True)).to_have_value("Single tech labor · Trip 1")
        expect(invoice.get_by_label("Hours")).to_have_value("2")
        button(invoice, "Restore crew · $217.00/hr").click()
        expect(invoice.get_by_label("Unit price")).to_have_value("217")
        invoice.get_by_label("Hours").fill("2.5")
        button(invoice, "Remove line 1").click()
        expect(button(invoice, "Save & review email")).to_be_disabled()
        button(invoice, "Undo removal").click()
        expect(invoice.get_by_label("Hours")).to_have_value("2.5")
        expect(invoice).to_contain_text("+$108.50 vs. saved")
        expect(invoice).to_contain_text("Subtotal $542.50")
        # $542.625 is a half-cent tie. Match the PDF and the stored card.
        invoice.get_by_label("Unit price").fill("217.05")
        expect(invoice).to_contain_text("Total $542.62")
        button(invoice, "Save draft").click()
        expect(invoice).to_have_count(0)
        saved = row(north)
        assert saved["invoice_summary"]["amount"] == "542.62"
        assert not saved["number"] and saved["source_estimate_number"] == quote["number"]

        page.set_viewport_size(dict(width=390, height=844))
        open_drafts("estimate")
        estimate = edit(company, "estimate")
        checks = estimate.locator(".billing-quick-checks input")
        expect(checks).to_have_count(2)
        button(estimate, "Review 2 remaining notes").click()
        expect(checks.first).to_be_focused()
        checks.first.check()
        button(estimate, "Review 1 remaining note").click()
        expect(checks.last).to_be_focused()
        expect(estimate).to_contain_text("1 of 2")
        expect(button(estimate, "Save & review email")).to_be_disabled()
        estimate.get_by_label("Payment terms").fill("Net 45")
        expect(button(estimate, "Save draft")).to_be_enabled()
        button(estimate, "Save draft").click()
        expect(estimate).to_have_count(0)
        assert not row(company)["can_stage"]
        open_drafts("estimate")
        estimate = edit(company, "estimate")
        expect(checks.first).to_be_checked()
        expect(checks.last).not_to_be_checked()
        expect(estimate.get_by_label("Payment terms")).to_have_value("Net 45")
        expect(button(estimate, "Save & review email")).to_be_disabled()
        checks.last.check()
        expect(button(estimate, "Save & review email")).to_be_enabled()
        estimate.get_by_role("button", name=re.compile("^Switch to crew")).click()
        expect(estimate.get_by_label("Hours")).to_have_value("2")
        expect(checks.first).not_to_be_checked()
        expect(checks.last).not_to_be_checked()
        expect(button(estimate, "Save & review email")).to_be_disabled()
        for width in [320, 390, 768, 1350]:
            page.set_viewport_size(dict(width=width, height=850))
            estimate.get_by_label("Hours").scroll_into_view_if_needed()
            expect(button(estimate, "Save draft")).to_be_in_viewport()
            assert estimate.evaluate("e=>[e,e.querySelector('form'),...e.querySelectorAll('.billing-quick-line')].every(n=>n.scrollWidth<=n.clientWidth+2)")
            if screenshots:
                page.screenshot(path=screenshots / f"quick-estimate-{width}.png")
        checks.first.check()
        checks.last.check()
        button(estimate, "Save draft").click()
        expect(estimate).to_have_count(0)
        final = row(company)
        assert final["can_stage"] and not final["number"] and final["parts"][0]["code"] == "CREW"
        assert not failures, failures
        browser.close()
        print("Labor switch, quoted rates, undo, half-cent totals and private partial checks passed.")


if __name__ == "__main__":
    setup = SETUP.replace('"parts_required":"None"', '"parts_required":"Guide hardware;Bottom seal"')
    run_fixture(SERVER.replace("uvicorn.run(", setup + "\nuvicorn.run("), check)
