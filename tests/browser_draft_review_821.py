"""Review a single job from the queue without issuing documents or contacting a customer."""
import re

from playwright.sync_api import expect, sync_playwright
from browser_moses_billing_board_725 import SERVER, SETUP, TEST_PASSWORD, TEST_PIN, run_fixture


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
        ctx = browser.new_context(viewport={"width": 1300, "height": 870})
        api = ctx.request
        endpoint = base + "/moses-action-center/pds/billing-board"

        def post(url, **data):
            result = api.post(base + url, data=data)
            assert result.ok, result.text()
            return result.json()

        def row(name, kind="invoice"):
            rows = api.get(endpoint).json()["rows"]
            return next(r for r in rows if r["customer"] == name and r["kind"] == kind)

        post("/auth/login", username="documentqa", password=TEST_PASSWORD)
        post("/auth/login-pin", pin=TEST_PIN)
        jobs = {j["customer"]: j for j in api.get(base + "/calendar/jobs").json()["jobs"]}
        job = jobs["North Entry"]
        quote = post(
            "/documents/estimate", job_id=job["id"], job_number=job["job_number"],
            customer=job["customer"], customer_id=job["customer_id"],
            work="Proposal Includes - Entrance\nAdjust the closer.", terms="Net 45", tax_rate=8.25,
            items=[dict(code="LABOR", description="Single technician", qty=2, rate=215, kind="labor", taxable=False)]
        )["doc"]
        first_number = api.get(base + "/documents/next-number/invoice").json()["number"]
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("dialog", lambda d: d.accept() if d.type == "beforeunload" or d.message.startswith("Discard your changes")
                else (errors.append(d.message), d.dismiss()))
        page.goto(base + "/ui")
        page.locator("#workspaceMosesBubble").wait_for()
        page.evaluate("document.dispatchEvent(new CustomEvent('pds-open-draft-library',{detail:{kind:'invoice'}}))")
        queue = page.locator("#pdsMosesWorkQueue")

        def button(parent, title):
            return parent.get_by_role("button", name=title, exact=True)

        def ticket(name):
            return queue.locator("article.billing-board-ticket").filter(has_text=name)

        button(queue, "Choose jobs to draft").click()
        expect(button(ticket("No field notes"), "Draft & review")).to_have_count(0)
        button(ticket("South Entry"), "Draft & review").click()
        editor = page.get_by_role("region", name="Quick edit invoice")
        work = editor.get_by_label("Customer scope")
        expect(work).to_have_value(re.compile("closer", re.I))
        expect(editor).to_contain_text("Cancel keeps this draft")
        original = work.input_value()
        assert not row("South Entry")["number"]
        # A failed review must not lose the edited wording or terms. Retry in place.
        office = "Reviewed wording from the office."
        work.fill(office)
        editor.get_by_label("Payment terms").fill("Net 60")
        path = "**/documents/auto-description"
        page.route(path, lambda r: r.fulfill(status=503, json={"detail": "Fixture offline"}), times=1)
        button(editor, "Rewrite with Moses").click()
        review = editor.get_by_role("region", name="Moses description review")
        expect(review).to_contain_text("Fixture offline")
        expect(work).to_have_value(office)
        button(review, "Try again").click()
        expect(button(editor, "Save draft")).to_be_disabled()
        button(review, "Use wording").click()
        expect(work).to_have_value(original)
        button(editor, "Rewrite with Moses").click()
        expect(review).to_contain_text("already matches")
        button(review, "Undo wording").click()
        expect(work).to_have_value(office)
        expect(editor.get_by_label("Payment terms")).to_have_value("Net 60")
        button(editor, "Save draft").click()
        expect(button(ticket("South Entry"), "Quick edit")).to_be_visible()
        assert row("South Entry")["scope"] == office
        # No field-only shortcut for a quoted job. Cancel has no side effects.
        button(queue, "Choose jobs to draft").click()
        button(ticket("North Entry"), "Draft & review").click()
        confirm = queue.get_by_role("dialog", name="Confirm invoice drafts")
        expect(button(confirm, "Continue")).to_be_disabled()
        button(confirm, "Cancel").click()
        assert not row("North Entry")["draft"]
        button(ticket("North Entry"), "Draft & review").click()
        confirm.get_by_label(re.compile("Invoice source for North")).get_by_role("radio", name=re.compile(quote["number"])).check()
        button(confirm, "Continue").click()
        expect(editor.get_by_label("Payment terms")).to_have_value("Net 45")
        expect(editor.get_by_label("Hours")).to_have_value("2")
        expect(editor.get_by_label("Unit price")).to_have_value("215")
        expect(work).to_have_value(re.compile("closer", re.I))
        button(editor, "Cancel").click()
        expect(button(ticket("North Entry"), "Quick edit")).to_be_visible()
        assert row("North Entry")["source_estimate_number"] == quote["number"]
        button(queue, "Estimates").click()
        button(queue, "Choose jobs to draft").click()
        page.set_viewport_size({"width": 320, "height": 800})
        button(ticket("Estimate Labor"), "Draft & review").click()
        estimate = page.get_by_role("region", name="Quick edit estimate")
        expect(estimate.get_by_label("Customer scope")).to_have_value(re.compile("^Proposal Includes"))
        expect(button(estimate, "Save draft")).to_be_in_viewport()
        assert estimate.evaluate("e=>e.scrollWidth<=e.clientWidth+2")
        button(estimate, "Cancel").click()
        expect(button(ticket("Estimate Labor"), "Quick edit")).to_be_visible()

        # Delay the initial automatic read. An office edit and a deliberate cancel
        # both invalidate it, and there must be no earlier save in the meantime.
        page.set_viewport_size({"width": 1320, "height": 910})
        page.goto(base + "/ui")
        page.locator("#navAllJobs").click()
        page.locator(".jobrow").filter(has_text="West Entry").first.click()
        pending = []
        page.route(path, lambda route: pending.append(route), times=2)
        with page.expect_request(path):
            button(page.locator(".drawer").last, "Invoice").click()
        field = page.locator("#doc_work")
        expect(field).to_have_attribute("aria-busy", "true")
        expect(page.locator("#doc_auto_fill")).to_be_disabled()
        page.locator("#doc_generate").click()
        expect(page.locator(".invoice-wording-review")).to_contain_text("before saving")
        button(page, "Keep current description").click()
        expect(page.locator("#doc_auto_fill")).to_be_enabled()
        with page.expect_response(path):
            pending.pop().fulfill(json={"description": "Cancelled response"})
        expect(field).not_to_have_value("Cancelled response")
        field.fill("")
        with page.expect_request(path):
            page.locator("#doc_source_form").select_option("")
        field.fill(office)
        expect(page.locator("#doc_auto_fill")).to_be_enabled()
        with page.expect_response(path):
            pending.pop().fulfill(json={"description": "Late response"})
        expect(field).to_have_value(office)
        assert api.get(base + "/documents/next-number/invoice").json()["number"] == first_number
        assert api.get(base + "/documents?type=invoice").json()["items"] == []
        # Only the explicit final review action may create a numbered PDF.
        # Verify both destinations and stop at review, before sending or uploading.
        sends = []
        page.on("request", lambda req: sends.append(req.url) if req.url.endswith("/email/send") else None)
        page.goto(base + "/ui")
        page.locator("#workspaceMosesBubble").wait_for()
        page.evaluate("document.dispatchEvent(new CustomEvent('pds-open-draft-library',{detail:{kind:'invoice'}}))")
        button(queue, "Choose jobs to draft").click()
        for name, mode in [("Third Entry", "email"), ("The Irvine Company", "upload")]:
            button(ticket(name), "Draft & review").click()
            expect(editor).to_be_visible()
            editor.get_by_label("Tax rate (%)").fill("8.25")
            editor.get_by_label("Payment terms").fill("Net 45")
            for box in editor.locator(".billing-quick-checks input").all():
                box.check()
            button(editor, "Save & review " + mode).click()
            review = page.get_by_role("dialog", name="Review selected " + mode + "s")
            expect(review).to_contain_text(name)
            if mode == "email":
                expect(review).to_contain_text("ap@example.test")
                expect(button(review, "Send 1 email")).to_be_enabled()
            else:
                expect(button(review, "Open portal")).to_be_visible()
            assert not sends
            button(review, "Back to drafts").click()
            expect(review).to_have_count(0)
            entry = row(name)
            assert entry["number"] and not (entry.get("upload_receipt") or {}).get("uploaded")
        assert len(api.get(base + "/documents?type=invoice").json()["items"]) == 2
        # A second office edit made between prepare and open must win.
        def concurrent_edit(route):
            prepared = route.fetch()
            assert prepared.ok
            active = row("West Entry")
            path = endpoint + "/invoice/" + active["job_id"] + "/quick-edit"
            version = active["revision"]
            other = api.post(path, data={"revision": version}).json()["editor"]
            other.update(work="Other office edit.", terms="Net 45", tax_rate=8.25)
            updated = api.put(path, data=dict(editor=other, acknowledged=[], revision=version))
            assert updated.ok, updated.text()
            route.fulfill(response=prepared)

        page.route("**/billing-board/invoice/*/prepare", concurrent_edit, times=1)
        button(ticket("West Entry"), "Draft & review").click()
        expect(button(ticket("West Entry"), "Quick edit")).to_be_visible()
        expect(editor).to_have_count(0)
        assert row("West Entry")["scope"] == "Other office edit."
        assert errors.pop().startswith("Draft saved. The draft changed.")
        assert not sends
        assert not errors, errors
        browser.close()
        print("One-click review, linked estimate, retry, repeat Undo and late response checks passed.")


if __name__ == "__main__":
    run_fixture(SERVER.replace("uvicorn.run(", SETUP + "\nuvicorn.run("), check)
