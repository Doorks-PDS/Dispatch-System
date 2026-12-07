"""Check real browser fallback, citations, office writes and retargeting; substitute only public HTTP."""
from playwright.sync_api import sync_playwright
from browser_business_assistants_710 import SEED
from browser_moses_office_662 import FIXTURE_SERVER, run_fixture

WEB = """
from app.services import assistant_fallback
import httpx
os.environ['DOORKS_MOSES_WEB_SEARCH_ENABLED']='true'
os.environ['SDC_JESUS_WEB_SEARCH_ENABLED']='true'
def get_public(url, **kwargs):
    req=httpx.Request('GET',url)
    if url=='https://api.github.com/repos/openai/codex/releases/latest':
        return httpx.Response(200,request=req,json={'tag_name':'v7.10-test','html_url':'https://github.com/openai/codex/releases/tag/v7.10-test'})
    if url=='https://en.wikipedia.org/w/api.php' and kwargs['params']['srsearch']=='birefringence':
        return httpx.Response(200,request=req,json={'query':{'search':[{'title':'Birefringence','pageid':122}]}})
    raise AssertionError('Unexpected public query')
assistant_fallback.httpx.get=get_public
"""


def check(base,chrome,_shots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=["--no-sandbox"])
        ctx=browser.new_context(viewport={"width":390,"height":844},is_mobile=True,has_touch=True)
        for path,body in [("login",{"username":"officeqa","password":"localtest-only-662"}),("login-pin",{"pin":"8341"})]:
            assert ctx.request.post(base+"/auth/"+path,data=body).ok
        page=ctx.new_page()
        def turn(words):
            page.locator("#mosesChatMessage").fill(words)
            with page.expect_response(lambda r:r.url.endswith("/doorks-assistant/chat")) as response:
                page.get_by_role("button",name="Send message",exact=True).click()
            assert response.value.ok,response.value.text()
            result=response.value.json()
            print(words,result.get("answer","")[:180],flush=True)
            return result,response.value.request.post_data_json
        for platform in ["pds","sdc"]:
            if platform=="sdc":
                assert ctx.request.post(base+"/platforms/switch",data={"platform":"sdc"}).ok
            delayed=[]
            if platform=="sdc":
                # Hold the session reply and open chat exactly as an impatient mobile user does.
                page.route("**/platforms/current",lambda route:delayed.append(route))
            page.goto(base+"/ui",wait_until="domcontentloaded")
            page.locator("#workspaceMosesBubble").click()
            if platform=="sdc":
                assert delayed and not page.locator("#workspaceMosesPanel").is_visible()
                delayed[0].continue_()
                page.locator("#workspaceMosesPanel").wait_for(state="visible")
            if platform=="pds":
                turn("Create a new job for the customer Alexandria Properties at the address 9191 Town Center Drive. Their main entrance door will not lock.")
                turn("Actually the contact is Casey Example.")
                result,_=turn("yes confirm")
                job_id=next(i["job_id"] for i in result["navigation"] if i.get("job_id"))
                record=ctx.request.get(base+"/calendar/jobs/"+job_id).json()["job"]
                assert record["customer"]=="Alexandria Properties" and "Casey Example" in str(record)
            result,msg=turn("What is the latest OpenAI Codex release?")
            assert result.get("lookup_status")=="cited",result
            assert page.get_by_role("link",name="openai/codex release").last.get_attribute("href").endswith("/tag/v7.10-test")
            if platform=="sdc":
                saved=ctx.request.get(base+"/doorks-assistant/jesus/chats/"+msg["saved_thread"]).json()
                assert saved["turns"][-1]["research_sources"]==result["research_sources"]
            result,_=turn("What is birefringence?")
            assert result.get("public_topic")=="birefringence",result
            with page.expect_response(lambda r:r.url.endswith("/doorks-assistant/chat")) as response:
                page.get_by_role("button",name="Search public sources",exact=True).last.click()
            assert response.value.json().get("lookup_status")=="index_matches"
            assert page.get_by_role("link",name="Birefringence",exact=True).last.get_attribute("href").endswith("curid=122")
        browser.close()
        print("PASS: both live chat UIs recovered from a missing answer, rendered source links, searched an unfamiliar topic, preserved scoped history and saved the corrected dispatch.")
if __name__=="__main__":
    run_fixture(FIXTURE_SERVER.replace("uvicorn.run(",SEED+WEB+"\nuvicorn.run("),check)
