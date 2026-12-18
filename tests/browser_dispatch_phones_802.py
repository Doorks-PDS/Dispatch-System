"""Check ticket callback links across intake, editing, and a phone-sized viewport."""
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


def check(base, chrome, _):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
        context = browser.new_context(viewport={"width": 1440, "height": 950})
        api = context.request
        assert api.post(base+"/auth/login", data=dict(username="documentqa", password=TEST_PASSWORD)).ok
        assert api.post(base+"/auth/login-pin", data=dict(pin=TEST_PIN)).ok
        api.post(base+"/pds-moses-center/morning-review")
        customer = api.post(base+"/crm/customers", data=dict(company_name="Phone Fixture", cell_phone="619-555-0177")).json()["item"]
        person = dict(company_name=customer["company_name"], customer_id=customer["id"], name="Site Contact",
                      phone_number="619-555-0100", cell_phone="619-555-0199")
        assert api.post(base+"/crm/contacts", data=person).ok
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.set_default_timeout(8500)
        page.goto(base+"/ui")
        page.get_by_role("button", name="New Intake", exact=True).click()
        page.get_by_role("button", name="New Dispatch", exact=True).click()
        form = page.locator(".pds-office-intake")
        form.locator("#nj_customer").fill("Phone Fixture")
        form.locator("#nj_customer").press("Tab")
        expect(form.locator("#nj_cell_phone")).to_have_value("619-555-0177")
        form.locator("#nj_contact").fill("Site Contact")
        expect(form.locator("#nj_phone")).to_have_value("619-555-0100")
        expect(form.locator("#nj_cell_phone")).to_have_value("619-555-0199")
        with page.expect_response(lambda r:r.url.endswith("/calendar/jobs") and r.request.method=="POST") as result:
            form.get_by_role("button", name="Save", exact=True).click()
            form.get_by_role("button", name="Save to Open Work").click()
        job = result.value.json()["job"]
        assert (job["phone"], job["cell_phone"]) == ("619-555-0100", "619-555-0199")
        page.goto(base+"/ui")
        page.locator("#navAllJobs").evaluate("b=>b.click()")
        page.locator(".jobrow").filter(has_text="Phone Fixture").first.click()
        drawer = page.locator(".drawer").last
        grid = drawer.locator(".pds-ticket-reference-grid")
        expect(grid.locator('a[href^="tel:"]')).to_have_count(0)
        expect(grid).to_contain_text('619-555-0100')
        expect(grid).to_contain_text('619-555-0199')
        for width in (390,320):
            page.set_viewport_size(dict(width=width, height=850))
            expect(grid.locator('a[href="tel:6195550100"]')).to_be_visible()
            expect(grid.locator('a[href="tel:6195550199"]')).to_be_visible()
            assert grid.evaluate("e=>e.scrollWidth<=e.clientWidth+2")
        drawer.get_by_role("button", name="Edit", exact=True).click()
        expect(page.locator("#ej_phone")).to_have_value("619-555-0100")
        expect(page.locator("#ej_cell_phone")).to_have_value("619-555-0199")
        page.locator("#ej_contact").fill("")
        page.locator("#ej_contact").press("Tab")
        expect(page.locator("#ej_cell_phone")).to_have_value("619-555-0177")
        with page.expect_response(lambda r:r.url.endswith("/calendar/jobs/"+job["id"]) and r.request.method=="PUT"):
            drawer.get_by_role("button", name="Save", exact=True).click()
        expect(grid.locator('a[href^="tel:"]')).to_have_count(1)
        expect(grid.locator('a[href="tel:6195550177"]')).to_be_visible()
        assert not errors, errors
        browser.close()


if __name__ == "__main__":
    run_fixture(SERVER, check)
