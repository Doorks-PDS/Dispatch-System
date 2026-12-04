"""Exercise document reminders and saved customer terms against temporary data."""
from playwright.sync_api import sync_playwright
from browser_moses_office_662 import FIXTURE_SERVER,run_fixture

SERVER=FIXTURE_SERVER.replace('uvicorn.run',"""s.employees_store.create({'name':'Office Tester','role':'office'})
from app.routers.data import _parts_path,_write_json_file
from types import SimpleNamespace
_write_json_file(_parts_path(SimpleNamespace(app=app)),{'items':[{'id':'qa668','part_number':'TEST668','description':'Commercial door closer','price':100,'stock_on_hand':0}]})
uvicorn.run""")


def check(base,chrome,screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context()
        for url,data in [('login',dict(username='officeqa',password='localtest-only-662')),('login-pin',dict(pin='8341'))]:
            assert ctx.request.post(base+'/auth/'+url,data=data).ok
        p=ctx.new_page()
        p.set_default_timeout(6500)
        p.on('dialog',lambda d:(print(d.message,flush=True),d.dismiss()))
        def hub():
            p.goto(base+'/ui')
            p.get_by_role('button',name='Business Hub',exact=False).first.click()
        def editor(kind):
            hub()
            p.get_by_text('Generator',exact=True).filter(visible=True).first.click()
            p.locator('#newDocumentKind').select_option(kind)
            p.locator('#openDocBuilder').click()
            p.locator('#doc_customer').fill('Alexandria Properties')
        hub()
        p.get_by_text('Business Settings',exact=True).last.click()
        p.locator('input[name=threshold]').fill('50')
        p.get_by_role('button',name='Save reminders').click()
        p.get_by_text('Reminders saved.',exact=True).wait_for()
        assert ctx.request.get(base+'/pricing').json()['document_flags']['estimate_threshold']==50
        editor('estimate')
        p.locator('#doc_terms').select_option('Net 30')
        with p.expect_response(lambda r:'/crm/customers/' in r.url and r.request.method=='PUT') as saved:
            p.get_by_role('button',name='Save as customer default').click()
        assert saved.value.ok
        editor('invoice')
        assert p.locator('#doc_terms').input_value()=='Net 30'
        p.locator('#doc_customer').fill('Other QA Company')
        assert p.locator('#doc_terms').input_value()==''
        editor('estimate')
        assert p.locator('#doc_terms').input_value()=='Net 30'
        p.locator('#doc_work').fill('Install replacement hardware at the main entrance.')
        p.locator('#doc_completed_by').select_option(label='Office Tester')
        p.locator('#doc_tax_rate_select').select_option('7.75')
        p.locator('#part_lookup').fill('TEST668')
        p.get_by_role('option',name='TEST668',exact=False).click()
        p.locator('#doc_generate').click()
        freight=p.get_by_role('dialog',name='Review estimate',exact=True)
        freight.get_by_role('spinbutton').fill('42.75')
        freight.get_by_role('button',name='Add freight and continue').click()
        flag=p.get_by_role('dialog',name='Review estimate total')
        flag.wait_for()
        flag.get_by_role('button',name='Back to estimate').click()
        assert p.locator('#doc_work').is_visible()
        p.locator('#doc_generate').click()
        with p.expect_response(lambda r:r.url.endswith('/documents/estimate') and r.request.method=='POST') as result:
            flag.get_by_role('button',name='Use materials deposit and save').click()
        assert result.value.ok,result.value.text()
        saved=result.value.json()['doc']
        assert saved['terms']=='100% Materials Deposit/Remainder Upon Complete'
        assert [i['rate'] for i in saved['items'] if i['code']=='FREIGHT']==[42.75]
        editor('estimate')
        assert p.locator('#doc_terms').input_value()=='Net 30'
        p.evaluate("()=>{window.choice=PDSReview635.confirmValue(6000,5000,'Net 30','100% Materials Deposit/Remainder Upon Complete')}")
        p.get_by_role('button',name='Keep terms and save').click()
        assert p.evaluate('window.choice')=='keep'
        hub()
        p.get_by_text('Estimates',exact=True).filter(visible=True).first.click()
        p.get_by_role('button',name='Create materials invoice').first.click()
        preview=p.get_by_role('dialog',name='Materials invoice')
        assert '150.50' in preview.inner_text(),preview.inner_text()
        preview.get_by_role('button',name='Save deposit invoice').click()
        link=preview.get_by_role('link',name='Open deposit invoice',exact=False)
        link.wait_for()
        assert ctx.request.get(base+link.get_attribute('href')).body().startswith(b'%PDF')
        preview.get_by_role('button',name='Close').click()
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER,check)
