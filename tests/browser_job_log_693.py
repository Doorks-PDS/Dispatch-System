"""Exercise compiled history and save-time dispatch numbering on desktop and phone."""
from browser_moses_office_662 import FIXTURE_SERVER, run_fixture, sync_playwright
from playwright.sync_api import expect

SERVER = FIXTURE_SERVER.replace("import uvicorn", """import uvicorn
from app.services import pds_job_log
pds_job_log.office_day=lambda:'2026-12-05'
""").replace("uvicorn.run(app,", """s.calendar_store.create_job(dict(kind='dispatch',date='2026-12-01',job_number='1226-23',customer='Earlier customer',contact='J Morgan',job_notes='Repair closer'))
data=s.calendar_store._load()
data.pop('job_log_compiled',None)
s.calendar_store._save(data)
s.calendar_store._ensure_schema()
uvicorn.run(app,""")


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=["--no-sandbox"])
        ctx=browser.new_context(viewport={"width":1440,"height":900})
        api=ctx.request
        assert api.get(base+"/pds-job-log").status in (401,403)
        for path,body in [("login",dict(username="officeqa",password="localtest-only-662")),("login-pin",dict(pin="8341"))]:
            assert api.post(base+"/auth/"+path,data=body).ok
        page=ctx.new_page()
        page.set_default_timeout(8500)
        errors=[]
        page.on("pageerror",lambda e:errors.append(str(e)))
        page.goto(base+"/ui")
        page.get_by_role("button",name="Job Log",exact=True).click()
        root=page.locator(".jl-page")
        expect(root.get_by_text("December 2026")).to_be_visible()
        expect(root.get_by_role("button",name="Import starting CSV")).to_have_count(0)
        expect(root.get_by_text("Next #1226-24")).to_be_visible()
        refs=root.locator("tbody tr td:first-child button").all_text_contents()
        assert refs==["1226-23","1226-2","1226-1"], refs
        root.get_by_role("button",name="1226-23").click()
        expect(page.locator(".jl-details")).to_contain_text("J Morgan")
        expect(page.get_by_role("button",name="Open dispatch ticket")).to_be_visible()
        page.locator(".drawer-close:visible").last.click()
        root.get_by_role("button",name="← Calendar").click()
        page.get_by_role("button",name="New Intake",exact=True).click()
        page.get_by_role("button",name="New Dispatch",exact=True).click()
        intake=page.locator(".pds-office-intake")
        for _ in range(2):
            expect(intake.locator("#nj_job_number")).to_have_value("1226-24")
            intake.get_by_role("button",name="Cancel",exact=True).click()
            expect(intake).to_have_count(0)
            page.get_by_role("button",name="New Intake",exact=True).click()
            page.get_by_role("button",name="New Dispatch",exact=True).click()
        intake.locator("#nj_customer").fill("Alexandria Properties")
        expect(intake.locator("#nj_job_number")).to_have_value("1226-24")
        assert intake.locator("#nj_job_number").evaluate("el=>el.readOnly")
        expect(intake.get_by_label("Called in by",exact=True)).to_be_hidden()
        intake.locator("#nj_contact").fill("Site Manager")
        intake.get_by_label("Different caller").check()
        intake.get_by_label("Called in by",exact=True).fill("Dana Example")
        intake.locator("#nj_date").fill("2026-12-07")
        intake.get_by_role("button",name="Save",exact=True).click()
        expect(intake).to_have_count(0)
        expect(page.locator('.cal-cell[data-date="2026-12-07"]')).to_contain_text("Alexandria Properties")
        page.locator("#navEstimateInvoice").evaluate("b=>b.click()")
        page.locator("#pdsBusinessCards").get_by_text("Job Log",exact=True).click()
        expect(root.get_by_text("Next #1226-25")).to_be_visible()
        for width in (1440,390,320):
            page.set_viewport_size({"width":width,"height":900})
            assert root.evaluate("el=>el.scrollWidth<=el.clientWidth+2"),width
            assert root.locator("table").bounding_box()["width"]<=width
        root.get_by_role("button",name="1226-24").click()
        info=page.locator(".jl-details")
        expect(info).to_contain_text("Site Manager")
        expect(info).to_contain_text("Jason QA")
        info.get_by_role("button",name="Dana Example").click()
        expect(page.get_by_text("dana@example.test",exact=True)).to_be_visible()
        page.locator(".drawer-close:visible").last.click()
        page.get_by_role("button",name="Open dispatch ticket").click()
        expect(page.locator(".pds-office-ticket").last).to_contain_text("Alexandria Properties")
        page.locator(".pds-office-ticket").last.get_by_role("button",name="Edit",exact=True).click()
        expect(page.locator("#ej_job_number")).to_have_value("1226-24")
        assert page.locator("#ej_job_number").evaluate("el=>el.readOnly")
        page.locator(".drawer-close:visible").last.click()
        page.locator(".drawer-close:visible").last.click()
        page.locator(".drawer-close:visible").last.click()
        root.get_by_label("Next month").click()
        expect(root.get_by_text("January 2027")).to_be_visible()
        expect(root.get_by_text("Next #0127-1")).to_be_visible()
        root.get_by_label("Previous month").click()
        expect(root.get_by_role("button",name="1226-23")).to_be_visible()
        root.get_by_role("button",name="← Business Hub").click()
        page.locator("#headerCalendarBtn").evaluate("b=>b.click()")
        expect(page.locator("#workspaceActions").get_by_role("button",name="Job Log")).to_be_visible()
        assert not errors,errors
        browser.close()
        print("Verified monthly compilation, read-only numbering, caller override and linked tickets on desktop and phone.")


if __name__=="__main__":
    run_fixture(SERVER,check)
