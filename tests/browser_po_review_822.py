"""PO request, incoming reply, approval and confirmed reupload on an isolated customer portal."""

from io import BytesIO
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from pypdf import PdfReader
from browser_invoice_copy_821 import SERVER, SETUP, TEST_PASSWORD, TEST_PIN, CAPTURE, run_fixture

PORTAL = "https://fixture.example.test/portal"
FIXTURE = """
from app.routers import pds_moses_center as center
@app.post('/synthetic-reply/{job_id}')
def receive(request:Request,job_id:str):
    job=s.calendar_store.get_job(job_id)
    assert len(attempts)==1
    msg=center.Input(sender='purchasing822@example.test',subject='Re: '+attempts[0]['subject'],
        body='Please use the revised PO #REV-881 and reupload the invoice.\\n\\nOn Monday Buyer wrote:\\n> PO #OLD-001')
    return {'id':center.store(request,msg,'synthetic-reply',auto_route=True)}
"""


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
        ctx = browser.new_context(
            viewport={"width": 1360, "height": 900}, service_workers="block", accept_downloads=True
        )
        ctx.route("**/*", lambda r: r.continue_() if r.request.url.startswith(base + "/") else r.abort())
        ctx.route(PORTAL, lambda route: route.fulfill(body="Portal for test customer"))
        api = ctx.request
        assert api.post(base + "/auth/login", data=dict(username="documentqa", password=TEST_PASSWORD)).ok
        assert api.post(base + "/auth/login-pin", data=dict(pin=TEST_PIN)).ok
        name = "North Entry"
        delivery = base + "/crm/document-delivery"
        customer = next(c for c in api.get(delivery).json()["items"] if c["name"] == name)
        assert api.patch(delivery + "/" + customer["id"], data=dict(invoice=True, url=PORTAL)).ok
        endpoint = base + "/moses-action-center/pds/billing-board"

        def row():
            return next(
                r
                for r in api.get(endpoint + "?saved=true").json()["rows"]
                if r["customer"] == name and r["kind"] == "invoice"
            )

        work = next(r for r in api.get(endpoint).json()["rows"] if r["customer"] == name)
        job = work["job_id"]
        path = endpoint + "/invoice/" + job
        assert api.post(path + "/prepare", data={"revision": work["revision"]}).ok
        assert api.post(path + "/stage", data={"revision": row()["revision"]}).ok
        original = row()
        number = original["number"]
        assert api.post(
            endpoint + "/invoice/documents/" + number + "/upload-status",
            data={"version": original["upload_version"], "uploaded": True},
        ).ok

        def captured():
            return api.get(base + "/fixture-821/" + job).json()

        def source():
            return api.get(base + "/documents/download/" + number + ".pdf").body()

        def replies():
            return api.get(endpoint + "/po-replies").json()["items"]

        page = ctx.new_page()
        page.set_default_timeout(8500)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        def drafts(kind="invoice"):
            page.goto(base + "/ui")
            page.locator("#workspaceMosesBubble").wait_for()
            page.evaluate(
                "kind=>document.dispatchEvent(new CustomEvent('pds-open-draft-library',{detail:{kind}}))",
                kind,
            )

        def button(host, label):
            return host.get_by_role("button", name=label, exact=True)

        drafts()
        before = source()
        board = page.locator("#pdsMosesWorkQueue")
        board.get_by_text("Marked uploaded", exact=True).click()
        button(board.locator("article").filter(has_text=name), "Email").click()
        email = page.get_by_role("dialog", name="Review PDS document email")
        email.get_by_role("combobox", name="Email purpose").select_option("po_update")
        expect(email).to_contain_text("Please update the purchase order")
        expect(button(email, "Send email")).to_be_enabled()
        email.get_by_placeholder("ap@customer.com; manager@customer.com").fill("purchasing822@example.test")
        button(email, "Send email").click()
        expect(email).to_contain_text("Email accepted")
        button(email, "Close").click()
        assert len(captured()["attempts"]) == 1 and not replies()
        inbound = api.post(base + "/synthetic-reply/" + job)
        assert inbound.ok, inbound.text()
        (pending,) = replies()
        assert (
            pending["number"] == number and pending["po_number"] == "REV-881" and not pending["blocked"]
        ), pending
        drafts("estimate")
        button(board, "View invoice replies").click()
        section = board.get_by_role("region", name="Customer PO replies")
        expect(section).to_contain_text(number)
        button(section, "Review PO").click()
        review = page.get_by_role("dialog", name="Review customer PO")
        expect(review.get_by_label("Revised customer PO")).to_have_value("REV-881")
        expect(review).to_contain_text("purchasing822@example.test")
        button(review, "Cancel").click()
        assert source() == before and row()["upload_receipt"]["uploaded"]
        page.set_viewport_size(dict(width=390, height=844))
        button(section, "Review PO").click()
        expect(review).to_be_visible()
        assert review.evaluate("node=>node.scrollWidth<=node.clientWidth+2")
        if screenshots:
            page.screenshot(path=str(screenshots / "po-review.png"))

        def portal_flow(host, label):
            with ctx.expect_page() as popup, page.expect_download() as download:
                button(host, label).click()
            portal = popup.value
            portal.wait_for_url(PORTAL)
            portal.close()
            pdf = Path(download.value.path()).read_bytes()
            assert pdf == source() and pdf != before
            text = PdfReader(BytesIO(pdf)).pages[0].extract_text()
            assert "REV-881" in text and number in text, text

        portal_flow(review, "Update PO & open upload")
        handoff = page.get_by_role("dialog", name="Invoice ready to upload")
        expect(handoff).to_contain_text("REV-881")
        button(handoff, "Done").click()
        expect(button(section, "Reupload invoice")).to_be_visible()
        assert replies()[0]["status"] == "reupload" and not row()["upload_receipt"]
        page.set_viewport_size(dict(width=1360, height=900))
        portal_flow(section, "Reupload invoice")
        page.once("dialog", lambda dialog: dialog.accept())
        button(handoff, "Mark reuploaded").click()
        expect(button(handoff, "Marked uploaded")).to_be_disabled()
        button(handoff, "Done").click()
        expect(section).to_be_hidden()
        assert not replies() and row()["number"] == number and row()["upload_receipt"]["uploaded"]
        state = captured()
        assert len(state["attempts"]) == 1 and len(state["uploads"]["invoice/" + number]) == 2
        assert not state["issued"] and not state["queued"] and not errors, errors
        print("PO reply, mobile review, revised PDF, portal retry and independent confirmation passed.")
        browser.close()


if __name__ == "__main__":
    run_fixture(SERVER.replace("uvicorn.run", SETUP + CAPTURE + FIXTURE + "\nuvicorn.run"), check)
