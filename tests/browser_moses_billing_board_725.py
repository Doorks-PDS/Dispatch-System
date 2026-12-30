"""Exercise the batch office UI with disposable documents and a local-only mail adapter."""
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


SETUP = """
from app.services import pds_moses_batch as board, moses_email_transport as transport
import os
os.environ.update(MOSES_DOCUMENTS_FROM="office@example.test",MOSES_PDS_DOCUMENT_SEND_ENABLED="true")
board.qb_link=lambda request,job: None if job["customer"]=="No Desktop match" else {"list_id":"fixture"}
transport.ready=lambda *args: "resend"
transport.send_resend_attachment=lambda *args,**kwargs:"fixture-delivery"
for customer in ("North Entry","South Entry","Third Entry","West Entry","The Irvine Company","The Cheesecake Factory","No field notes","No Desktop match"):
    account=s.crm_store.create_customer({"company_name":customer})
    s.crm_store.confirm_billing_email(account["id"],"","ap@example.test")
    job=s.calendar_store.create_job({"customer":customer,"customer_id":account["id"],"kind":"dispatch",
                                    "address":"20 Entry St","date":"2026-12-07"})
    s.calendar_store.update_job(job["id"],{"status":"Complete","customer_id":account["id"]})
    if customer!="No field notes":
        s.calendar_store.add_completion_form(job["id"],{"date":"2026-12-07","form_kind":"completion","time_in":"08:00",
            "time_out":"10:00","technician_name":"Field A","door_type":"Storefront Door","parts_used":"None",
            "tech_notes":"Adjusted the entrance door closer and tested the closing speed."})
for name,scope in [("Estimate Labor","Adjust the entry closer and test closing speed."),("Estimate Pricing","Replace the hollow metal door and frame.")]:
    account=s.crm_store.create_customer({"company_name":name,"email":"buyer@example.test"})
    job=s.calendar_store.create_job({"customer":name,"kind":"sales_lead","date":"2026-12-07","email":"buyer@example.test"})
    s.calendar_store.update_job(job["id"],{"customer_id":account["id"],"status":"Quote"})
    s.calendar_store.add_completion_form(job["id"],{"date":"2026-12-07","time_in":"08:00","time_out":"10:00",
        "technician_name":"Field A","door_type":"Storefront Door","recommendations":scope,"ready_to_quote":True,
        "time_required":"2 hours single tech","parts_required":"None"})
"""


def check(base,chrome,screenshots):
    with sync_playwright() as playwright:
        browser=playwright.chromium.launch(executable_path=chrome,args=["--no-sandbox"])
        ctx=browser.new_context(viewport={"width":1450,"height":960})
        api=ctx.request
        assert api.post(base+"/auth/login",data={"username":"documentqa","password":TEST_PASSWORD}).ok
        assert api.post(base+"/auth/login-pin",data={"pin":TEST_PIN}).ok
        page=ctx.new_page()
        failures=[]
        page.on("pageerror",lambda e:failures.append(str(e)))
        page.on("dialog",lambda d:d.accept())
        for prompt,kinds in (
            ("Can you pull up the six invoices, leave the one missing notes for me, and show the estimates waiting for supplier pricing?",{"estimate","invoice"}),
            ("Open the billing draft board",{"estimate","invoice"}),
            ("Show my invoice drafts. Please don’t send anything.",{"invoice"}),
        ):
            response=api.post(base+"/doorks-assistant/chat",data={"message":prompt})
            assert response.ok,response.text()
            answer=response.json()
            assert answer["read_only"] and {v["kind"] for v in answer["navigation"]}==kinds,answer
        delivery=api.get(base+"/crm/document-delivery").json()["items"]
        account=next(c for c in delivery if c["name"]=="Estimate Labor")
        assert api.patch(base+"/crm/document-delivery/"+account["id"],data={"estimate":True,"url":"https://fixture.example.test/upload"}).ok
        ctx.route("https://fixture.example.test/**",lambda route:route.fulfill(body="Fixture portal"))
        page.goto(base+"/ui")
        page.locator("#workspaceMosesBubble").click()
        page.locator("#mosesActionCenterBtn").click()
        page.locator('button[data-moses-tab="draft"]').click()
        page.locator('section[data-moses-tab="draft"]').get_by_role("button",name="Invoice drafts (0)").click()
        queue=page.locator("#pdsMosesWorkQueue")
        expect(queue).to_contain_text("No jobs in this queue.")
        queue.get_by_role("button",name="Close ×").click()
        page.locator('button[data-moses-tab="invoice"]').click()
        board=page.locator('section.billing-board[data-moses-tab="invoice"]')
        card=lambda name:board.locator("article").filter(has_text=name)
        expect(card("No field notes")).to_contain_text("Manual entry needed")
        expect(card("No Desktop match")).to_contain_text("Link QuickBooks")
        expect(board.get_by_role("switch",name="Select all")).not_to_be_checked()
        board.get_by_role("switch",name="Select all").check()
        card("South Entry").get_by_role("switch").uncheck()
        board.get_by_role("button",name="Prepare drafts").click()
        page.get_by_role("dialog",name="Confirm invoice drafts").get_by_role("button",name="Continue").click()
        board=queue.locator("section.billing-board")
        expect(card("North Entry")).to_contain_text("Single tech labor",timeout=25000)
        expect(card("South Entry")).to_have_count(0)
        expect(card("No Desktop match")).to_contain_text("Single tech labor")
        endpoint=base+"/moses-action-center/pds/billing-board"
        records=lambda:api.get(endpoint).json()["rows"]
        assert not any(x["number"] for x in records())
        card("North Entry").get_by_role("button",name="Open invoice").click()
        work=page.locator("#doc_work")
        expect(work).to_be_visible(timeout=8000)
        assert work.input_value().startswith("Invoice Includes -")
        work.fill(work.input_value().replace("Invoice Includes -","Invoice Includes - Reviewed"))
        page.get_by_role("button",name="Save board draft").click()
        expect(work).to_be_hidden()
        expect(card("North Entry")).to_contain_text("Reviewed")
        expect(card("North Entry").get_by_role("switch")).not_to_be_checked()
        card("North Entry").get_by_role("switch").check()
        for name in ("Third Entry","West Entry","The Irvine Company","The Cheesecake Factory"):
            card(name).get_by_role("switch").check()
        board.get_by_role("button",name="Save & review",exact=True).click()
        expect(board.get_by_text("Ready to email (3)",exact=True)).to_be_visible()
        expect(board.get_by_text("Ready to upload (2)",exact=True)).to_be_visible()
        # The office shell can open saved line-item documents without the shared ticket module.
        page.evaluate("window.DoorksSharedTicket=undefined")
        with page.expect_download() as download:
            card("The Irvine Company").get_by_role("button",name="Upload",exact=True).click()
        assert download.value.suggested_filename.lower().endswith(".pdf")
        upload=page.get_by_role("dialog",name="Invoice ready to upload")
        expect(upload.get_by_text("Amount",exact=True)).to_be_visible()
        expect(upload.get_by_placeholder("https://")).to_be_visible()
        upload.get_by_placeholder("https://").fill("https://fixture.example.test/new")
        with ctx.expect_page() as portal:
            upload.get_by_role("button",name="Save URL & open portal").click()
        portal.value.wait_for_url("https://fixture.example.test/new")
        portal.value.close()
        upload.get_by_role("button",name="Done").click()
        card("The Irvine Company").get_by_role("button",name="Email",exact=True).click()
        composer=page.get_by_role("dialog",name="Review PDS document email")
        composer.get_by_role("combobox",name="Email purpose").select_option("po_update")
        expect(composer).to_contain_text("Please update the purchase order")
        composer.get_by_role("button",name="Send email",exact=True).click()
        expect(composer).to_contain_text("Email accepted",timeout=10000)
        composer.get_by_role("button",name="Close",exact=True).click()
        card("North Entry").get_by_role("button",name="Review email").click()
        expect(composer).to_contain_text("North Entry")
        composer.get_by_role("button",name="Send email",exact=True).click()
        expect(composer).to_contain_text("Email accepted",timeout=10000)
        composer.get_by_role("button",name="Close",exact=True).click()
        expect(card("North Entry")).to_have_count(0)
        expect(card("Third Entry").get_by_role("button",name="Review email")).to_be_visible()
        expect(card("The Cheesecake Factory").get_by_role("button",name="Print PDF")).to_be_visible()
        queue.get_by_role('button',name='Close ×').click()
        page.locator('button[data-moses-tab="estimate"]').click()
        estimates=page.locator('section.billing-board[data-moses-tab="estimate"]')
        estimates.get_by_role("switch",name="Select all").check()
        estimates.get_by_role("button",name="Prepare drafts").click()
        page.get_by_role("dialog",name="Confirm estimate drafts").get_by_role("button",name="Continue").click()
        estimates=queue.locator("section.billing-board")
        good=estimates.locator("article").filter(has_text="Estimate Labor")
        hold=estimates.locator("article").filter(has_text="Estimate Pricing")
        expect(good).to_contain_text("Proposal Includes -")
        hold.locator("summary").filter(has_text="Review notes").click()
        expect(hold).to_contain_text("Supplier pricing")
        expect(hold.get_by_role("button",name="Request supplier quote")).to_be_visible()
        good.get_by_role("switch").check()
        estimates.get_by_role("button",name="Save & review",exact=True).click()
        expect(estimates.get_by_text("Ready to upload (1)",exact=True)).to_be_visible()
        with ctx.expect_page() as portal, page.expect_download() as download:
            good.get_by_role("button",name="Upload",exact=True).click()
        assert download.value.suggested_filename.lower().endswith(".pdf")
        portal.value.wait_for_url("https://fixture.example.test/upload")
        portal.value.close()
        estimate_upload=page.get_by_role("dialog",name="Estimate ready to upload")
        expect(estimate_upload.get_by_text("Amount",exact=True)).to_be_visible()
        estimate_upload.get_by_role("button",name="Done").click()
        page.set_viewport_size({"width":390,"height":820})
        expect(good).to_be_visible()
        assert good.evaluate("n=>n.scrollWidth<=n.clientWidth+2")
        page.set_viewport_size({"width":1450,"height":960})
        # A standalone native sales estimate with two suppliers: import one order at vendor cost.
        def post(path,payload):
            response=api.post(base+path,data=payload)
            assert response.ok,response.text()
            return response.json()
        items=[]
        for code,vendor,rate in [("SENS-A","Fixture Supplier A",22),("ROLLER-B","Fixture Supplier B",41)]:
            supplier=post("/pds-purchase-orders/suppliers",{"data":{"name":vendor}})["item"]
            part=post("/data/parts",{"part_number":code,"description":code,"price":180,"supplier_rate":rate,
                                     "supplier":vendor,"supplier_id":supplier["id"]})["item"]
            items.append({"code":code,"catalog_part_id":part["id"],"description":code,"qty":2,"rate":180,"kind":"part"})
        sales=post("/documents/estimate",{"customer":"Sales Customer","items":items})["doc"]
        page.reload()
        page.locator("#navEstimateInvoice").evaluate("b=>b.click()")
        page.locator("#pdsBusinessCards").get_by_text("Purchase Orders",exact=True).click()
        expect(page.locator("#upoList")).to_contain_text("Showing")
        page.locator("#upoNew").click()
        use=page.locator("#upoUseEstimate")
        page.locator("#upoEstimateSearch").fill(sales["number"])
        page.locator("#upoEstimateResults button").filter(has_text=sales["number"]).click()
        expect(page.locator("#upoEstimateSelected")).to_contain_text(sales["number"])
        vendors=page.get_by_label("Supplier for estimate parts")
        expect(use).to_be_disabled()
        vendors.select_option(label="Fixture Supplier A")
        use.click()
        expect(page.locator("#upoLines tr")).to_have_count(1)
        expect(page.locator("#upoLines [data-key=item]")).to_have_value("SENS-A")
        expect(page.locator("#upoLines [data-key=rate]")).to_have_value("22")
        expect(page.locator("#upoEditor [name=customer]")).to_have_value("Sales Customer")
        with page.expect_response(lambda r:r.url==base+"/pds-purchase-orders" and r.request.method=="POST") as saved:
            page.locator("#upoSave").click()
        assert saved.value.ok,saved.value.text()
        po=api.get(base+"/pds-purchase-orders").json()["items"][0]
        assert (po["vendor"],po["salesperson"],po["customer"])==("Fixture Supplier A","DQ","Sales Customer")
        assert not failures,failures
        browser.close()
        print("Verified both batch boards, Moses chat routing, a simulated invoice delivery, supplier holds, mobile tickets and a sales-estimate PO at vendor cost.")


if __name__=="__main__":
    run_fixture(SERVER.replace("uvicorn.run",SETUP+"\nuvicorn.run"),check)
