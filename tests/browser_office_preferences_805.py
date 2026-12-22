"""Exercise both chat editors and inbox approvals on an isolated local server."""
import re
from playwright.sync_api import expect, sync_playwright
from browser_moses_office_662 import run_fixture
from browser_office_review_765 import SERVER, TEST_PASSWORD, TEST_PIN

SEED="""
from app.routers import pds_moses_center as center, workspaces
from app.services import sdc_mail_intake as inbox
from types import SimpleNamespace
os.environ.update(PDS_INBOUND_MOSES='moses@office.test',SDC_INBOUND_ATLAS='atlas@office.test',SDC_ATLAS_FROM='atlas@example.test')
req=SimpleNamespace(app=app,state=SimpleNamespace())
customer=dict(email='owner@sampleco.test',invoice_email='billing@sampleco.test',payment_terms='Net 30')
app.state.crm_store.create_customer(dict(company_name='Test Hardware',**customer))
workspaces.save(workspaces.location(req,'sdc','customers'),[dict(id='a1',name='Sample Shop',**customer)])
center.store(req,center.Input(subject='Re: Customer terms review',sender=customer['email'],body='Hey, I need you to update our payment terms to Net 45 instead of Net 30.'),'check-terms',auto_route=True)
inbox.ingest(req,'check-billing',center.Input(subject='Re: Invoice #2003',sender=customer['email'],body='Please send all future invoices to payables@sampleco.test.'),[],[])
"""


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport=dict(width=1280,height=900))
        api=ctx.request
        for path,data in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+'/auth/'+path,data=data).ok
        page=ctx.new_page()
        page.set_default_timeout(9000)
        errors=[]
        page.on('dialog',lambda d:d.accept())
        page.on('pageerror',lambda e:errors.append(str(e)))
        for p in ('pds','sdc'):
            assert api.post(base+'/platforms/switch',data=dict(platform=p)).ok
            if p=='pds':
                api.post(base+'/pds-moses-center/morning-review')
            else:
                page.set_viewport_size(dict(width=390,height=844))
            page.goto(base+'/ui')
            def ask(message,label):
                panel=page.locator('#workspaceMosesPanel')
                if not panel.is_visible():
                    page.locator('#workspaceMosesBubble').click()
                page.locator('#mosesChatMessage').fill(message)
                action=panel.get_by_role('button',name=label,exact=True)
                count=action.count()
                page.get_by_role('button',name='Send message',exact=True).click()
                expect(action).to_have_count(count+1,timeout=10000)
                action.last.click()
            path=base+'/platform-layout/'+p+'/preferences'
            ask('Set scheduling lead time to five days','Review draft preferences')
            dialog=page.get_by_role('dialog',name='Draft preferences')
            expect(dialog.locator('[name=lead_days]')).to_have_value('5')
            assert api.get(path).json()['revision']==0

            dialog.get_by_role('button',name='Close').click()
            ask('Actually, make that 6','Review draft preferences')
            expect(dialog.locator('[name=lead_days]')).to_have_value('6')
            dialog.get_by_role('button',name='Save preferences').click()
            expect(dialog.get_by_role('status')).to_contain_text('Preferences saved')
            assert api.get(path).json()['values']['lead_days']==6
            dialog.get_by_role('button',name='Close').click()
            ask('Open business settings','Business settings' if p=='sdc' else 'Open business settings')
            field=page.get_by_role('searchbox',name='Find a setting')
            field.fill('morning')
            field.press('Enter')
            expect(dialog.locator('[name=lead_days]')).to_have_value('6')
            dialog.locator('summary').click()
            dialog.get_by_role('button',name='Restore selected version').click()
            expect(dialog.locator('[name=lead_days]')).to_have_value('3')
            dialog.get_by_role('button',name='Close').click()
            if p=='pds':
                page.goto(base+'/ui')
                page.locator('#navReceptionist').click()
                page.get_by_role('button',name='Re: Customer terms review').first.click()
            else:
                field.fill('atlas center')
                field.press('Enter')
                page.get_by_role('article').filter(has_text='Invoice #2003').get_by_role('button',name='Draft reply').click()
            panel=page.locator('.office-correction:visible').last
            target='Net 45' if p=='pds' else 'payables@sampleco.test'
            expect(panel).to_contain_text(target)
            expect(panel).to_contain_text('Net 30' if p=='pds' else 'billing@sampleco.test')
            panel.get_by_role('button',name='Yes, update customer').click()
            expect(panel).to_contain_text('Nothing sent.')

            panel.get_by_role('button',name='Use confirmation in reply').click()
            expect(page.get_by_label('Reply',exact=True).last).to_have_value(re.compile(re.escape(target)))
            assert not errors,errors
            print(p,'passed')
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run(',SEED+'\nuvicorn.run('),check)
