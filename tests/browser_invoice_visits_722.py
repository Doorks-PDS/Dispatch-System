"""Check combined visit descriptions, billed crew hours and catalog choices on desktop."""
import base64
import re

from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture

PARTS = """
from types import SimpleNamespace
from app.routers.data import _parts_path, _write_json_file
_write_json_file(_parts_path(SimpleNamespace(app=app)),{"items":[
    {"id":"fixture-guide","part_number":"QA722","description":"Sliding door guide","price":20}
]})
"""


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome,args=["--no-sandbox"])
        ctx = browser.new_context(viewport={"width":1360,"height":920})
        api = ctx.request
        assert api.post(base+"/auth/login",data={"username":"documentqa","password":TEST_PASSWORD}).ok
        assert api.post(base+"/auth/login-pin",data={"pin":TEST_PIN}).ok
        job = api.get(base+"/calendar/jobs").json()["jobs"][0]
        first = {"id":"a","form_kind":"completion","form_date":"2026-10-01","time_in":"09:00","time_out":"11:00",
                 "door_type":"Automatic Doors","door_location":"Auto Door by Bar","technician_name":"Field A",
                 "tech_notes":"Adjusted the rollers and realigned the breakout panel.","visit_id":"primary","parts_used":"Van stock used: 1 × QA722 [fixture-guide]"}
        second = {**first,"id":"b","visit_id":"","technician_name":"Field B","door_location":"Slider by the Bar",
                  "tech_notes":"Adjusted rollers. Tested the safety sensor.","parts_used":"Van stock used: 1 × QA722 [fixture-guide]"}
        assert api.put(base+"/calendar/jobs/"+job["id"],data={"completion_forms":[first,second],"status":"Complete"}).ok
        png=base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a2uYAAAAASUVORK5CYII=")
        for target in ("attachments","completion/a/attachments"):
            result=api.post(base+"/calendar/jobs/"+job["id"]+"/"+target,multipart={"files":{"name":"test-door.png","mimeType":"image/png","buffer":png}})
            assert result.ok,result.text()
        estimate=api.post(base+"/documents/estimate",data={
            "job_id":job["id"],"job_number":job["job_number"],"customer":job["customer"],
            "work":"Proposal Includes - Bar door repair\nReplace the door guide.",
            "items":[dict(code="QUOTED",description="Approved work",kind="part",qty=3,rate=45,taxable=True)]
        })
        assert estimate.ok,estimate.text()
        quote=estimate.json()["doc"]
        page=ctx.new_page()
        page.on("dialog",lambda dialog:dialog.accept())
        page.set_default_timeout(9000)
        page.goto(base+"/ui")
        page.locator("#navAllJobs").evaluate("button=>button.click()")
        page.locator(".jobrow").filter(has_text=job["customer"]).first.click()
        page.locator(".drawer").last.get_by_role("button",name="Invoice",exact=True).click()
        expect(page.locator("#helper_continue")).to_have_count(0)
        choice=page.get_by_role('dialog',name='Invoice from an estimate?')
        expect(choice).to_contain_text(quote['number'])
        choice.get_by_role('button',name='Cancel').click()
        reference=page.get_by_role("complementary",name="Job paperwork")
        expect(reference).to_be_visible()
        expect(reference.locator(".doc-reference-form")).to_have_count(2)
        expect(reference).to_contain_text("Field B")
        expect(reference.locator(".pds-photo-feature")).to_have_count(2)
        for photo in reference.locator(".pds-photo-feature img").all():
            photo.scroll_into_view_if_needed()
            expect(photo).to_have_js_property("naturalWidth",1)
        reference.locator(".doc-reference-scroll").evaluate("e=>e.scrollTop=0")
        expect(page.locator("#doc_source_form option:checked")).to_have_text("Combine saved forms by visit")
        body=page.locator("#doc_work")
        expect(body).to_have_value(re.compile("Invoice Includes - Bar Automatic Door Repairs"))
        text=body.input_value()
        assert text.lower().count("adjusted")==1 and "safety sensor" in text and "\nDescription\n" not in text
        expect(page.locator("#doc_items tr")).to_have_count(4)
        assert reference.bounding_box()["x"]+reference.bounding_box()["width"]<=page.locator(".billing-editor").bounding_box()["x"]
        body.fill("Wording reviewed by office.")
        reference.get_by_role("button",name="Collapse job paperwork").click()
        expect(reference).to_be_hidden()
        page.get_by_role("button",name="Job paperwork",exact=True).click()
        expect(reference).to_be_visible()
        width=reference.bounding_box()["width"]
        dock=page.locator(".moses-quick-dock")
        expect(dock).to_be_visible()
        assert dock.bounding_box()["x"] < page.viewport_size["width"]/2
        page.get_by_role("button",name="Expand editor to full screen").click()
        expect(reference).to_be_visible()
        assert abs(reference.bounding_box()["width"]-width)<2
        editor=page.locator(".billing-drawer.document-editor-expanded")
        available_width=page.locator(".doc-split-workspace").last.evaluate("el => el.clientWidth")
        assert abs(editor.bounding_box()["width"]+width-available_width)<3
        reference.get_by_role("button",name="Collapse job paperwork").click()
        expect(reference).to_be_hidden()
        assert abs(editor.bounding_box()["width"]-available_width)<3
        page.get_by_role("button",name="Job paperwork",exact=True).click()
        expect(editor).to_be_visible()
        expect(reference).to_be_visible()
        page.get_by_role("button",name="Collapse editor to side panel").click()
        expect(reference).to_be_visible()
        expect(body).to_have_value("Wording reviewed by office.")
        page.get_by_role("button",name="Reported labor & parts").click()
        panel=page.locator(".drawer").last
        expect(panel).to_contain_text("1 × QA722")
        expect(panel.get_by_text(re.compile("Field [AB].*Van stock"))).to_have_count(2)
        panel.locator(".drawer-close").click()
        rows=page.locator("#doc_items tr").evaluate_all("""rows=>rows.map(tr=>
            Object.fromEntries([...tr.querySelectorAll('[data-k]')].map(e=>[e.dataset.k,e.value])))""")
        assert [row["qty"] for row in rows if row.get("code")=="QA722"]==["1"]
        assert [row["qty"] for row in rows if row.get("code")=="CREW"]==["2"]
        page.get_by_text("Use a linked estimate",exact=True).click()
        page.get_by_label("Saved estimate to use for this invoice").select_option(quote["filename"])
        page.get_by_role("button",name="Use estimate lines").click()
        expect(page.locator("#doc_items tr")).to_have_count(1)
        expect(page.locator("#doc_items [data-k=qty]")).to_have_value("3")
        expect(page.locator("#doc_items [data-k=code]")).to_have_value("QUOTED")
        page.get_by_role("button",name="Return to field-form invoice").click()
        expect(body).to_have_value("Wording reviewed by office.")
        expect(page.locator("#doc_items tr")).to_have_count(4)
        page.set_viewport_size({"width":390,"height":844})
        page.reload()
        page.locator("#navAllJobs").evaluate("button=>button.click()")
        page.locator(".jobrow").filter(has_text=job["customer"]).first.click()
        page.locator(".drawer").last.get_by_role("button",name="Estimate",exact=True).click()
        ref=page.get_by_role("complementary",name="Job paperwork",include_hidden=True)
        expect(ref).to_be_hidden()
        expect(dock).to_be_visible()
        expect(page.locator("#part_lookup")).to_be_attached()
        page.wait_for_function("document.querySelector('.moses-quick-dock').getBoundingClientRect().left < innerWidth / 2")
        page.get_by_role("button",name="Expand editor to full screen").click()
        page.get_by_role("button",name="Job paperwork",exact=True).click()
        expect(ref).to_be_visible()
        ref.get_by_role("button",name="Collapse job paperwork").click()
        expect(page.locator(".billing-drawer.document-editor-expanded")).to_be_visible()
        expect(page.locator("#doc_work")).to_be_visible()
        page.set_viewport_size({"width":1360,"height":920})
        for kind in ("Invoices","Estimates"):
            page.goto(base+"/ui")
            page.get_by_role("button",name="Business Hub",exact=False).first.click()
            page.locator("#pdsBusinessCards").get_by_text(kind,exact=True).click()
            page.locator("#doc_new_button").click()
            expect(page.locator("#doc_work")).to_be_visible()
            expect(page.locator(".doc-field-reference")).to_have_count(0)
        browser.close()
        print("Verified one crew charge and one sensor, job and form images, independent panes, mobile and blank editors.")


if __name__=="__main__":
    run_fixture(SERVER.replace("uvicorn.run",PARTS+"\nuvicorn.run"),check)
