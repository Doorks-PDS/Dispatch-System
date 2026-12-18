"""Direct office invoice review with local, disposable records and a simulated email transport."""
from playwright.sync_api import expect, sync_playwright

from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


SEED = """
from app.services import pds_moses_batch as billing, moses_email_transport as transport
import os
os.environ.update(MOSES_DOCUMENTS_FROM="office@example.test",MOSES_PDS_DOCUMENT_SEND_ENABLED="true")
billing.qb_link=lambda *a: {"list_id":"sample"}
sent=[]
transport.ready=lambda *args:"resend"
def fake(*a,**kw):
    sent.append("simulated")
    return "local-delivery"
transport.send_resend_attachment=fake
@app.get("/local-sim")
def count():
    return {"sent":len(sent)}
for name,parts in [("Sample Depot","None"),("Sample Warehouse","screws")]:
    customer=s.crm_store.create_customer(dict(company_name=name,payment_terms="Net 45"))
    s.crm_store.confirm_billing_email(customer["id"],"","billing@example.test")
    job=s.calendar_store.create_job(dict(customer=name,kind="dispatch",address="44 Example Drive, Sample City, CA 90805",date="2026-12-07"))
    s.calendar_store.update_job(job["id"],dict(status="Complete",customer_id=customer["id"]))
    s.calendar_store.add_completion_form(job["id"],dict(form_kind="completion",date="2026-12-07",door_type="Storefront",
                technician_name="Field Crew",time_in="08:00",time_out="09:00",parts_used=parts,
                tech_notes="Adjusted the main closer and tested the door."))
"""


def check(base,chrome,screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=["--no-sandbox"])
        ctx=browser.new_context(viewport={"width":1280,"height":900})
        api=ctx.request
        for path,data in [("login",dict(username="documentqa",password=TEST_PASSWORD)),("login-pin",dict(pin=TEST_PIN))]:
            assert api.post(base+"/auth/"+path,data=data).ok
        api.post(base+"/pds-moses-center/morning-review")
        endpoint=base+"/moses-action-center/pds/billing-board"
        def rows():
            return api.get(endpoint).json()["rows"]
        for row in rows():
            if row["customer"].startswith("Sample "):
                saved=api.post(endpoint+"/invoice/"+row["job_id"]+"/prepare",data=dict(revision=row["revision"]))
                assert saved.ok,saved.text()
        needs=next(r for r in rows() if r["customer"]=="Sample Warehouse")
        assert not needs["can_stage"] and "Select the jobsite sales tax rate." in needs["issues"],needs
        result=api.put(endpoint+"/invoice/"+needs["job_id"],data=dict(revision=needs["revision"],editor=dict(tax_rate=8.25)))
        assert result.ok,result.text()
        page=ctx.new_page()
        errors=[]
        page.on("pageerror",lambda e:errors.append(str(e)))
        page.on("dialog",lambda d:(errors.append(d.message),d.dismiss()))
        page.set_default_timeout(15000)
        page.goto(base+"/ui")
        page.locator("#workspaceMosesBubble").click()
        page.locator("#mosesActionCenterBtn").click()
        page.locator('button[data-moses-tab="invoice"]').click()
        board=page.locator('section.billing-board[data-moses-tab="invoice"]')
        card=lambda text:board.locator("article").filter(has_text=text)
        def btn(node,name):
            return node.get_by_role("button",name=name,exact=True)
        def sends():
            return api.get(base+"/local-sim").json()["sent"]
        direct="Save & review email"
        ready=card("Sample Depot")
        verify=card("Sample Warehouse")
        expect(ready.locator(".billing-invoice-summary")).to_contain_text("Sample City")
        expect(ready).to_contain_text("Net 45")
        expect(ready).to_contain_text("$400.00")
        expect(verify).to_contain_text("8.25% · $2.06")
        expect(verify).to_contain_text("$427.06")
        for width in (1280,390,320,390):
            page.set_viewport_size(dict(width=width,height=870))
            for ticket in (ready,verify):
                expect(btn(ticket,direct)).to_be_visible()
                assert ticket.evaluate("n=>n.scrollWidth<=n.clientWidth+2")
            if screenshots and width!=320:
                ready.scroll_into_view_if_needed()
                page.screenshot(path=screenshots/f"invoice-{width}.png")
        expect(btn(verify,direct)).to_be_disabled()
        verify.get_by_role("checkbox",name="I verified these parts, quantities and prices.").check()
        btn(verify,direct).click()
        composer=page.get_by_role("dialog",name="Review PDS document email")
        expect(btn(composer,"Send email")).to_be_enabled()
        expect(composer).to_contain_text("Sample Warehouse")
        assert sends()==0
        btn(composer,"Close").click()
        expect(btn(verify,"Review email")).to_be_visible()
        assert sends()==0 and len(api.get(base+"/documents?type=invoice").json()["items"])==1
        btn(ready,direct).click()
        expect(composer).to_contain_text("Sample Depot")
        assert sends()==0
        btn(composer,"Send email").click()
        expect(composer).to_contain_text("Email accepted",timeout=15000)
        btn(composer,"Close").click()
        expect(ready).to_have_count(0)
        assert sends()==1 and len(api.get(base+"/documents?type=invoice").json()["items"])==2
        assert not errors,errors
        browser.close()
        print("Invoice summaries, optional line verification, cancel and one approved simulated email passed")


if __name__=="__main__":
    run_fixture(SERVER.replace("uvicorn.run(",SEED+"\nuvicorn.run("),check)
