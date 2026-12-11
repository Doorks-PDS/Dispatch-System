"""Exercise all four intake choices in Workspace tools with an isolated office account."""
from playwright.sync_api import expect, sync_playwright

from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


def check(base, chrome, _):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
        context = browser.new_context(viewport={"width": 1440, "height": 950})
        api = context.request
        assert api.post(base + "/auth/login", data={"username": "documentqa", "password": TEST_PASSWORD}).ok
        assert api.post(base + "/auth/login-pin", data={"pin": TEST_PIN}).ok
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(base + "/ui")
        page.get_by_role("button", name="Open workspace menu").click()
        menu = page.get_by_role("complementary", name="Workspace tools")
        expect(menu.get_by_role("button", name="Open Work", exact=True)).to_be_visible()
        menu.get_by_role("button", name="New Intake", exact=True).click()
        tools = page.frame_locator("#pdsSecondFrame")
        expect(tools.locator("#workspaceTitle")).to_have_text("New Intake")
        expect(tools.locator(".cal-grid")).to_have_count(0)
        expect(page.locator(".pds-office-month")).to_be_visible()

        def submit(path, action):
            with page.expect_response(lambda r: r.url.endswith(path) and r.request.method == "POST") as result:
                action()
            assert result.value.ok, result.value.text()
            return result.value.json()

        for kind in ("New Dispatch", "New Sales Lead"):
            tools.get_by_role("button", name=kind, exact=True).click()
            card = tools.locator(".pds-office-intake")
            card.locator("#nj_customer").fill("Intake Test Company")
            card.locator("#nj_address").fill("14 Test Street")
            card.locator("#nj_contact").fill("Site Manager")
            if kind == "New Dispatch":
                card.locator("#nj_email").fill("manager@example.test")
            else:
                expect(card.locator("#nj_email")).to_have_value("manager@example.test")
            if kind == "New Dispatch":
                card.get_by_role("button", name="+ New Contact", exact=True).click()
                form = tools.locator(".directory-edit-form")
                expect(form.get_by_label("Company", exact=True)).to_have_value("Intake Test Company")
                form.get_by_label("Title", exact=True).fill("Manager")
                submit("/crm/intake/contact", lambda: form.get_by_role("button", name="Save changes").click())
                expect(form).to_have_count(0)
                card.get_by_label("Different caller").check()
                card.get_by_label("Called in by").fill("Office Caller")
            def save_job():
                card.get_by_role("button", name="Save", exact=True).click()
                card.get_by_role("button", name="Save to Open Work").click()
            job = submit("/calendar/jobs", save_job)["job"]
            assert job["customer_id"] and job["contact_id"] and job["address"] == "14 Test Street"
            assert job["customer"] == "Intake Test Company" and job["email"] == "manager@example.test"
            if kind == "New Dispatch":
                assert job["caller_name"] == "Office Caller"
                assert job["caller_contact_id"] != job["contact_id"]
            expect(card).to_have_count(0)
        contacts = api.get(base + "/crm/contacts", params={"customer_id": job["customer_id"]}).json()["items"]
        assert sorted(c["name"] for c in contacts) == ["Office Caller", "Site Manager"], [(c["name"], c.get("email"), c.get("title")) for c in contacts]
        assert next(c for c in contacts if c["name"] == "Site Manager")["title"] == "Manager"

        assert not api.get(base + "/addresses", params={"q": "14 Test Street", "saved_only": "true"}).json()["items"]
        tools.get_by_role("button", name="New Task", exact=True).click()
        task = tools.get_by_role("dialog", name="New task")
        task.get_by_label("Task", exact=True).fill("Check shop delivery")
        submit("/paperwork/tasks", lambda: task.get_by_role("button", name="Save task").click())
        expect(task).to_have_count(0)
        tools.get_by_role("button", name="New Reminder", exact=True).click()
        reminder = tools.get_by_role("dialog", name="New reminder")
        reminder.get_by_label("Reminder", exact=True).fill("Call the site manager")
        submit("/paperwork/reminders", lambda: reminder.get_by_role("button", name="Save reminder").click())
        expect(reminder).to_have_count(0)
        expect(tools.locator(".cal-grid")).to_have_count(0)
        assert not errors, errors
        browser.close()


if __name__ == "__main__":
    run_fixture(SERVER, check)
