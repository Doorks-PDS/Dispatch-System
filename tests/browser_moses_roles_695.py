"""Exercise three roles plus both legacy aliases against a disposable PDS server and browser."""
from datetime import datetime
from zoneinfo import ZoneInfo

from playwright.sync_api import expect, sync_playwright
from browser_moses_office_662 import FIXTURE_SERVER, run_fixture

ROLES = ("office", "tech", "lead", "hybrid", "office_admin")
SEED = """
import os
os.environ["PDS_OFFICE_REPORT_PIN"]="7294"
for role in ("tech", "lead", "hybrid", "office", "office_admin"):
    user = s.users_store.create_user(username='qa'+role, name=role+' tester', role=role,
        email=role+'@example.test', password='localtest-only-662', pin='8341', active=True)
"""


def check(base, chrome, screenshots):
    month = datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
        for role in ROLES:
            field = role in {"tech", "lead", "hybrid"}
            purchasing = role in {"office", "office_admin"}
            ctx = browser.new_context(viewport={"width":390 if field else 1280, "height":850})
            api = ctx.request
            for route, payload in (("login", {"username":"qa"+role,"password":"localtest-only-662"}), ("login-pin",{"pin":"8341"})):
                assert api.post(base+"/auth/"+route,data=payload).ok
            for key, allowed in (("employee-activity",True),("estimates",not field),("invoices",not field),
                                 ("orders",purchasing),("payables",not field),("quickbooks",role=="office_admin")):
                res = api.get(base+"/doorks-assistant/pds/chat-workspaces/"+key)
                assert res.status == (200 if allowed else 403), (role,key,res.text())
            chat = api.post(base+"/doorks-assistant/chat",data={"message":"What can you help me do today?"})
            assert chat.ok, chat.text()
            answer = chat.json()["answer"]
            assert ("purchase orders" in answer) == purchasing
            assert ("Open invoices" in answer) == (not field)
            for path in ("access","employee-activity?month=2026-12"):
                res = api.get(base+"/pds-office-reports/"+path)
                assert res.status == (403 if field else 200), (role,path,res.text())
            for path in ("rollup?month=2026-12","sales-tax?month=2026-12","sales-tax.csv?month=2026-12"):
                assert api.get(base+"/pds-office-reports/"+path).status == 403, (role,path)
            assert api.get(base+"/accounting/access").status == (403 if field else 200)
            assert api.get(base+"/accounting/reports/invoices").status == 403
            assert api.get(base+"/pds-quickbooks/status").status == (200 if role=="office_admin" else 403)
            unlocked=api.post(base+"/pds-office-reports/unlock",data={"pin":"7294"})
            assert unlocked.status == (403 if field else 200)
            if not field:
                assert api.get(base+"/pds-office-reports/rollup?month=2026-12").ok
                assert api.get(base+"/pds-office-reports/sales-tax?month=2026-12").ok
            job=api.post(base+"/calendar/jobs",data={"kind":"dispatch","customer":role+" fixture","date":"2026-12-07","description":"Entrance repair"})
            assert job.ok, (role,job.text())
            info=api.get(base+"/auth/me").json()
            assert set(info["roles"]) == {"office_admin", "office", "tech"}
            assert info["user"]["role"] == ("tech" if field else role)
            if field:
                record = base+"/calendar/jobs/"+job.json()["job"]["id"]
                assert api.put(record,data={"date":"2026-12-09","calendar_date_selected":True}).ok
                assert api.put(record,data={"invoice_email":"billing@example.test"}).status == 403
                assert api.delete(record).status == 403
                assert api.get(base+"/auth/users").status == 403
            pricing=api.put(base+"/pricing",data={"trip":175,"fuel":20})
            assert pricing.status == (200 if role=="office_admin" else 403), (role,pricing.text())
            for kind in ("estimate","invoice"):
                doc=api.post(base+"/documents/"+kind,data={"customer":role+" fixture","work":"Repair entry door","items":[]})
                assert doc.status == (403 if field else 200), (role,kind,doc.text())
                if doc.ok:
                    number=doc.json()["doc"]["number"]
                    found=api.post(base+"/doorks-assistant/chat",data={"message":"Pull up "+kind+" "+number})
                    assert found.ok and found.json()["document_cards"][0]["title"]==number
            po=api.post(base+"/pds-purchase-orders",data={"data":{"vendor":"Fixture supplier","customer":role+" fixture","status":"Draft"}})
            assert po.status == (200 if purchasing else 403), (role,po.text())
            if field:
                visible=api.get(base+"/pds-purchase-orders").json()["items"]
                assert visible
                for item in visible:
                    assert "payment_status" not in item and "total" not in item
                    denied=api.patch(base+"/pds-purchase-orders/"+item["id"], data={"data":{"payment_status":"Paid"}})
                    assert denied.status==403
                res=api.get(base+"/pds-office-reports/my-activity?month="+month)
                assert res.ok, res.text()
                assert res.json()["documents"] == 0
                assert all(row["customer"]==role+" fixture" for row in res.json()["items"])
            ctx.add_init_script("""Object.defineProperty(window,'speechSynthesis',{value:{
                getVoices:()=>[{name:'English US',lang:'en-US',default:true},{name:'Daniel Enhanced',lang:'en-GB'}],
                cancel(){},resume(){},addEventListener(){}}})""")
            page=ctx.new_page()
            page.goto(base+"/ui")
            page.locator("#navDataCenter").evaluate("(button) => button.click()")
            tabs=page.locator(".pds-data-center-tabs")
            expect(tabs.get_by_role("button",name="Employee Activity")).to_be_visible()
            assert tabs.get_by_role("button",name="Sales Tax").count()==(0 if field else 1)
            if field:
                tabs.get_by_role("button",name="Employee Activity").click()
                expect(page.get_by_text("My employee activity",exact=True)).to_be_visible()
            page.locator("#workspaceMosesBubble").click()
            page.get_by_role("button", name="More Moses actions").click()
            expect(page.locator("#mosesHeaderMenu")).to_contain_text("Daniel Enhanced (en-GB)")
            expect(page.get_by_label("Speaking pace")).to_have_value("1.15")
            if role=="tech":
                page.get_by_role("button",name="More Moses actions").click()
                page.locator("#mosesChatMessage").fill("Pull up my employee activity in chat")
                page.get_by_role("button",name="Send message",exact=True).click()
                frame=page.frame_locator(".moses-native-workspace iframe")
                expect(frame.get_by_text("My employee activity",exact=True)).to_be_visible()
            ctx.close()
            print(role+" passed",flush=True)
        browser.close()


if __name__=="__main__":
    run_fixture(FIXTURE_SERVER.replace("uvicorn.run",SEED+"\nuvicorn.run"),check)
