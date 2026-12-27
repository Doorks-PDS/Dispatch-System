"""Follow a billing issue from the board into the editor and save the working draft."""
from playwright.sync_api import expect, sync_playwright
from browser_moses_billing_board_725 import SERVER, SETUP, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
        context = browser.new_context(viewport={"width":1450,"height":940})
        api = context.request
        for path, fields in [("/auth/login",{"username":"documentqa","password":TEST_PASSWORD}),
                             ("/auth/login-pin",{"pin":TEST_PIN})]:
            assert api.post(base+path,data=fields).ok
        endpoint = base+"/moses-action-center/pds/billing-board"
        row = next(r for r in api.get(endpoint).json()["rows"] if r["customer"]=="North Entry" and r["kind"]=="invoice")
        assert api.post(endpoint+"/invoice/"+row["job_id"]+"/prepare",data={"revision":row["revision"]}).ok
        page = context.new_page()
        page.set_default_timeout(10000)
        errors=[]
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.goto(base+"/ui")
        page.locator("#navJobFlow").evaluate("b=>b.click()")
        shortcuts = page.get_by_role("navigation", name="Moses office shortcuts")
        expect(shortcuts).to_be_visible()
        shortcuts.get_by_role("button",name="Draft Board").click()
        board = page.locator("#pdsMosesWorkQueue")
        board.get_by_role("button",name="Invoices",exact=True).click()
        ticket = board.locator("article").filter(has_text="North Entry")
        expect(ticket).to_be_visible()
        notes = ticket.locator("details").filter(has=page.locator("summary").filter(has_text="Review notes"))
        expect(notes).to_have_attribute("open", "")
        ticket.get_by_role("button", name="recorded hours differ",exact=False).click()
        context_note = page.locator(".billing-review-context")
        expect(context_note).to_contain_text("Reported 1.5 hr")
        focused = page.locator('#doc_items input[data-k="qty"]:focus')
        expect(focused).to_have_value("1.5")
        focused.fill("2")
        page.get_by_role("button",name="Save board draft").click()
        expect(context_note).to_have_count(0)
        expect(notes).to_have_attribute("open", "")
        ticket.get_by_role("button",name="Confirm part and quantity",exact=False).click()
        expect(page.locator("#part_lookup")).to_be_focused()
        expect(page.locator("#part_lookup")).to_have_value("Unmatched test sensor")
        assert not any(r["number"] for r in api.get(endpoint).json()["rows"])
        for index, method in enumerate(("email","upload",None), 1):
            number = f"JS0973{index}"
            doc = api.post(base+"/documents/invoice",data={"number":number,"customer":"History "+str(index),
                "work":"Reviewed visit", "items":[{"kind":"labor","description":"Service","qty":1,"rate":50}]})
            assert doc.ok, doc.text()
            if method:
                status = endpoint+"/invoice/documents/"+number+"/upload-status"
                resp = api.post(status,data={"version":api.get(status).json()["version"],"uploaded":True,"method":method})
                assert resp.ok, resp.text()
        page.goto(base+"/ui")
        page.locator("#navJobFlow").evaluate("b=>b.click()")
        shortcuts.get_by_role("button",name="Draft Board").click()
        board.get_by_role("button",name="Invoices",exact=True).click()
        expect(board.locator(".billing-board .moses-center-toolbar strong").first).to_have_text("Invoices (2)")
        for label in ("Marked uploaded", "Marked emailed", "Saved documents (1)"):
            expect(board.locator("summary").filter(has_text=label).first).to_have_text(label)
        page.goto(base+"/pds/import")
        page.get_by_role("button",name="Preview commercial service parts").click()
        expect(page.locator("#source")).to_contain_text("41 rows")
        expect(page.locator("#rows")).to_contain_text("31-0265-IP")
        assert not errors, errors
        browser.close()
        print("Verified board shortcuts, clock comparison, editable labor, material lookup, unnumbered save, archived counts and the catalog preview.")


if __name__ == "__main__":
    fixtures = SETUP.replace('"time_out":"10:00","technician_name"', '"time_out":"09:40","technician_name"').replace('"parts_used":"None"', '"parts_used":"Unmatched test sensor"')
    run_fixture(SERVER.replace("uvicorn.run",fixtures+"\nuvicorn.run"),check)
