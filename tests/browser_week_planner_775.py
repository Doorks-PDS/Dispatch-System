"""Verify the normal weekly scheduler and mobile Atlas navigation on a disposable server."""
import re
from playwright.sync_api import expect,sync_playwright
from network_office_review_773 import server, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture

seed="""
s.users_store.create_user(username='planqa',name='Plan Tech',role='tech',active=True,email='planner@example.test',pin=TEST_PIN_VALUE,password=TEST_PASS)
s.calendar_store.create_job(dict(customer='Planner QA',date='2026-12-01',kind='dispatch',status='Dispatch'))
""".replace('TEST_PASS',repr(TEST_PASSWORD)).replace('TEST_PIN_VALUE',repr(TEST_PIN))


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        context=browser.new_context(viewport={'width':1300,'height':900})
        api=context.request
        for path,data in [('/auth/login',dict(username='documentqa',password=TEST_PASSWORD)),('/auth/login-pin',dict(pin=TEST_PIN)),('/platforms/switch',dict(platform='pds'))]:
            assert api.post(base+path,data=data).ok
        page=context.new_page();page.set_default_timeout(10000);page.goto(base+'/ui')
        # Exercise the actual report render and drill-down with mixed ledgers.
        page.wait_for_function('!!(window.PdsSalesTax && window.PDSOfficePanels)')
        page.evaluate("""() => {
            const host=document.createElement('section');document.body.append(host);
            const rows=['Oceanside','OCEANSIDE, CA'].map((city,i)=>({city,rate:i?'':'7.75',number:'QA'+i,
                kind:i?'Accounts receivable':'Saved invoice',ledger_source:i?'QuickBooks':'Doorks',
                ar_billed_tax:i?'2.00':'0',date:'2026-12-01',customer:'QA'}));
            window.PdsSalesTax.mount(host,async()=>({rows,totals:{},warnings:{}}),'2026-12',()=>{});
        }""")
        cities=page.locator('button.pds-tax-city')
        expect(cities).to_have_count(1)
        expect(cities).to_contain_text('2 records')
        cities.click()
        expect(page.get_by_text('QuickBooks receivable',exact=True)).to_be_visible()
        expect(page.get_by_text('Recorded rate 7.75%',exact=True)).to_be_visible()
        page.goto(base+'/ui')
        page.get_by_role('button',name='To-Do List My Scheduled Tasks',exact=False).click()
        page.get_by_role('button',name='Weekly Dispatch Scheduler').click()
        page.get_by_role('button',name='Moses Scheduler').click()
        dialog=page.get_by_role('dialog',name='Moses Scheduler')
        expect(dialog.get_by_text('Planner QA',exact=False).first).to_be_visible()
        dialog.get_by_role('button',name='Save reviewed schedule').click()
        expect(dialog.get_by_role('status')).to_have_text(re.compile(r'\d+ jobs? scheduled\.'))
        dialog.get_by_role('button',name='Close').click()
        assert next(j for j in api.get(base+'/calendar/jobs').json()['jobs'] if j['customer']=='Planner QA')['status']=='Scheduled'
        assert api.post(base+'/platforms/switch',data={'platform':'sdc'}).ok
        page.set_viewport_size({'width':390,'height':844});page.goto(base+'/ui')
        page.get_by_role('button',name='Open navigation').click()
        sidebar=page.locator('#doorksBusinessSidebar');expect(sidebar).to_be_visible()
        assert 0 <= sidebar.bounding_box()['x'] <= 8
        sidebar.get_by_role('button',name='Atlas Center',exact=True).click()
        hub=page.get_by_role('dialog',name='Atlas Center')
        expect(hub.get_by_role('button',name='Needs review',exact=False)).to_be_visible()
        assert hub.evaluate('e=>e.scrollWidth<=e.clientWidth+1')
        print('Weekly proposal, reviewed save, left phone drawer and Atlas ticket queues passed.')
        browser.close()


if __name__=='__main__':
    run_fixture(server.replace('uvicorn.run(',seed+'\nuvicorn.run('),check)
