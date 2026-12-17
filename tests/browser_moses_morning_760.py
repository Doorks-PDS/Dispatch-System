"""Exercise the Pacific reminder, its grouped queue link and queue search in a real workspace."""
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import CENTER_PIN, SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture

CLOCK = """
from datetime import datetime
from app.routers import pds_moses_center
class Morning(datetime):
    @classmethod
    def now(cls,tz=None):
        return datetime(2026,12,11,8,0,tzinfo=tz)
pds_moses_center.datetime=Morning
from types import SimpleNamespace
for number in range(6):
    item=pds_moses_center.Input(sender="Buyer <buyer@example.test>",subject=f"Dock door service request {number}",body="Please repair the closer.")
    pds_moses_center.store(SimpleNamespace(app=app),item,f"inquiry-{number}",auto_route=True)
"""


def check(base, chrome, screenshots):
    with sync_playwright() as playwright:
        browser=playwright.chromium.launch(executable_path=chrome,args=["--no-sandbox"])
        context=browser.new_context(timezone_id="America/Los_Angeles")
        context.add_init_script("""window.__spoken=[];
            Object.defineProperty(window,'speechSynthesis',{value:{
                getVoices:()=>[],resume(){},cancel(){},speak(u){window.__spoken.push(u.text);u.onend?.();}
            }});""")
        api=context.request
        assert api.post(base+"/auth/login",data={"username":"documentqa","password":TEST_PASSWORD}).ok
        assert api.post(base+"/auth/login-pin",data={"pin":TEST_PIN}).ok
        assert api.post(base+'/pds-moses-center/unlock',data={'pin':CENTER_PIN}).ok
        page=context.new_page()
        page.set_default_timeout(7000)
        page.clock.install(time="2026-12-11T07:59:40-08:00")
        page.goto(base+"/ui?review=morning")
        expect(page.locator("#workspaceTitle")).to_be_visible()
        box=page.get_by_role("complementary",name="Moses morning review")
        expect(box).to_have_count(0)
        page.clock.fast_forward(61000)
        expect(box).to_be_visible()
        link=box.get_by_role("button",name="6 New inquiries",exact=True)
        expect(link).to_be_visible()
        dispatch=box.get_by_role("button",name="6 Potential dispatches",exact=True)
        expect(dispatch).to_be_visible()
        expect(box.locator("button")).to_have_count(4)
        assert not page.evaluate("window.__spoken")
        box.get_by_role("button",name="Read aloud",exact=True).click()
        assert page.evaluate("window.__spoken")==["You have 6 new inquiries. Review 6 potential dispatches."]
        expect(box).not_to_contain_text("Dock door")
        if screenshots:
            box.screenshot(path=str(screenshots/"Moses-7.60-Morning-Review.png"))
        page.set_viewport_size({"width":390,"height":844})
        assert box.evaluate("el=>el.getBoundingClientRect().right<=innerWidth && el.scrollWidth<=el.clientWidth+1")
        dispatch.click()
        expect(page.locator("#workspaceTitle")).to_have_text("Moses Center")
        expect(page.locator(".moses-queue-title")).to_have_text("Review · Potential dispatches")
        expect(page.locator(".moses-case")).to_have_count(6)
        page.locator(".moses-case").filter(has_text="Dock door service request 5").click()
        expect(page.get_by_text("Review email",exact=True)).to_be_visible()
        expect(page.get_by_label("Jobsite",exact=True)).to_be_hidden()
        page.get_by_text("Edit intake details",exact=True).click()
        search=page.get_by_placeholder("Type to find message type / destination")
        expect(search).to_be_visible()
        search.fill("Service")
        page.locator(".moses-search-picker").filter(has=search).get_by_role("button",name="Service request",exact=True).click()
        expect(page.get_by_text("Service request",exact=True).last).to_be_visible()
        page.locator(".drawer").last.locator(".drawer-close").click()
        finder=page.locator("[data-moses-inbox] input[type=search]").first
        finder.fill("Dock 5")
        expect(page.get_by_role("button",name="Dock door service request 5",exact=False).first).to_be_visible()
        expect(page.get_by_role("button",name="Dock door service request 4",exact=False)).to_have_count(0)
        assert api.post(base+"/pds-moses-center/morning-review").json()=={"show":False}
        browser.close()


if __name__=="__main__":
    run_fixture(SERVER.replace("uvicorn.run",CLOCK+"\nuvicorn.run"),check)
