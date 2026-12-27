"""Exercise the shift handoff and business brief through the mobile chat UI."""
from playwright.sync_api import sync_playwright
from browser_moses_office_662 import FIXTURE_SERVER, run_fixture

SEED = """
import os
os.environ['DOORKS_ASSISTANT_OWNER_ID']=s.users_store.get_by_username('officeqa')['id']
os.environ['JESUS_CLIENT_REPOSITORIES']='{"pilot":"example/pilot"}'
# The handoff lists assigned billing work. An unassigned complete job stays out of this queue.
s.calendar_store.create_job(dict(kind="dispatch",customer="Handoff Fixture",date="2026-12-01",job_number="1226-910",
                                 status="Complete",invoice_assigned_to="Jason QA",address="101 Example Lane"))
"""


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome,args=["--no-sandbox"])
        ctx = browser.new_context(viewport={"width":390,"height":844},is_mobile=True,has_touch=True)
        assert ctx.request.post(base+"/auth/login",data={"username":"officeqa","password":"localtest-only-662"}).ok
        assert ctx.request.post(base+"/auth/login-pin",data={"pin":"8341"}).ok
        p=ctx.new_page()
        errors=[]
        p.on("pageerror",lambda exc:errors.append(str(exc)))
        p.set_default_timeout(7000)
        def enter():
            p.goto(base+"/ui")
            p.locator("#workspaceMosesBubble").click()
        def turn(text):
            p.locator("#mosesChatMessage").fill(text)
            with p.expect_response(lambda r:r.url.endswith("/doorks-assistant/chat")) as received:
                p.get_by_role("button",name="Send message",exact=True).click()
            assert received.value.ok, received.value.text()
            return received.value.json()
        enter()
        turn("What should we tackle first today?")
        group=turn("Show me invoices")
        assert len(group["ticket_view"]["cards"])==1
        assert group["ticket_view"]["cards"][0]["job_number"]=="1226-910"
        p.get_by_text("Handoff Fixture",exact=True).last.wait_for(state="visible")
        selected=turn("Open the first ticket")
        assert selected["matches"][0]["job_number"]=="1226-910"
        assert "missing field notes" in turn("What does it need?")["answer"]
        assert ctx.request.post(base+"/platforms/switch",data={"platform":"sdc"}).ok
        enter()
        assert "brief" in turn("Help me design an app for a plumbing company")["answer"]
        turn("Include a searchable technical hub for parts")
        assert "technical hub" in turn("Show the brief")["answer"]
        assert "Which connected project" in turn("Hand this off")["answer"]
        proposed=turn("pilot")
        assert proposed["assistant_review"]["project"]=="pilot"
        p.get_by_role("button",name="Start Codex review",exact=True).last.wait_for()
        assert "example/pilot" in proposed["answer"] and not errors
        browser.close()
        print("PASS: phone-width Moses handoff and follow-up, Atlas design, revision and scoped build review.")

if __name__=="__main__":
    run_fixture(FIXTURE_SERVER.replace("uvicorn.run(",SEED+"\nuvicorn.run("),check)
