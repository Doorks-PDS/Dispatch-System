"""Verify status-board quick edits, real to-do lists and direct Business Hub entry points."""
import re
from playwright.sync_api import expect,sync_playwright
from browser_document_integrity_719 import SERVER,TEST_PASSWORD,TEST_PIN
from browser_moses_office_662 import run_fixture


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=["--no-sandbox"])
        ctx=browser.new_context(viewport={"width":1380,"height":940})
        api=ctx.request
        assert api.post(base+"/auth/login",data={"username":"documentqa","password":TEST_PASSWORD}).ok
        assert api.post(base+"/auth/login-pin",data={"pin":TEST_PIN}).ok
        def ticket(customer,status,**fields):
            new=api.post(base+"/calendar/jobs",data={"kind":"dispatch","customer":customer,"date":"2026-12-07"})
            assert new.ok,new.text()
            ident=new.json()["job"]["id"]
            assert api.put(base+"/calendar/jobs/"+ident,data={"status":status,**fields}).ok
            return ident
        quote=ticket("North Lobby","Quote",estimate_number="INTERNAL-41")
        sent=ticket("Sent reference check","Quote",estimate_number="INTERNAL-42",sent_quote_number="SENT-724")
        shared=ticket("Shared Entrance","Complete/Quote")
        ticket("Office Review","Complete")
        ticket("Supplier Fixture","Quote",address="42 Sample Avenue",job_notes="Replace a hollow metal door and frame.")
        ticket("Closed Walkthrough","Done",quote_assigned_to="Document QA")
        archived=api.post(base+"/pds-supplier-quotes",data={"supplier_name":"Former Supplier","description":"Closed sample request."})
        assert archived.ok, archived.text()
        ident=archived.json()["item"]["id"]
        assert api.patch(base+"/pds-supplier-quotes/"+ident,data={"status":"closed"}).ok
        po=api.post(base+"/pds-purchase-orders",data={"data":{"vendor":"Fixture Hardware","status":"Draft"}})
        assert po.ok,po.text()
        page=ctx.new_page()
        page.set_default_timeout(30000)
        page.set_default_navigation_timeout(60000)
        expect.set_options(timeout=20000)
        page.goto(base+"/ui")
        def nav(selector):page.locator(selector).evaluate("b=>b.click()")
        nav("#navJobFlow")
        board=page.locator("#workspaceBody")
        def status_tab(name):board.locator("button.navbtn").filter(has=page.locator("span.pill",has_text=re.compile("^"+re.escape(name)+"$"))).first.click()
        status_tab("Supplier quote needed")
        supplier=board.locator("article.pds-supplier-ticket").filter(has_text="Supplier Fixture")
        expect(supplier).to_contain_text("42 Sample Avenue")
        expect(supplier.get_by_role("button",name="Prepare supplier request").first).to_be_visible()
        for width in (1380,1024,820,390):
            page.set_viewport_size({"width":width,"height":900})
            assert supplier.evaluate("(node)=>node.scrollWidth<=node.clientWidth+1")
            for tab in board.locator('button.navbtn').filter(has=page.locator('span.pill')).all():
                assert tab.evaluate("""b=>{
                    const label=b.querySelector('.pill'), count=b.querySelector('.badge');
                    if(!count || !count.getBoundingClientRect().width)return true;
                    return label.getBoundingClientRect().right <= count.getBoundingClientRect().left+1
                      && count.getBoundingClientRect().right <= b.getBoundingClientRect().right+1;
                }"""),tab.inner_text()
            if screenshots:supplier.screenshot(path=screenshots/("supplier-"+str(width)+".png"))
        page.set_viewport_size({"width":1380,"height":940})
        status_tab("Quote")
        row=board.locator(".jobrow").filter(has_text="North Lobby")
        def persistent_fields(row):
            expect(row.get_by_role("button",name="Quick edit")).to_have_count(0)
            expect(row.get_by_label("Job status")).to_be_visible()
            expect(row.get_by_label("Sent quote #")).to_have_count(0)
        persistent_fields(row)
        expect(row.get_by_label("Invoice assigned to")).to_have_count(0)
        row.get_by_label("Quote assigned to").select_option(label="Document QA")

        row.get_by_role("button",name="Save",exact=True).click()
        expect(row.get_by_role("button",name="Save",exact=True)).to_be_hidden()
        saved=api.get(base+"/calendar/jobs/"+sent).json()["job"]
        assert (saved["sent_quote_number"],saved["estimate_number"])==("SENT-724","INTERNAL-42")
        fresh=api.get(base+"/calendar/jobs/"+quote).json()["job"]
        assert fresh["quote_assigned_to"]=="Document QA" and fresh["status"]=="Quote"
        status_tab("Complete/Quote")
        row=board.locator(".jobrow").filter(has_text="Shared Entrance")
        persistent_fields(row)
        row.get_by_label("Invoice assigned to").select_option(label="Document QA")
        row.get_by_role("button",name="Save",exact=True).click()
        expect(row.get_by_role("button",name="Save",exact=True)).to_be_hidden()
        combined=api.get(base+"/calendar/jobs/"+shared).json()["job"]
        assert combined["invoice_assigned_to"]=="Document QA" and not combined.get("quote_assigned_to") and combined["status"]=="Complete/Quote"
        for label in ("Draft estimate","Draft invoice"):expect(row.get_by_role("button",name=label,exact=True)).to_be_visible()
        expect(board.get_by_text("Flag specialty item",exact=True)).to_have_count(0)
        board.get_by_role("button",name="Moses — Job Flow assistant").click()
        moses=page.locator("#pdsMosesWorkQueue");expect(moses).to_contain_text("North Lobby")
        moses.get_by_role("button",name=re.compile("^Supplier Pricing ")).click()
        expect(moses.locator("article.pds-supplier-ticket")).to_contain_text("42 Sample Avenue")
        closed=moses.locator('details.pds-supplier-history')
        expect(closed.locator('summary')).to_have_text('Closed requests (1)')
        expect(moses.get_by_text('Former Supplier',exact=True)).to_be_hidden()
        closed.locator('summary').click()
        expect(closed.get_by_text('Former Supplier',exact=True)).to_be_visible()
        moses.get_by_role("button",name=re.compile("^Invoices ")).click();expect(moses).to_contain_text("Shared Entrance")
        moses.get_by_role("button",name=re.compile("^Purchase Orders ")).click();expect(moses).to_contain_text("Fixture Hardware")
        moses.get_by_role("button",name=re.compile("^Close")).first.click()
        nav("#navMyAssignments")
        for label,customer in (("My Assigned Quotes","North Lobby"),("My Assigned Invoices","Shared Entrance")):
            heading=board.get_by_role("heading",name=re.compile("^"+label+" "))
            expect(heading).to_be_visible()
            expect(heading.locator("xpath=../following-sibling::div[1]")).to_contain_text(customer)
        # Shared reviews belong in Pending team To-Dos, outside the personal assignments.
        expect(board).not_to_contain_text("Office Review")
        board.get_by_role("button",name="Pending team To-Dos",exact=False).click()
        drawer=page.locator(".drawer").last
        for label,customer,action in (("Office invoices to review","Office Review","Save changes"),
                                      ("Purchase orders to review","Fixture Hardware","Open purchase order")):
            drawer.get_by_role("button",name=label,exact=False).click()
            review=drawer.locator("article").filter(has_text=customer)
            expect(review.get_by_role("button",name=action,exact=True)).to_be_visible()
            drawer.locator(".drawer-close").click()
        drawer.locator(".drawer-close").click()
        expect(board).not_to_contain_text("Closed Walkthrough")
        data=api.get(base+"/pds-scheduling/paperwork/team").json()
        assert [g["name"] for g in data["groups"][-2:]]==["Office estimates to review","Office invoices to review"]
        assert not any(t["kind"] in ("invoice","estimate") for t in data["shared"])
        assert any(t["kind"]=="purchase_order" for g in data["groups"] for t in g["tasks"])
        nav("#navEstimateInvoice")
        hub=page.locator("#pdsBusinessCards")
        for name in ("New estimate","New invoice","New purchase order"):expect(hub.get_by_role("button",name=name,exact=True)).to_have_count(0)
        for name in ("Estimates","Invoices","Purchase Orders"):expect(hub.get_by_text(name,exact=True)).to_be_visible()
        browser.close()
        print("Verified office to-do lists, Moses queues, quick editing, both combined ticket actions and Business Hub.")

if __name__=="__main__":
    run_fixture(SERVER,check)
