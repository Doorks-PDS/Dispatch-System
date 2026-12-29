"""Exercise Moses job selection in ticket and stock POs on a disposable server."""

from playwright.sync_api import expect, sync_playwright

from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN, open_blank_document
from browser_moses_office_662 import run_fixture


def check_orders(page, base, first, second, screenshots):
    panel = page.locator("#workspaceMosesPanel")
    context = panel.locator(".moses-office-context")
    launcher = page.locator("#workspaceMosesBubble")
    form = page.locator("#upoForm:visible")
    number = form.locator("[name=work_order_number]")
    line = form.locator("#upoLines [data-key=description]").first
    chat_url = base + "/doorks-assistant/chat"
    page.route(chat_url, lambda route: route.fulfill(json={
        "workspace": "pds", "answer": "Fixture reply", "read_only": True,
        "matches": [], "navigation": [],
    }))

    def verify(job=None, *, send=False):
        expected = job["id"] if job else ""
        if job:
            expect(context).to_be_visible()
            expect(context).to_contain_text(job["job_number"])
            expect(context).to_contain_text(job["customer"])
        else:
            expect(context).to_be_hidden()
        assert page.evaluate("() => window.MosesOffice613.quickJobContext().job_id || ''") == expected
        if send:
            panel.locator("#mosesChatMessage").fill("Review this order for me.")
            button = panel.get_by_role("button", name="Send message", exact=True)
            with page.expect_request(chat_url) as sent:
                button.click()
            payload = sent.value.post_data_json
            assert payload["task_context"]["job_id"] == expected
            assert payload["job_context"].get("job_id", "") == expected
            expect(button).to_be_enabled()

    def close_chat():
        panel.get_by_role("button", name="Close Moses", exact=True).click()
        expect(panel).to_be_hidden()

    def select_job(value):
        number.fill(value)
        number.press("Tab")

    def discard():
        form.locator("#upoCancel").click()
        page.get_by_role("button", name="Discard changes", exact=True).click()
        expect(form).to_have_count(0)

    # The ticket remains mounted beneath this editor. Only the foreground PO counts.
    page.goto(base + "/ui")
    page.locator("#navAllJobs").evaluate("button=>button.click()")
    page.locator(".jobrow").filter(has_text=first["customer"]).first.click()
    page.locator(".drawer").last.get_by_role("button", name="Purchase Order", exact=True).click()
    expect(number).to_have_value(first["job_number"])
    line.fill("Fixture sensor")
    page.get_by_role("button", name="Expand editor to full screen").last.click()
    page.locator("#mosesQuickOrb").click(trial=True)
    launcher.click()
    verify(first, send=True)
    if screenshots:
        page.screenshot(path=screenshots / f"po-ticket-context-{page.viewport_size['width']}.png")
    close_chat()
    for value, job in (("invalid-job", None), (second["job_number"], second), ("", None)):
        select_job(value)
        launcher.click()
        verify(job, send=True)
        close_chat()
    select_job(first["job_number"])
    launcher.click()
    verify(first)
    context.get_by_role("button", name="Clear", exact=True).click()
    verify(send=True)
    close_chat()
    page.get_by_role("button", name="Collapse editor to side panel").last.click()
    expect(number).to_have_value(first["job_number"])
    expect(line).to_have_value("Fixture sensor")
    launcher.click()
    verify()
    close_chat()
    discard()

    # The Hub reuses its PO form. Clear must survive unrelated edits, but not a new order.
    page.goto(base + "/ui")
    page.locator("#navEstimateInvoice").evaluate("button=>button.click()")
    open_blank_document(page, "purchase_order")
    expect(number).to_have_value("")
    launcher.click()
    verify(send=True)
    close_chat()
    select_job(first["job_number"])
    launcher.click()
    verify(first)
    context.get_by_role("button", name="Clear", exact=True).click()
    close_chat()
    line.fill("Stock part")
    launcher.click()
    verify()
    close_chat()
    discard()
    page.locator("#upoNew").click()
    expect(number).to_have_value("")
    select_job(second["job_number"])
    launcher.click()
    verify(second, send=True)
    close_chat()
    discard()


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
        for width in (1400, 390):
            ctx = browser.new_context(viewport={"width": width, "height": 900}, has_touch=width < 800)
            ctx.set_default_timeout(12000)
            ctx.set_default_navigation_timeout(60000)
            expect.set_options(timeout=12000)
            api = ctx.request
            assert api.post(base + "/auth/login", data={
                "username": "documentqa", "password": TEST_PASSWORD,
            }).ok
            assert api.post(base + "/auth/login-pin", data={"pin": TEST_PIN}).ok
            jobs = []
            for name in ("North", "South"):
                result = api.post(base + "/calendar/jobs", data={
                    "kind": "dispatch", "date": "2026-12-11",
                    "customer": f"{name} fixture {width}", "address": "1 Example Street",
                })
                assert result.ok
                jobs.append(result.json()["job"])
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            check_orders(page, base, *jobs, screenshots)
            assert not errors, errors
            ctx.close()
            print(f"Verified ticket and stock PO chat and voice job selection at {width}px.", flush=True)
        browser.close()


if __name__ == "__main__":
    run_fixture(SERVER, check)
