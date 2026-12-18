"""Exercise document reminders and saved customer terms against temporary data."""
from browser_document_integrity_719 import open_blank_document
import secrets
from playwright.sync_api import sync_playwright
from browser_moses_office_662 import run_fixture
from browser_document_integrity_719 import SERVER as DOCUMENT_SERVER, TEST_PASSWORD, TEST_PIN

ACCOUNTING_PIN = str(secrets.randbelow(9000) + 1000)

SERVER=DOCUMENT_SERVER.replace('uvicorn.run',"""import os
os.environ['DOORKS_ACCOUNTING_PIN']=ACCOUNTING_PLACEHOLDER
s.users_store.create_user(username='officefixture',name='Office Tester',role='office',email='fixture@example.test',password=OFFICE_TEST_PASSWORD,pin=OFFICE_TEST_PIN,active=True)
s.employees_store.create({'name':'Office Tester','role':'office'})
s.crm_store.create_customer({'company_name':'Sample Terms Customer'})
from app.routers.data import _parts_path,_write_json_file
from types import SimpleNamespace
_write_json_file(_parts_path(SimpleNamespace(app=app)),{'items':[{'id':'qa668','part_number':'TEST668','description':'Commercial door closer','price':100,'stock_on_hand':0}]})
uvicorn.run""".replace("ACCOUNTING_PLACEHOLDER", repr(ACCOUNTING_PIN)).replace("OFFICE_TEST_PASSWORD",repr(TEST_PASSWORD)).replace("OFFICE_TEST_PIN",repr(TEST_PIN)))


def check(base,chrome,screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context()
        for url,data in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
            assert ctx.request.post(base+'/auth/'+url,data=data).ok
        p=ctx.new_page()
        p.set_default_timeout(6500)
        p.on('dialog',lambda d:d.accept() if d.type=='beforeunload' else (print(d.message,flush=True),d.dismiss()))
        def hub():
            p.goto(base+'/ui')
            p.get_by_role('button',name='Business Hub',exact=False).first.click()
        def editor(kind):
            hub()
            open_blank_document(p, kind)
            p.locator('#doc_customer').fill('Sample Terms Customer')
        hub()
        p.get_by_text('Business Settings',exact=True).last.click()
        p.locator('input[name=threshold]').fill('50')
        p.locator('input[name=standard]').fill('39.25')
        p.locator('input[name=oversize]').fill('62.25')
        p.get_by_role('button',name='Save reminders').click()
        p.get_by_text('Reminders saved.',exact=True).wait_for()
        assert ctx.request.get(base+'/pricing').json()['document_flags']['estimate_threshold']==50
        editor('estimate')
        assert p.locator('#doc_terms').input_value()=='Net 30'
        p.locator('#doc_terms').select_option('Net 15')
        with p.expect_response(lambda r:'/crm/customers/' in r.url and r.request.method=='PUT') as saved:
            p.get_by_role('button',name='Save as customer default').click()
        assert saved.value.ok
        editor('invoice')
        assert p.locator('#doc_terms').input_value()=='Net 15'
        p.locator('#doc_customer').fill('Other QA Company')
        assert p.locator('#doc_terms').input_value()=='Net 30'
        editor('estimate')
        assert p.locator('#doc_terms').input_value()=='Net 15'
        p.locator('#doc_work').fill('Install replacement hardware at the main entrance.')
        p.locator('#doc_completed_by').select_option(label='Office Tester')
        p.locator('#doc_tax_rate_select').select_option('7.75')
        p.locator('#part_lookup').fill('TEST668')
        p.get_by_role('option',name='TEST668',exact=False).click()
        p.locator('#doc_generate').click()
        freight=p.get_by_role('dialog',name='Review estimate',exact=True)
        assert freight.get_by_role('spinbutton').input_value()=='39.25'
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
        assert p.locator('#doc_terms').input_value()=='Net 15'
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
        assert ctx.request.get(base+'/accounting/quickbooks-paid').status==403
        p.goto(base+'/ui')
        p.get_by_role('button',name='Accounting Hub',exact=False).first.click()
        p.get_by_label('Office PIN').fill(ACCOUNTING_PIN)
        p.get_by_role('button',name='Unlock',exact=True).click()
        p.get_by_text('Accounting Settings',exact=True).filter(visible=True).first.click()
        p.wait_for_function("document.querySelector('[name=standard]')?.value === '39.25'")
        p.get_by_text('Expense categories',exact=True).click()
        p.get_by_label('New category').fill('Test wiring supplies')
        p.get_by_role('button',name='Add category').click()
        p.get_by_text('Category available.',exact=True).wait_for()
        p.get_by_label('Find expense category').fill('wiring')
        assert p.get_by_text('Test wiring supplies',exact=True).count()==1
        p.get_by_role('button',name='Close Expense categories').click()
        p.get_by_role('button',name='← Accounting Hub').click()
        p.get_by_text('Paid QuickBooks Invoices',exact=True).click()
        p.get_by_text('0 paid invoices',exact=False).wait_for()
        # Exercise the rendered multi-invoice ticket with the same response shape as the connector projection.
        p.route('**/data/job-pages?*',lambda route:route.fulfill(json=dict(page=1,pages=1,total=1,page_size=100,
            jobs=[dict(id='sample',source='CURRENT',customer='Paid badge example',status='Dispatch',qb_documents=[
                dict(kind='invoice',local='JS00033',number='815',paid_as_of='2026-12-04T08:30:00Z'),
                dict(kind='invoice',local='JS00034',number='816')])])))
        p.get_by_role('button',name='All Jobs',exact=False).first.click()
        badge=p.get_by_text('✓ Paid',exact=True)
        badge.wait_for()
        assert badge.count()==1 and '2026-12-04' in badge.get_attribute('title')
        assert 'QB invoice #815 · JS00033' in badge.locator('..').inner_text()
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER,check)
