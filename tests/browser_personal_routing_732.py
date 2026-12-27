"""Exercise the routing settings, queue counts and personal board with separate accounts."""
import re
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture

EXTRA = f"""
for username,name,role in (("estimator","Office Estimator","office"),("formerlead","Nicholas Serrano","lead"),("roller","Dave Cresswell","office"),("invoiceoffice","Jason Brewster","office_admin"),("fieldtech","Test Tech","tech")):
    s.users_store.create_user(username=username,name=name,role=role,active=True,email=username+"@example.test",password={TEST_PASSWORD!r},pin={TEST_PIN!r})
for customer,door in (("Sliding Entry Fixture","Automatic Door"),("Warehouse Fixture","Roll Up")):
    job=s.calendar_store.create_job({{"customer":customer,"date":"2026-12-08","address":"One Example Street","kind":"dispatch"}})
    s.calendar_store.add_completion_form(job["id"],{{"form_kind":"completion","date":"2026-12-08","time_in":"09:00","time_out":"10:00","door_type":door,"technician_name":"Field Lead","tech_notes":"Adjusted the door.","recommendations":"Replace the damaged guide.","parts_used":"None"}})
    s.calendar_store.update_job(job["id"],{{"status":"Complete/Quote"}})
"""


def check(base,chrome,screenshots):
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=chrome,args=["--no-sandbox"])
        def login(user,width=1366):
            ctx=browser.new_context(viewport={"width":width,"height":900})
            for endpoint,body in [("login",{"username":user,"password":TEST_PASSWORD}),("login-pin",{"pin":TEST_PIN})]:
                assert ctx.request.post(base+"/auth/"+endpoint,data=body).ok
            page=ctx.new_page()
            page.set_default_timeout(9000)
            page.goto(base+"/ui")
            return page,ctx.request
        def nav(page,id):page.locator(id).evaluate("b=>b.click()")
        def button(host,label):return host.get_by_role("button",name=label,exact=True)
        admin,api=login("documentqa")
        nav(admin,"#navJobFlow")
        for key,url in [("Ready for Review","/moses-pds-email/review-queue"),("Supplier quote needed","/doorks-assistant/pds/supplier-quote-needs"),("QuickBooks","/moses-action-center/pds/quickbooks-queue")]:
            response=api.get(base+url)
            assert response.ok,(key,response.status)
            result=response.json()
            badge=admin.locator(".pds-flow-filter").filter(has_text=key).locator(".badge")
            expect(badge).to_be_visible()
            expect(badge).to_have_text(str(result.get("count",len(result.get("items",[])))))
        def business(page,label):
            nav(page,"#navEstimateInvoice")
            page.locator("#pdsBusinessCards").get_by_text(label,exact=True).click()
        business(admin,"Business Settings")
        admin.get_by_role("button",name=re.compile("Document assignments")).click()
        expect(admin.get_by_label("Invoice owner")).to_contain_text("Jason Brewster")
        settings=api.get(base+"/pds-scheduling/paperwork/document-routing").json()
        names={p["id"]:p["name"] for p in settings["staff"]}
        assert names[settings["settings"]["invoice_owner"]]=="Jason Brewster"
        assert admin.get_by_label("Roll Up",exact=True).locator("option:checked").inner_text()=="Dave Cresswell"
        assert set(p["role"] for p in settings["staff"]) <= {"office","office_admin"}
        assert not {"Nicholas Serrano", "Test Tech"}.intersection(names.values())
        assert admin.get_by_label("Automatic Door",exact=True).input_value()==""
        admin.get_by_label("Automatic Door",exact=True).select_option(label="Office Estimator")
        admin.get_by_label("Storefront Door",exact=True).select_option(label="Dave Cresswell")
        with admin.expect_response(lambda r:r.url.endswith("/document-routing/apply") and r.request.method=="POST") as applied:
            button(admin,"Save assignments").click()
        assert applied.value.ok,applied.value.text()
        expect(admin.get_by_role("status").filter(has_text="Assignments saved.")).to_be_visible()
        button(admin,"← Business Settings").click()
        business(admin,"Billing settings")
        button(admin,"+ City").click()
        admin.get_by_label("City",exact=True).last.fill("Sample City")
        admin.get_by_label("Rate %",exact=True).last.fill("7.125")
        button(admin,"+ Term").click()
        admin.get_by_label("Term",exact=True).last.fill("Sample 10")
        admin.locator("#ps_default_terms").select_option(label="Sample 10")
        button(admin,"Save Billing Settings").click()
        expect(admin.locator("#ps_status")).to_have_text("Billing settings saved.")
        pricing=api.get(base+"/pricing").json()
        assert {"city":"Sample City","rate":7.125} in pricing["tax_cities"]
        assert pricing["default_terms"]=="Sample 10"
        button(admin,"← Business Hub").click()
        expect(admin.locator("#pdsBusinessCards")).to_be_visible()
        office,staff=login("estimator",390)
        assert staff.get(base+"/pds-scheduling/paperwork/document-routing").status==403
        nav(office,"#navMyAssignments")
        expect(office.get_by_role("heading",name=re.compile("My Assigned Quotes"))).to_contain_text("(1)")
        quote=office.locator(".pds-draft-toolbar").filter(has_text="My Assigned Quotes")
        go=button(quote,"Moses · Draft estimates")
        expect(go).to_be_disabled()
        quote.get_by_role("switch",name="Select all").check();go.click()
        confirm=office.get_by_role("dialog",name="Confirm estimate drafts")
        expect(confirm).to_contain_text("Sliding Entry Fixture")
        expect(confirm).not_to_contain_text("Warehouse Fixture")
        button(confirm,"Continue").click()
        panel=office.locator("#pdsMosesWorkQueue")
        expect(panel.locator("article").filter(has_text="Sliding Entry Fixture")).to_be_visible()
        expect(panel.locator("article").filter(has_text="Warehouse Fixture")).to_have_count(0)
        ticket=panel.locator("article").filter(has_text="Sliding Entry Fixture")
        button(ticket,"Open estimate").click()
        drawer=office.locator(".drawer").last
        expect(button(drawer,"Save board draft")).to_be_visible()
        expect(drawer.locator("#doc_terms")).to_have_value("Sample 10")
        button(drawer,"Save board draft").click()
        expect(drawer).not_to_be_visible()
        report=staff.get(base+"/moses-action-center/pds/billing-board?personal=true&saved=true").json()
        assert [r["customer"] for r in report["rows"]] == ["Sliding Entry Fixture"]
        if screenshots:
            office.screenshot(path=str(screenshots/"personal-mobile.png"))
            admin.screenshot(path=str(screenshots/"business-desktop.png"))
        for user in ("formerlead","fieldtech"):
            tech,tapi=login(user,390)
            assert tapi.get(base+"/auth/me").json()["user"]["role"]=="tech"
            routing=base+"/pds-scheduling/paperwork/document-routing"
            assert tapi.get(routing).status==403
            assert tapi.post(routing+"/apply").status==403
            assert tapi.get(base+"/moses-action-center/pds/billing-board?personal=true").status==403
            nav(tech,"#navMyAssignments")
            expect(tech.locator(".pds-personal-schedule")).to_be_visible()
            expect(tech.locator(".pds-draft-toolbar")).to_have_count(0)
            expect(button(tech,"My Draft Board")).not_to_be_visible()
            tech.context.close()
        browser.close()
    print("Passed initial office queue counts, admin settings, billing round trip, personal office drafts and field permissions after role consolidation.")


if __name__=="__main__":
    run_fixture(SERVER.replace("uvicorn.run",EXTRA+"\nuvicorn.run"),check)
