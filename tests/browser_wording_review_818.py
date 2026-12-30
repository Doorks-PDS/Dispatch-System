"""Review the generated descriptions in place with throwaway paperwork only."""

import re
from playwright.sync_api import expect, sync_playwright
from browser_moses_billing_board_725 import SERVER, SETUP, TEST_PASSWORD, TEST_PIN, run_fixture


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
        ctx = browser.new_context(viewport={"width": 1320, "height": 860})
        api = ctx.request
        board = base + "/moses-action-center/pds/billing-board"
        for path, data in [
            ("login", dict(username="documentqa", password=TEST_PASSWORD)),
            ("login-pin", dict(pin=TEST_PIN)),
        ]:
            assert api.post(base + "/auth/" + path, data=data).ok

        def row(name, kind):
            return next(
                r for r in api.get(board).json()["rows"] if r["kind"] == kind and r["customer"] == name
            )

        def post(url, **data):
            result = api.post(url, data=data)
            assert result.ok, result.text()
            return result.json()

        jobs = api.get(base + "/calendar/jobs").json()["jobs"]
        job = next(j for j in jobs if j["customer"] == "North Entry")
        form = dict(
            id="visit1",
            form_kind="completion",
            technician_name="Field A",
            time_in="08:00",
            time_out="09:30",
            form_date="2026-11-03",
            door_location="Main entry",
            door_type="Storefront Door",
            parts_used="None",
            tech_notes="Checked in with management. Adjusted the main closer and tested the door.",
        )
        second = dict(
            form,
            id="visit2",
            form_date="2026-11-07",
            technician_name="Field B",
            tech_notes="Realigned the strike and tested the lock.",
        )
        assert api.put(base + "/calendar/jobs/" + job["id"], data={"completion_forms": [second, form]}).ok
        quote = post(
            base + "/documents/estimate",
            job_id=job["id"],
            job_number=job["job_number"],
            customer=job["customer"],
            customer_id=job["customer_id"],
            work="Proposal Includes - Entry\nReplace the arm.",
            terms="Net 45",
            tax_rate=7.75,
            items=[
                dict(code="LABOR", description="Contract work", qty=2, rate=204, kind="labor", taxable=False)
            ],
        )["doc"]

        def prepare(name, kind, **options):
            r = row(name, kind)
            return post(
                board + "/" + kind + "/" + r["job_id"] + "/prepare", revision=r["revision"], **options
            )

        invoice = prepare("North Entry", "invoice", estimate_number=quote["number"])
        estimate = prepare("Estimate Labor", "estimate")
        next_number = api.get(base + "/documents/next-number/invoice").json()["number"]
        p = ctx.new_page()
        p.set_default_timeout(20000)
        errors = []
        p.on("pageerror", lambda exc: errors.append(str(exc)))
        p.on("dialog", lambda dialog: dialog.accept())
        p.goto(base + "/ui", wait_until="networkidle")
        p.evaluate(
            "document.dispatchEvent(new CustomEvent('pds-open-draft-library',{detail:{kind:'invoice'}}))"
        )
        queue = p.locator("#pdsMosesWorkQueue")

        def ticket(name):
            return queue.locator("article.billing-board-ticket").filter(has_text=name)

        def button(parent, title):
            return parent.get_by_role("button", name=title, exact=True)

        def panel(kind):
            return p.get_by_role("region", name="Quick edit " + kind)

        edit = panel("invoice")
        work = edit.get_by_label("Customer scope")
        rewrite = button(edit, "Rewrite with Moses")
        review = edit.get_by_role("region", name="Moses description review")
        button(ticket("North Entry"), "Quick edit").click()
        work.fill("Office revision. Keep this until approved.")
        original = work.input_value()
        rewrite.click()
        expect(review).to_contain_text(re.compile("strike", re.I))
        expect(review).to_contain_text(re.compile("closer", re.I))
        expect(work).to_have_value(original)
        expect(button(edit, "Save draft")).to_be_disabled()
        button(review, "Keep current wording").click()
        expect(work).to_have_value(original)
        expect(button(edit, "Save draft")).to_be_enabled()

        # An edit made during the request wins over the late response.
        path = "**/documents/auto-description"
        pending = []
        p.route(path, lambda route: pending.append(route), times=1)
        with p.expect_request(path):
            rewrite.click()
        expect(review).to_contain_text("Reading field forms")
        work.fill("Newer office revision")
        with p.expect_response(path):
            pending.pop().fulfill(json={"description": "Stale response"})
        expect(review).to_be_hidden()
        expect(work).to_have_value("Newer office revision")

        p.route(
            path,
            lambda route: route.fulfill(
                json={
                    "description": "Invoice Includes - Entry\n\nAdjusted the closer.",
                    "office_review": ["Check the return visit."],
                }
            ),
            times=1,
        )
        rewrite.click()
        expect(review).to_contain_text("Check the return visit.")
        for width in [1280, 390, 320]:
            p.set_viewport_size({"width": width, "height": 850})
            assert edit.evaluate("e=>[e,e.querySelector('form')].every(n=>n.scrollWidth<=n.clientWidth+2)")
        button(review, "Use wording").click()
        expect(work).to_have_value("Invoice Includes - Entry\n\nAdjusted the closer.")
        button(review, "Undo wording").click()
        expect(work).to_have_value("Newer office revision")
        button(edit, "Cancel").click()
        assert row("North Entry", "invoice")["scope"] == invoice["editor"]["work"]

        # The card-level shortcut should open the review, never write immediately.
        button(ticket("North Entry"), "Refresh wording").click()
        expect(review).to_contain_text("already matches")
        assert row("North Entry", "invoice")["scope"] == invoice["editor"]["work"]
        work.fill("Replace this after review.")
        rewrite.click()
        button(review, "Use wording").click()
        expect(edit.get_by_label("Payment terms")).to_have_value("Net 45")
        expect(edit.get_by_label("Hours")).to_have_value("2")
        expect(edit.get_by_label("Unit price")).to_have_value("204")
        button(edit, "Save draft").click()
        expect(edit).to_have_count(0)
        saved = row("North Entry", "invoice")
        assert (
            saved["scope"] == invoice["editor"]["work"] and saved["source_estimate_number"] == quote["number"]
        )

        p.set_viewport_size({"width": 1280, "height": 900})
        button(queue, "Estimates").click()
        button(ticket("Estimate Labor"), "Quick edit").click()
        edit = panel("estimate")
        field = edit.get_by_label("Customer scope")
        field.fill("Manual proposal.")
        button(edit, "Rewrite with Moses").click()
        button(edit, "Use wording").click()
        expect(field).to_have_value(re.compile("^Proposal Includes"))
        button(edit, "Undo wording").click()
        expect(field).to_have_value("Manual proposal.")
        button(edit, "Cancel").click()
        assert row("Estimate Labor", "estimate")["scope"] == estimate["editor"]["work"]
        assert api.get(base + "/documents/next-number/invoice").json()["number"] == next_number
        assert api.get(base + "/documents?type=invoice").json()["items"] == []
        # Explicitly choosing a quote supplies its charges. Reword from
        # completion forms without changing the saved quote or its pricing.
        p.goto(base + "/ui", wait_until="networkidle")
        p.locator("#navAllJobs").click()
        p.locator(".jobrow").filter(has_text="North Entry").first.click()
        button(p.locator(".drawer").last, "Invoice").click()
        choice = p.get_by_role("dialog", name="Invoice from an estimate?")
        choice.get_by_label('Use the estimate wording').check()
        choice.get_by_role("button", name=quote["number"]).click()
        field = p.locator("#doc_work")
        expect(field).to_have_value(re.compile("Replaced the arm", re.I))
        before = field.input_value()
        assert "JOB COMPLETE" not in before
        button(p, "Rewrite with Moses").click()
        preview = p.get_by_role("region", name="Moses description review")
        expect(preview).to_contain_text(re.compile("strike", re.I))
        expect(field).to_have_value(before)
        button(preview, "Use wording").click()
        expect(field).to_have_value(re.compile("strike", re.I))
        expect(p.locator("#doc_items [data-k=qty]")).to_have_value("2")
        expect(p.locator("#doc_items [data-k=rate]")).to_have_value(re.compile("^204(\\.00)?$"))
        expect(p.locator("#doc_terms")).to_have_value("Net 45")
        button(preview, "Undo wording").click()
        expect(field).to_have_value(before)
        assert api.get(base + "/documents/next-number/invoice").json()["number"] == next_number
        assert api.get(base + "/documents?type=invoice").json()["items"] == []
        assert not errors, errors
        browser.close()
        print(
            "Two-visit review, late response, undo, office-only checks, linked charges and both draft types passed."
        )


if __name__ == "__main__":
    run_fixture(SERVER.replace("uvicorn.run(", SETUP + "\nuvicorn.run("), check)
