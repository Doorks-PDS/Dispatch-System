"""Exercise the same saved draft through the office hub, personal to-dos, Job Flow and Moses."""
import re
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_billing_board_725 import SETUP
from browser_moses_office_662 import run_fixture

JOBS = """
account=s.crm_store.create_customer({"company_name":"Sample Properties","email":"review@example.test"})
s.crm_store.confirm_billing_email(account["id"], "", "review@example.test")
for street,owner in (("10 Example Way","Document QA"),("25 Example Way","Other estimator")):
    job=s.calendar_store.create_job({"customer":"Sample Properties","kind":"dispatch","address":street,
        "date":"2026-12-06","email":"review@example.test"})
    s.calendar_store.update_job(job["id"],{"status":"Complete/Quote","customer_id":account["id"],
        "po_number":"SITE-15","quote_assigned_to":owner,"invoice_assigned_to":owner})
    s.calendar_store.add_completion_form(job["id"],{"form_kind":"completion","date":"2026-12-06","time_in":"08:00",
        "time_out":"09:00","door_type":"Storefront Door","technician_name":"Field A","parts_used":"None",
        "tech_notes":"Inspected and adjusted the closer.","recommendations":"Adjust the rear door closer.",
        "parts_required":"None","time_required":"2 hours single tech"})
"""


def check(base,chrome,screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=["--no-sandbox"])
        ctx=browser.new_context(viewport={"width":1440,"height":920})
        api=ctx.request
        assert api.post(base+"/auth/login",data={"username":"documentqa","password":TEST_PASSWORD}).ok
        assert api.post(base+"/auth/login-pin",data={"pin":TEST_PIN}).ok
        order=api.post(base+"/pds-purchase-orders",data={"data":{"vendor":"Mock Supplier","customer":"Warehouse","status":"Draft"}})
        assert order.ok,order.text()
        page=ctx.new_page()
        page.set_default_timeout(10000)
        errors=[]
        page.on("pageerror",lambda error:errors.append(str(error)))
        page.on("dialog",lambda dialog:dialog.accept())
        page.goto(base+"/ui")
        workspace=page.locator("#workspaceBody")
        queue=page.locator("#pdsMosesWorkQueue")
        def button(host,label):return host.get_by_role("button",name=label,exact=True)
        def nav(selector):page.locator(selector).evaluate("button=>button.click()")
        def draft(scope,street):return scope.locator(".billing-board-ticket").filter(has_text=street)
        nav("#navMyAssignments")
        card=draft(queue,"10 Example Way")
        start=button(workspace,"Moses · Draft invoices")
        expect(start).to_be_disabled()
        group=workspace.locator('.pds-draft-toolbar').filter(has_text="My Assigned Invoices")
        toggle=group.get_by_role("switch",name="Select all",exact=True)
        expect(toggle).not_to_be_checked()
        toggle.check()
        start.click()
        all_rows=queue.get_by_role("switch",name="Select all",exact=True)
        confirmation=page.get_by_role("dialog",name="Confirm invoice drafts")
        expect(confirmation).to_contain_text("10 Example Way")
        button(confirmation,"Continue").click()
        expect(queue.get_by_text("My Draft Board",exact=True)).to_be_visible()
        expect(draft(queue,"25 Example Way")).to_have_count(0)
        expect(card).to_contain_text("Customer PO SITE-15")
        expect(card).to_contain_text("Created by Document QA")
        expect(card).to_contain_text("Updated ")
        button(card,"Set aside").click()
        expect(button(card,"Resume draft")).to_be_visible()
        button(queue,"Close ×").click()
        button(workspace,"My Draft Board").click()
        receipt_doc=api.post(base+"/documents/invoice",data={"customer":"Prior Email Fixture","work":"Serviced rear entry.","items":[{"qty":1,"rate":35,"description":"Service"}]})
        assert receipt_doc.ok, receipt_doc.text()
        number=receipt_doc.json()["doc"]["number"]
        button(queue,"Invoices").click()
        expect(button(queue,"Prepare drafts")).to_have_count(0)
        ticket=queue.locator("article.billing-board-ticket").filter(has_text=number)
        expect(ticket).to_be_hidden()
        queue.locator("details.moses-work-bin > summary").filter(has_text="Saved documents").click()
        button(ticket,"Mark already emailed").click()
        queue.locator("details.moses-work-bin > summary").filter(has_text="Marked emailed").click()
        expect(ticket).to_contain_text("Marked emailed by Document QA")
        button(ticket,"Return to saved documents").click()
        expect(queue.locator("details.moses-work-bin > summary").filter(has_text="Saved documents")).to_be_visible()
        button(draft(queue,"10 Example Way"),"Resume draft").click()
        expect(draft(queue,"10 Example Way")).to_contain_text("Draft ready")
        button(queue,"Close ×").click()
        nav("#navJobFlow")
        button(workspace,"Moses — Job Flow assistant").click()
        expect(queue.get_by_role("button",name="Draft Board (2)",exact=True)).to_be_visible()
        labels=queue.locator(":scope > section > div").nth(1).get_by_role("button").all_text_contents()
        assert [label.rsplit(" (",1)[0] for label in labels]==["Estimates","Invoices","Purchase Orders","Draft Board","Supplier Pricing","Ready for Review"]
        expect(button(queue,"Draft estimates")).to_be_disabled()
        expect(all_rows).not_to_be_checked()
        for street in ("10 Example Way","25 Example Way"):
            draft(queue,street).get_by_role("switch").check()
        button(queue,"Draft estimates").click()
        confirm=page.get_by_role("dialog",name="Confirm estimate drafts")
        button(confirm,"Cancel").click()
        expect(draft(queue,"10 Example Way")).to_contain_text("Ready to prepare")
        button(queue,"Draft estimates").click()
        confirm.locator("label").filter(has_text="25 Example Way").get_by_role("switch").uncheck()
        button(confirm,"Continue").click()
        expect(draft(queue,"10 Example Way")).to_contain_text("Proposal Includes")
        button(queue,"Close ×").click()
        nav("#navEstimateInvoice")
        workspace.get_by_role('button',name='Draft Board',exact=False).click()
        expect(draft(queue,"10 Example Way")).to_contain_text("Proposal Includes")
        expect(draft(queue,"25 Example Way")).to_have_count(0)
        expect(button(queue,"Purchase orders")).to_have_count(0)
        button(queue,"Close ×").click()
        nav("#navJobFlow")
        button(workspace,"Moses — Job Flow assistant").click()
        queue.get_by_role("button",name="Purchase Orders (1)",exact=True).click()
        expect(queue).to_contain_text("Mock Supplier")
        button(queue,"Open purchase order").click()
        expect(page.locator("#upoDetails:visible")).to_be_visible()
        page.locator(".drawer-close:visible").last.click()
        expect(queue).to_be_visible()
        queue.get_by_role("button",name="Draft Board (3)",exact=True).click()
        button(queue,"Invoices").click()
        for label,title in (("QB linked","Set up QuickBooks customer"),("Moses · Job brief","Moses · Sample Properties")):
            trigger=button(draft(queue,"10 Example Way"),label)
            trigger.click()
            child=page.locator(".overlay").filter(has=page.get_by_text(title,exact=True)).last
            expect(child).to_be_visible()
            child.locator(".drawer-close").click()
            expect(trigger).to_be_focused()
        button(queue,"Close ×").click()
        page.locator("#workspaceMosesBubble").click()
        page.locator("#mosesActionCenterBtn").click()
        page.locator('button[data-moses-tab="invoice"]').click()
        action=page.locator('section.billing-board[data-moses-tab="invoice"]')
        mobile=draft(action,"10 Example Way")
        page.set_viewport_size({"width":390,"height":820})
        trigger=button(mobile,"QB linked")
        trigger.click()
        expect(page.locator(".drawer-title").filter(has_text="Set up QuickBooks customer")).to_be_visible()
        page.locator(".drawer-close:visible").last.click()
        expect(trigger).to_be_focused()
        expect(mobile).to_be_visible()
        page.set_viewport_size({"width":1440,"height":920})
        keys=page.locator("nav.moses-center-tabs button").evaluate_all("(buttons)=>buttons.map(b=>b.dataset.mosesTab)")
        assert keys==["estimate","invoice","purchase_orders","draft","review","work","dispatch","approval","inventory","quickbooks","delivery","sms"],keys
        def tab(kind):page.locator('button[data-moses-tab="'+kind+'"]').click()
        tab('dispatch')
        dispatch=page.locator('section[data-moses-tab=dispatch] .moses-ticket-link').first
        if dispatch.count():
            dispatch.click()
            page.locator('.drawer-close:visible').last.click()
            expect(dispatch).to_be_focused()
        tab('estimate')
        estimate=page.locator('section[data-moses-tab=estimate].billing-board')
        hold=estimate.locator('article').filter(has_text="Estimate Pricing")
        estimate.get_by_role('switch',name='Select all',exact=True).uncheck()
        hold.get_by_role('switch').check()
        button(estimate,'Prepare drafts').click()
        button(page.get_by_role('dialog',name='Confirm estimate drafts'),'Continue').click()
        hold=queue.locator('article').filter(has_text="Estimate Pricing")
        supplier=button(hold,'Request supplier quote')
        supplier.click()
        page.get_by_role('button',name='Close without saving').click()
        expect(supplier).to_be_focused()
        button(queue,'Close ×').click()
        tab('work')
        button(page,'Open Full Job Flow').click()
        expect(queue).to_be_visible()
        queue.get_by_role('button',name='Draft Board (4)',exact=True).click()
        button(queue,'Invoices').click()
        button(draft(queue,"10 Example Way"),'Moses · Job brief').click()
        page.locator(".drawer-close:visible").last.click()
        expect(queue).to_be_visible()
        button(queue,"Close ×").click()
        expect(button(page,'Open Full Job Flow')).to_be_focused()
        tab('inventory')
        for heading in ('Receiving','Van & warehouse stock'):
            page.locator('section[data-moses-tab=inventory] article').filter(has_text=heading).get_by_role('button').click()
            back=button(page,'Back to Action Center')
            expect(back).to_be_visible()
            back.click()
            expect(page.locator('section[data-moses-tab=inventory]')).to_be_visible()
        tab('quickbooks')
        for heading in ('Review invoices','Review purchase orders','Posting activity'):
            button(page,heading).click()
            button(page,'Back to Action Center').click()
            expect(page.locator('section[data-moses-tab=quickbooks]')).to_be_visible()
        tab('draft')
        button(page,'Draft Board').click()
        expect(queue).to_be_visible()
        button(queue,'Close ×').click()
        expect(button(page,'Draft Board')).to_be_focused()
        # Use the real local HTTP workflow for each send order. The fixture captures all delivery.
        endpoint=base+"/moses-action-center/pds/billing-board"
        review=base+"/pds-scheduling/paperwork/document-review"
        def post(url,data):
            result=api.post(url,data=data)
            assert result.ok,result.text()
            return result.json()
        expected_receipts = set()
        for street,kinds in [("10 Example Way",["estimate","invoice"]),("25 Example Way",["invoice","estimate"])]:
            ident=next(r["job_id"] for r in api.get(endpoint).json()["rows"] if r["address"]==street)
            def tasks():
                return set(next((j["review_documents"] for j in api.get(review).json()["jobs"] if j["id"]==ident),[]))
            def current(kind):
                return next(r for r in api.get(endpoint).json()["rows"] if r["job_id"]==ident and r["kind"]==kind)
            assert tasks()==set(kinds)
            for kind in kinds:
                post(endpoint+"/"+kind+"/"+ident+"/prepare",{"revision":current(kind)["revision"]})
            assert tasks()==set(kinds)
            for step,kind in enumerate(kinds):
                row=current(kind)
                # Complete the human review if the document needs a pricing confirmation.
                if row["issues"]:
                    editor=post(endpoint+"/"+kind+"/"+ident+"/prepare",{"revision":row["revision"]})["editor"]
                    res=api.put(endpoint+"/"+kind+"/"+ident,data={"editor":editor,"revision":row["revision"],"reviewed":True})
                    assert res.ok,res.text()
                    row=current(kind)
                preview=post(endpoint+"/"+kind+"/"+ident+"/email-review",{"number":row["number"],"revision":row["revision"]})
                assert tasks()==set(kinds[step:]),(street,kind,tasks())
                sent=post(endpoint+"/"+kind+"/"+ident+"/send",{"number":preview["number"],"proposal_id":preview["id"],"fingerprint":preview["fingerprint"]})
                assert sent["sent"] and tasks()==set(kinds[step+1:]),(street,sent,tasks())
                expected_receipts.add((street, ident, kind, preview["number"]))
        # Sent documents stay in the folded Emailed history, outside the active draft queue.
        streets = {receipt[0] for receipt in expected_receipts}
        assert all(row["address"] not in streets for row in api.get(endpoint).json()["rows"])
        history = [row for row in api.get(endpoint+"?saved=true").json()["rows"] if row["address"] in streets]
        assert len(history) == 4
        assert {(r["address"], r["job_id"], r["kind"], r["number"]) for r in history} == expected_receipts
        assert all(r["bucket"] == "Emailed" and r["archive_only"] and r["sent_at"]
                   and not r["draft"] and not r["email_ready"] for r in history)
        # A quoted job without field notes can use one explicitly chosen estimate.
        fresh=post(base+"/calendar/jobs",{"kind":"dispatch","date":"2026-12-08","customer":"Quoted Service Fixture","address":"90 Fixture Lane"})["job"]
        assert api.put(base+"/calendar/jobs/"+fresh["id"],data={"status":"Complete"}).ok
        quote=post(base+"/documents/estimate",{"job_id":fresh["id"],"job_number":fresh["job_number"],
            "customer":fresh["customer"],"work":"Proposal Includes - Rear entry repair","terms":"Net 30","tax_rate":0,
            "items":[{"qty":2,"rate":75,"description":"Closer service","kind":"labor"}]})["doc"]
        button(page,"Back to chat").click()
        nav("#navJobFlow")
        button(workspace,"Moses — Job Flow assistant").click()
        queue.get_by_role("button",name=re.compile(r"^Invoices \(")).click()
        quoted=draft(queue,"90 Fixture Lane")
        button(quoted,"Draft from estimate").click()
        source = queue.get_by_role("dialog", name="Confirm invoice drafts")
        expect(button(source, "Continue")).to_be_disabled()
        source.get_by_role("radio", name=re.compile(quote["number"])).check()
        button(source, "Continue").click()
        expect(quoted).to_contain_text(quote["number"])
        expect(quoted).to_contain_text("2 × $75.00")
        button(quoted,"Set aside").click()
        button(quoted,"Remove").click()
        expect(quoted).to_have_count(0)
        assert api.get(base+"/documents/estimate/"+quote["number"]+"/remaining-lines").json()["items"][0]["qty"]==2
        assert not errors,errors
        browser.close()
        print("Verified selected personal drafts, all four entry points, site identity, audit details, set-aside, PO, desktop and phone panel return.")

if __name__=="__main__":
    run_fixture(SERVER.replace("uvicorn.run",SETUP+JOBS+"\nuvicorn.run"),check)
