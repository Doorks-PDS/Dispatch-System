"""Run the save/download/portal handoff against a disposable application instance."""
from browser_document_integrity_719 import open_blank_document
from pathlib import Path
import secrets

from browser_billing_workflow_677 import SERVER, SETUP
from browser_moses_office_662 import run_fixture
from playwright.sync_api import expect, sync_playwright

PORTAL = "https://portal.example.test/customer"
CUSTOMER = "\ns.crm_store.create_customer({'company_name':'Irvine Company'})\n"


PASSWORD = secrets.token_urlsafe(32)
PIN = str(1000 + secrets.randbelow(9000))
STAFF = f"s.users_store.create_user(username='portalqa', name='Portal Tester', role='office_admin', password={PASSWORD!r}, pin={PIN!r}, active=True, email='portal@example.test')\n"


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
        ctx = browser.new_context(accept_downloads=True)
        ctx.route(PORTAL, lambda route: route.fulfill(body="Fixture portal"))
        assert ctx.request.post(base+"/auth/login", data={"username":"portalqa","password":PASSWORD}).ok
        assert ctx.request.post(base+"/auth/login-pin", data={"pin":PIN}).ok
        page = ctx.new_page()
        page.on("dialog", lambda dialog: dialog.accept())
        for attempt in range(2):
            page.goto(base+"/ui")
            page.get_by_role("button",name="Business Hub").first.click()
            open_blank_document(page, "invoice")
            page.locator("#doc_customer").fill("Irvine Company")
            button = page.locator("#doc_save_email")
            expect(button).to_have_text("Save & Upload")
            page.locator("#doc_work").fill("Adjusted the closer on the entry door.")
            page.locator("#doc_completed_by").select_option(label="Office Tester")
            page.locator("#doc_tax_rate_select").select_option("7.75")
            page.locator("#doc_terms").select_option("Net 30")
            page.locator("#part_lookup").fill("TEST668")
            page.get_by_role("option",name="TEST668").click()
            with page.expect_download() as downloaded:
                button.click()
            assert Path(downloaded.value.path()).read_bytes().startswith(b"%PDF-")
            dialog = page.get_by_role("dialog",name="Invoice ready to upload")
            expect(dialog).to_contain_text("Adjusted the closer on the entry door.")
            if not attempt:
                dialog.get_by_label("Customer portal or sign-in URL").fill(PORTAL)
                with ctx.expect_page() as popup:
                    dialog.get_by_role("button",name="Save URL & open portal").click()
                portal = popup.value
            else:
                expect(dialog.get_by_label("Customer portal or sign-in URL")).to_have_count(0)
                portal = next(tab for tab in ctx.pages if tab != page)
            portal.wait_for_url(PORTAL)
            assert portal.evaluate("window.opener===null")
            portal.close()
            confirm=dialog.get_by_role("button",name="Mark already uploaded")
            expect(confirm).to_be_enabled()
            confirm.click()
            expect(dialog.get_by_role("button",name="Marked uploaded")).to_be_disabled()
            expect(dialog).to_be_visible()
            assert page.url.startswith(base)
        ctx.close()
        browser.close()


if __name__ == "__main__":
    run_fixture(SERVER.replace("uvicorn.run", SETUP+CUSTOMER+STAFF+"\nuvicorn.run"),check)
