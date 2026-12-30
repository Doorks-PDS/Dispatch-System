"""Exercise the Draft Board without leaving the current ticket or touching live records."""
import re

from playwright.sync_api import expect, sync_playwright

from browser_board_quick_edit_813 import SEED
from browser_moses_billing_board_725 import SERVER, SETUP, TEST_PASSWORD, TEST_PIN, run_fixture


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
        context = browser.new_context(viewport={"width": 1360, "height": 940})
        api = context.request
        board = base + "/moses-action-center/pds/billing-board"

        def post(path, **data):
            response = api.post(path, data=data)
            assert response.ok, response.text()
            return response.json()

        def row(name):
            return next(item for item in api.get(board).json()["rows"] if item["customer"] == name)

        post(base + "/auth/login", username="documentqa", password=TEST_PASSWORD)
        post(base + "/auth/login-pin", pin=TEST_PIN)
        north = "North Entry"
        job = next(item for item in api.get(base + "/calendar/jobs").json()["jobs"] if item["customer"] == north)
        quotes = []
        for name, rate, approval in [("Rear door repair", 179, None), ("Entry closer", 215, True),
                                     ("Future work", 280, False)]:
            quote = post(base + "/documents/estimate", job_id=job["id"], job_number=job["job_number"],
                         customer=north, customer_id=job["customer_id"], work=name, po_number="B-" + str(rate),
                         terms="Net 45", tax_rate=0,
                         items=[dict(code="CREW", kind="labor", description="Crew labor", qty=2, rate=rate, taxable=False)])["doc"]
            quotes.append(quote["number"])
            if approval is not None:
                assert api.put(base + "/document-approvals/estimate:" + quote["number"], data=dict(
                    approved=approval, filename=quote["filename"], estimate_number=quote["number"])).ok
        south = "South Entry"
        south_job = next(item for item in api.get(base + "/calendar/jobs").json()["jobs"] if item["customer"] == south)
        quoted = post(base + "/documents/estimate", job_id=south_job["id"], job_number=south_job["job_number"],
                      customer=south, customer_id=south_job["customer_id"], work="Proposal Includes - Rear entry\nReplace the guide.",
                      terms="Net 15", tax_rate=0,
                      items=[dict(code="GUIDE", description="Guide", qty=1, rate=120, kind="part", taxable=True)])["doc"]
        estimate_name = "Estimate Labor"
        estimate = row(estimate_name)
        post(board + "/estimate/" + estimate["job_id"] + "/prepare", revision=estimate["revision"])
        page = context.new_page()
        page.set_default_timeout(12000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("dialog", lambda d: d.accept() if d.message.startswith("Discard your changes") else
                (errors.append(d.message), d.dismiss()))
        page.on("popup", lambda popup: errors.append("An editor opened in a new tab"))
        page.on("request", lambda request: errors.append("Attempted delivery") if request.url.endswith("/email/send") else None)
        page.goto(base + "/ui")
        page.locator("#workspaceMosesBubble").wait_for()
        page.evaluate("document.dispatchEvent(new CustomEvent('pds-open-draft-library',{detail:{kind:'invoice'}}))")
        queue = page.locator("#pdsMosesWorkQueue")

        def button(host, label):
            return host.get_by_role("button", name=label, exact=True)

        def card(name):
            return queue.locator("article.billing-board-ticket").filter(has_text=name)

        def capture(label):
            if screenshots:
                page.screenshot(path=screenshots / (label + ".png"))

        def in_place(ticket, kind):
            edit = ticket.locator(".billing-board-detail").get_by_role("region", name="Quick edit " + kind)
            expect(edit).to_be_visible()
            expect(page.locator("dialog[open], .overlay .drawer:visible")).to_have_count(0)
            assert len(context.pages) == 1 and page.url.startswith(base + "/ui")
            return edit

        button(queue, "Choose jobs to draft").click()
        ticket = card(north)
        button(ticket, "Draft & review").click()
        confirm = queue.get_by_role("dialog", name="Confirm invoice drafts")
        options = confirm.get_by_role("radio")
        expect(options).to_have_count(3)
        expect(options.first).to_have_accessible_name(re.compile("Approved " + quotes[1]))
        expect(options.first).to_have_accessible_name(re.compile("Quoted " + re.escape("$430.00")))
        expect(options.nth(1)).to_have_accessible_name(re.compile("Rear door repair"))
        expect(confirm).not_to_contain_text(quotes[2])
        expect(button(confirm, "Continue")).to_be_disabled()
        use_wording = confirm.get_by_role("checkbox", name="Use the estimate wording for work completed as quoted")
        expect(use_wording).to_be_disabled()
        options.first.check()
        expect(use_wording).not_to_be_checked()
        use_wording.check()
        options.nth(2).check()
        expect(use_wording).to_be_disabled()
        expect(use_wording).not_to_be_checked()
        options.first.check()
        use_wording.check()
        options.nth(1).check()
        expect(use_wording).not_to_be_checked()
        capture("invoice-choices")
        for width in (320, 1360):
            page.set_viewport_size({"width": width, "height": 940})
            assert confirm.evaluate("e=>[e,e.querySelector('fieldset')].every(n=>n.scrollWidth<=n.clientWidth+2)")
        button(confirm, "Continue").click()
        edit = in_place(ticket, "invoice")
        expect(edit).to_contain_text("Source estimate " + quotes[0])
        expect(edit.get_by_label("Unit price")).to_have_value("179")
        expect(edit.get_by_label("Customer scope")).to_have_value(re.compile("closer", re.I))
        button(edit, "Cancel").click()
        expect(button(ticket, "Quick edit")).to_be_visible()
        expect(ticket).to_contain_text("Source estimate " + quotes[0])
        ticket.evaluate("e=>e.scrollIntoView({block:'start'})")
        capture("invoice-card")
        before = row(north)
        button(ticket.locator(".billing-board-lines"), "Add line").click()
        edit = in_place(ticket, "invoice")
        description = edit.get_by_label("Description").last
        expect(description).to_be_focused()
        description.fill("Office line")
        edit.get_by_label("Unit price").last.fill("15")
        button(queue, "Estimates").click()
        expect(description).to_have_value("Office line")
        expect(edit).to_contain_text("Save or cancel")
        button(edit, "Cancel").click()
        expect(edit).to_have_count(0)
        expect(button(ticket, "Add line")).to_be_focused()
        assert row(north) == before
        ticket.locator("button.billing-line-price").first.click()
        edit = in_place(ticket, "invoice")
        expect(edit.get_by_label("Hours")).to_be_focused()
        edit.get_by_label("Hours").fill("3")
        button(edit, "Add part").click()
        button(edit, "Browse").click()
        edit.get_by_role("button", name=re.compile("Stainless guide")).click()
        expect(edit.get_by_label("Qty")).to_be_focused()
        button(edit, "Add line").click()
        edit.get_by_label("Description").last.fill("On-site parking")
        edit.get_by_label("Unit price").last.fill("15")
        expect(edit).to_contain_text("Total $598.50")
        capture("invoice-inline")
        page.route("**/quick-edit", lambda route: route.fulfill(status=409, json={"detail": "Changed elsewhere."}), times=1)
        button(edit, "Save draft").click()
        expect(edit).to_contain_text("Changed elsewhere.")
        expect(edit.get_by_label("Description").last).to_have_value("On-site parking")
        assert row(north) == before
        button(edit, "Save draft").click()
        expect(edit).to_have_count(0)
        after = row(north)
        assert after["source_estimate_number"] == quotes[0] and after["invoice_summary"]["amount"] == "598.50"
        assert not after["number"]
        button(queue, "Choose jobs to draft").click()
        ticket = card(south)
        button(ticket, "Draft & review").click()
        options.first.check()
        use_wording.check()
        capture("invoice-quoted-work")
        button(confirm, "Continue").click()
        edit = in_place(ticket, "invoice")
        expect(edit).to_contain_text("Source estimate " + quoted["number"])
        scope = edit.get_by_label("Customer scope").input_value()
        assert scope.startswith("Invoice Includes - ") and "Replaced the guide" in scope, scope
        expect(edit.get_by_label("Payment terms")).to_have_value("Net 15")
        expect(edit.get_by_label("Unit price")).to_have_value("120")
        button(edit, "Cancel").click()
        expect(button(ticket, "Quick edit")).to_be_visible()
        assert not row(south)["number"] and row(south)["scope"] == scope
        button(queue, "Estimates").click()
        ticket = card(estimate_name)
        page.set_viewport_size({"width": 390, "height": 844})
        button(ticket.locator(".billing-board-lines"), "Add part").click()
        edit = in_place(ticket, "estimate")
        item = edit.get_by_label("Item", exact=True).last
        expect(item).to_be_focused()
        item.fill("DC-3")
        edit.get_by_label("Description").last.fill("Closer")
        edit.get_by_label("Unit price").last.fill("210")
        expect(button(edit, "Save draft")).to_be_in_viewport()
        capture("estimate-inline-mobile")
        button(edit, "Save draft").click()
        expect(edit).to_have_count(0)
        ticket.locator(".billing-invoice-summary button").click()
        edit = in_place(ticket, "estimate")
        terms = edit.get_by_label("Payment terms")
        expect(terms).to_be_focused()
        terms.fill("Net 30")
        button(edit, "Save draft").click()
        expect(edit).to_have_count(0)
        saved = row(estimate_name)
        assert saved["parts"][-1]["code"] == "DC-3" and saved["estimate_summary"]["terms"] == "Net 30"
        assert not saved["number"] and not api.get(base + "/captured-mail").json()["sent"]
        assert not errors, errors
        browser.close()
        print("Inline shortcuts, quote choices, unsaved and failed edits, mobile terms and no delivery passed.")


if __name__ == "__main__":
    run_fixture(SERVER.replace("uvicorn.run(", SETUP + SEED + "\nuvicorn.run("), check)
