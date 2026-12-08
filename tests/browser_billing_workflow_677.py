"""Exercise real billing screens with disposable PDFs and a local-only mail provider."""
from playwright.sync_api import sync_playwright
from browser_moses_office_662 import run_fixture
from browser_document_flags_668 import SERVER

SETUP = """
import os
from app.services import moses_email_transport as transport
os.environ.update(DOORKS_ACCOUNTING_PIN='9660',MOSES_EMAIL_PROVIDER='resend',RESEND_API_KEY='re_test_fixture',
    MOSES_DOCUMENTS_FROM='office@example.test',MOSES_PDS_DOCUMENT_SEND_ENABLED='true',
    MOSES_PDS_ESTIMATES_REPLY_TO='estimates@example.test',MOSES_PDS_INVOICES_REPLY_TO='invoices@example.test',
    MOSES_PDS_GENERAL_EMAIL='office@example.test')
class MailReceipt:
    status=200
    def __enter__(self): return self
    def __exit__(self,*args): pass
    def read(self,*args): return b'{"id":"local-provider-only"}'
transport.urlopen=lambda *args,**kwargs:MailReceipt()
customer=s.crm_store.create_customer(dict(company_name='Billing Fixture',email='contact@example.test'))
job=s.calendar_store.create_job(dict(kind='dispatch',customer=customer['company_name'],customer_id=customer['id'],
    date='2026-12-04',status='Complete',address='100 Test St',email='contact@example.test'))
for kind,number in [('invoice','JS00677'),('estimate','RE00677')]:
    s.documents_store.create_pdf(kind,dict(number=number,job_id=job['id'],job_number=job['job_number'],
        date='2026-12-04',customer=customer['company_name'],customer_id=customer['id'],
        work='Fixture only',items=[dict(code='TEST',description='Fixture',qty=1,rate=10,kind='part')]))
s.users_store.create_user(username='fleetqa',name='Fleet Tester',role='tech',email='fleet@example.test',password='localtest-only-677',pin='9375',active=True)
s.employees_store.create({'name':'Fleet Tester','role':'tech'})
"""
def check(base,chrome,screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1024,'height':820})
        assert ctx.request.post(base+'/auth/login',data=dict(username='officeqa',password='localtest-only-662')).ok
        assert ctx.request.post(base+'/auth/login-pin',data={'pin':'8341'}).ok
        p=ctx.new_page()
        p.set_default_timeout(8000)
        def hub(kind):
            p.goto(base+'/ui')
            p.get_by_role('button',name='Business Hub',exact=False).first.click()
            p.locator('#pdsBusinessCards').get_by_text(kind,exact=True).click()
            return p.locator('.jobrow').filter(has_text='Billing Fixture').last
        row=hub('Estimates')
        row.get_by_role('button',name='Quick print RE00677').wait_for()
        row.get_by_role('button',name='Email',exact=True).click()
        assert p.get_by_role('dialog').locator('textarea').first.input_value()=='contact@example.test'
        assert not p.get_by_text('Confirm & save as customer AP').count()
        row=hub('Invoices')
        with p.expect_response(lambda r:'/documents/download/JS00677.pdf' in r.url) as pdf:
            row.get_by_role('button',name='Quick print JS00677').click()
        assert pdf.value.ok and pdf.value.body().startswith(b'%PDF-')
        row.get_by_role('button',name='Email',exact=True).click()
        box=p.get_by_role('dialog')
        box.get_by_role('button',name='Send email',exact=True).click()
        box.get_by_text('Confirm the AP recipient before continuing.').wait_for()
        box.locator('textarea').first.fill('ap@example.test')
        box.get_by_role('button',name='Confirm & save as customer AP').click()
        box.get_by_text('Customer AP saved for future invoices.').wait_for()
        box.get_by_role('button',name='Close',exact=True).click()
        row.get_by_role('button',name='Email',exact=True).click()
        box.get_by_label('Print after sending').wait_for()
        assert box.locator('textarea').first.input_value()=='ap@example.test'
        assert not box.get_by_text('I confirmed the invoice recipient',exact=False).is_visible()
        box.get_by_label('Print after sending').check()
        with p.expect_response(lambda r:'/documents/download/JS00677.pdf' in r.url) as pdf:
            box.get_by_role('button',name='Send email',exact=True).click()
        assert pdf.value.ok
        box.get_by_text('Email accepted.',exact=False).wait_for()
        assert box.get_by_role('button',name='Send again',exact=True).is_enabled()
        p.goto(base+'/ui')
        p.get_by_role('button',name='Accounting Hub',exact=False).first.click()
        p.get_by_label('Office PIN').fill('9660');p.get_by_role('button',name='Unlock',exact=True).click()
        p.get_by_text('Employees',exact=True).filter(visible=True).last.click()
        login=p.locator('.jobrow').filter(has_text='fleet@example.test').filter(has=p.locator('summary',has_text='Account controls')).first
        login.get_by_role('button',name='Skills & rankings').click()
        p.get_by_label('Overall experience').select_option('8')
        p.get_by_role('button',name='Save skills').click()
        p.get_by_text('Skill profile saved.').wait_for()
        employees=ctx.request.get(base+'/employees').json()
        employee=next(row for row in employees['items'] if row['name']=='Fleet Tester')
        assert ctx.request.post(base+'/pds-van-stock/vans',data={'employee_id':employee['id']}).ok
        p.goto(base+'/ui')
        p.get_by_role('button',name='Fleet Hub',exact=False).first.click()
        van=p.locator('.pds-van-ticket').filter(has_text='Fleet Tester')
        toolbar=van.locator('.pds-van-actions')
        vehicle=toolbar.get_by_role('button',name='Vehicle Info',exact=False)
        vehicle.wait_for()
        disable=toolbar.get_by_role('button',name='Disable Van')
        assert abs(vehicle.bounding_box()['y']-disable.bounding_box()['y'])<4
        vehicle.click()
        p.get_by_text('Vehicle info & service · Fleet Tester',exact=True).wait_for()
        browser.close()

if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run',SETUP+'\nuvicorn.run'),check)
