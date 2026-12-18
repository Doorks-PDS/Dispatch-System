"""Exercise both admin chats against two isolated customer stores, including phone layout."""
from playwright.sync_api import expect,sync_playwright
from browser_moses_office_662 import run_fixture
from browser_office_review_765 import SERVER, TEST_PASSWORD, TEST_PIN

SEED="""
from app.routers import workspaces
from types import SimpleNamespace
os.environ['DOORKS_SDC_MOSES_ACTIONS_ENABLED']='true'
req=SimpleNamespace(app=app,state=SimpleNamespace())
c=dict(email='buyer@sampleco.test',payment_terms='Net 30')
app.state.crm_store.create_customer(dict(company_name='Sample Company',**c))
workspaces.save(workspaces.location(req,'sdc','customers'),[dict(id='a1',name='Sample Company',**c)])
"""


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context()
        api=ctx.request
        for path,data in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+'/auth/'+path,data=data).ok
        page=ctx.new_page()
        page.set_default_timeout(12500)
        errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        for p,width in [('pds',1280),('sdc',390)]:
            assert api.post(base+'/platforms/switch',data=dict(platform=p)).ok
            if p=='pds':
                api.post(base+'/pds-moses-center/morning-review')
            page.set_viewport_size(dict(width=width,height=844))
            page.goto(base+'/ui')
            panel=page.locator('#workspaceMosesPanel')

            def ask(message,kind='customer'):
                if not panel.is_visible():
                    page.locator('#workspaceMosesBubble').click()
                page.locator('#mosesChatMessage').fill(message)
                label='Review '+kind+' change'
                action=panel.get_by_role('button',name=label,exact=True)
                count=action.count()
                page.get_by_role('button',name='Send message',exact=True).click()
                expect(action).to_have_count(count+1)
                action.last.click()
                return page.get_by_role('dialog',name=label,exact=True)

            def record():
                endpoint='/crm/customers' if p=='pds' else '/workspaces/sdc/customers'
                return next(row for row in api.get(base+endpoint).json()['items'] if row.get('email')=='buyer@sampleco.test')
            dlg=ask('Change payment terms for Sample Company to Net 45')
            expect(dlg).to_contain_text('Net 30')
            expect(dlg).to_contain_text('Net 45')
            dlg.get_by_role('button',name='Cancel').click()
            assert record()['payment_terms']=='Net 30'
            dlg=ask('Actually, make that Net 60')
            expect(dlg).to_contain_text('Net 60')
            dlg.get_by_role('button',name='Yes, save customer').click()
            expect(dlg).to_contain_text('Nothing sent.')
            dlg.get_by_role('button',name='Close').click()
            assert record()['payment_terms']=='Net 60'
            value='123 Sample Road, Office City, CA 92010'
            dlg=ask('Set billing address for Sample Company to '+value)
            expect(dlg).to_contain_text(value)
            assert dlg.evaluate('d=>d.scrollWidth<=d.clientWidth+1')
            dlg.get_by_role('button',name='Yes, save customer').click()
            expect(dlg).to_contain_text('Nothing sent.')
            dlg.get_by_role('button',name='Close').click()
            assert record()['billing_address']==value
            if p=='sdc':
                dlg=ask('Create product W-600: Maple pivot door','product')
                dlg.get_by_role('button',name='Yes, save product').click()
                expect(dlg).to_contain_text('Nothing sent.')
                dlg.get_by_role('button',name='Close').click()
            assert not errors,errors
            print(p,'passed',flush=True)
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run(',SEED+'\nuvicorn.run('),check)
