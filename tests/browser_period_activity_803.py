"""Exercise accounting periods, PIN boundaries, and the private reply style panel."""
from playwright.sync_api import expect, sync_playwright
from network_office_review_773 import server, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture
from secrets import randbelow
from datetime import date

PIN=str(randbelow(9000)+1000)
def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1220,'height':850})
        api=ctx.request
        for path,data in [('/auth/login',dict(username='documentqa',password=TEST_PASSWORD)),('/auth/login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+path,data=data).ok
        path=base+'/accounting/reports/period-activity'
        assert api.get(path).status==403
        assert api.post(base+'/accounting/unlock',data={'pin':PIN}).ok
        assert api.get(path+'?payroll=true').status==403
        assert api.post(base+'/accounting/statements',data=dict(issuer='Test',transactions=[
            dict(date=date.today().isoformat(),vendor='Fuel station',employee='Tech',amount=51.15,category='Fuel',expense_scope='business')])).ok
        result=api.get(path)
        assert result.ok and any(r['amount']==5115 for r in result.json()['entries']),result.text()[:450]
        assert api.post(base+'/pds-office-reports/unlock',data={'pin':PIN}).ok
        pay=api.get(path+'?start=2026-12-01&end=2026-12-17&payroll=true')
        assert pay.ok and 'breakdown' in pay.json()['payroll'],pay.text()[:250]
        api.post(base+'/pds-moses-center/morning-review')
        page=ctx.new_page()
        page.set_default_timeout(8000)
        page.goto(base+'/ui')
        page.locator('#navAccounting').click()
        page.get_by_label("Office PIN").fill(PIN)
        page.get_by_role("button",name="Unlock",exact=True).click()
        page.get_by_role('button',name='Overview & Tax Report',exact=False).first.click()
        expect(page.get_by_text('Money in and out',exact=True)).to_be_visible()
        page.get_by_text('Purchases by category',exact=True).click()
        expect(page.locator('.pds-financial-report').get_by_role('button',name='Fuel',exact=False).first).to_contain_text('$51.15')
        with page.expect_download() as download:
            page.get_by_role('button',name='Export activity CSV').click()
        assert 'Fuel station' in download.value.path().read_text()
        page.locator('#navReceptionist').click()
        page.get_by_role('button',name='Reply examples',exact=True).click()
        expect(page.get_by_text('distinct office replies found',exact=False)).to_be_visible()
        browser.close()
        print('PIN isolation, payroll, CSV, breakdown, draft preferences passed')

if __name__=='__main__':
    run_fixture(server.replace('uvicorn.run(','os.environ["DOORKS_ACCOUNTING_PIN"]=os.environ["PDS_OFFICE_REPORT_PIN"]='+repr(PIN)+'\nuvicorn.run('),check)
