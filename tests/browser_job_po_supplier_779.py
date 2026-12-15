"""Type, select, and persist a supplier from a dispatch ticket without refocusing."""
from playwright.sync_api import expect, sync_playwright
from browser_moses_office_662 import run_fixture
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1400,'height':900})
        api=ctx.request
        def post(path,data):
            response=api.post(base+path,data=data)
            assert response.ok,(path,response.text())
            return response.json()
        post('/auth/login',dict(username='documentqa',password=TEST_PASSWORD))
        post('/auth/login-pin',dict(pin=TEST_PIN))
        supplier=post('/pds-purchase-orders/suppliers',{'data':{'name':'Pacific Fixture Supply','address':'17 Example Way'}})['item']
        post('/pds-purchase-orders/suppliers',{'data':{'name':'Pacific Demo Hardware'}})
        job=post('/calendar/jobs',dict(kind='dispatch',date='2026-12-11',customer='Supplier lookup fixture',address='1 Main Street'))['job']
        page=ctx.new_page()
        page.set_default_timeout(10000)
        page.goto(base+'/ui')
        page.locator('#navAllJobs').evaluate('b=>b.click()')
        page.locator('.jobrow').filter(has_text='Supplier lookup fixture').first.click()
        page.locator('.drawer').last.get_by_role('button',name='Purchase Order',exact=True).click()
        form=page.locator('#upoForm:visible')
        search=form.get_by_role('combobox',name='Supplier',exact=True)
        search.click()
        search.press_sequentially('pac')
        options=form.locator('.upo-supplier-picker [role=option]')
        expect(options).to_have_count(2)
        expect(search).to_be_focused()
        search.press_sequentially('ific fix')
        expect(options).to_have_count(1)
        expect(search).to_be_focused()
        options.click()
        expect(search).to_have_value(supplier['name'])
        expect(form.locator('[name=vendor_address]')).to_have_value('17 Example Way')
        expect(options).to_have_count(0)
        search.fill('not in the directory')
        expect(form.locator('[name=vendor]')).to_have_value('not in the directory')
        expect(form.locator('[name=vendor_address]')).to_have_value('')
        page.set_viewport_size({'width':390,'height':844})
        search.fill('fixture sup')
        expect(options).to_have_count(1)
        search.press('ArrowDown')
        search.press('Enter')
        expect(search).to_have_value(supplier['name'])
        form.locator('#upoLines [data-key=item]').first.fill('Fixture hardware')
        form.locator('#upoLines [data-key=rate]').first.fill('15')
        form.get_by_role('button',name='Save Purchase Order').click()
        expect(form).to_have_count(0)
        matches=[p for p in api.get(base+'/pds-purchase-orders').json()['items'] if p['job_id']==job['id']]
        assert len(matches)==1 and matches[0]['supplier_id']==supplier['id']
        browser.close()
        print('PASS dispatch ticket → PO, live substring filtering, retained focus, mouse and keyboard selection, manual entry, address and supplier ID on saved PO.')

if __name__=='__main__':
    run_fixture(SERVER,check)
