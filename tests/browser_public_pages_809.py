from browser_office_review_765 import SERVER
from browser_moses_office_662 import run_fixture
from playwright.sync_api import sync_playwright

def check(base,chrome,shots):
    with sync_playwright() as pw:
        b=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        errors=[]
        for page_path,ready in [('/software','main'),('/software/learning','#course-level'),('/learning','main'),('/saddleback/doors','#quoteForm'),('/pds-parts','#buyerForm'),('/pds-parts/residential','#buyerForm')]:
            page=b.new_page(viewport={'width':390,'height':844})
            page.route('**/*',lambda route:route.continue_() if route.request.url.startswith(base+'/') else route.abort())
            page.on('pageerror',lambda error:errors.append(str(error)))
            page.on('console',lambda event: errors.append(event.text[:160]) if event.type=='error' and ('security policy' in event.text.lower() or 'refused to' in event.text.lower()) else None)
            page.set_default_timeout(6000)
            response=page.goto(base+page_path,wait_until='networkidle')
            assert response.ok and 'content-security-policy' in response.headers
            assert page.locator(ready).count()
            if page_path.startswith('/pds-parts'):
                assert page.locator('#flowDismiss').count()
            print(page_path,response.status,errors,flush=True)
            page.close()
        b.close()
        assert not errors
if __name__=='__main__':run_fixture(SERVER,check)
