"""Exercise two on-site revisions against a saved estimate in a disposable company."""
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import SERVER,TEST_PASSWORD,TEST_PIN
from browser_moses_office_662 import run_fixture

def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context()
        api=ctx.request
        for endpoint,data in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+'/auth/'+endpoint,data=data).ok
        lines=[dict(code='C100',description='Original closer',qty=1,rate=100,kind='part',taxable=True),
               dict(code='LABOR',description='Installation',qty=1,rate=100,kind='labor',taxable=False)]
        doc=api.post(base+'/documents/estimate',data=dict(number='RE00752',completed_by='Office Tester',terms='Net 30',customer='Revision Fixture',address='100 Example Rd',work='Repair entry',items=lines,tax_rate=0))
        assert doc.ok,doc.text()
        page=ctx.new_page();page.set_default_timeout(8000)
        def parts(route):
            from urllib.parse import urlsplit,parse_qs
            q=parse_qs(urlsplit(route.request.url).query).get('q',[''])[0]
            route.fulfill(json={'items':[dict(id=q,Item=q,Description='Fixture '+q,Price=50)] if q else []})
        page.route('**/data/parts?**',parts)
        def open_doc():
            page.goto(base+'/ui');page.locator('#navEstimateInvoice').evaluate('b=>b.click()')
            page.locator('#pdsBusinessCards').get_by_text('Estimates',exact=True).click()
            page.get_by_role('button',name='Edit',exact=True).first.click()
            page.locator('summary').filter(has_text='Revise estimate').click()
        def revise(instruction,summary,price):
            open_doc()
            page.get_by_label('What changed on site?').fill(instruction)
            page.get_by_role('button',name='Review changes',exact=True).click()
            page.get_by_role('button',name='Preview revised price').click()
            expect(page.locator('h4').filter(has_text='Current $')).to_contain_text(summary)
            page.get_by_role('button',name='Apply to estimate draft').click()
            expect(page.locator('#doc_total')).to_contain_text(price)
            page.locator('#doc_completed_by').select_option(index=1)
            page.locator('#doc_tax_rate_select').select_option('0')
            page.locator('#doc_terms').select_option('Net 30')
            with page.expect_response(lambda r:r.request.method=='PUT' and '/documents/' in r.url) as result:
                page.locator('#doc_generate').click()
                freight=page.get_by_role('button',name='Continue without freight',exact=False)
                try: freight.wait_for(timeout=1200)
                except Exception: pass
                if freight.is_visible(): freight.click()
            assert result.value.ok,result.value.text()
        revise('Add ARM200','Revised $250.00','250.00')
        revise('Replace all parts with C300 and set labor to 2 hours','Revised $250.00','250.00')
        saved=api.get(base+'/documents?type=estimate').json()['items'][0]['items']
        assert [(i['code'],i['qty']) for i in saved]==[('LABOR',2),('C300',1)],saved
        browser.close()
if __name__=='__main__':run_fixture(SERVER,check)
