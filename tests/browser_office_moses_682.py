"""Exercise ordinary typed office conversations, the customer drawer, and outbound PDFs locally."""
from browser_document_integrity_719 import open_blank_document
import base64
import json
import subprocess

from playwright.sync_api import sync_playwright, expect

from browser_billing_workflow_677 import SERVER, SETUP
from browser_moses_office_662 import run_fixture

DATA = """
from datetime import date
from app.services import moses_schedule_lookup as lookup
lookup.office_today=lambda:date(2026,12,4)
for day in ('2026-12-07','2026-12-08'):
    s.calendar_store.create_job(dict(customer='Harbor Facilities',date=day,status='Scheduled'))
s.crm_store.create_contact(dict(customer_id=customer['id'],company_name='Billing Fixture',name='Jo Test',email='jo@example.test'))
from fastapi import Request
captured=[]
def local_mail(req,**kw):
    captured.append(json.loads(req.data))
    return MailReceipt()
import json
transport.urlopen=local_mail
@app.get('/qa682/mail')
def captured_messages():return captured
"""

def check(base,chrome,screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1024,'height':820})
        for path,data in [('login',dict(username='officeqa',password='localtest-only-662')),('login-pin',dict(pin='8341'))]:
            assert ctx.request.post(base+'/auth/'+path,data=data).ok
        p=ctx.new_page()
        p.set_default_timeout(20000)
        p.set_default_navigation_timeout(60000)
        expect.set_options(timeout=20000)
        p.goto(base+'/ui')
        p.locator('#workspaceMosesBubble').click()
        panel=p.locator('#workspaceMosesPanel')
        for text,want in [
            ('Move Harbor Facilities to 12/10.', '2026-12-08'),
            ("It's on 12/7.", '2026-12-07 → 2026-12-10'),
            ('Actually, make it December 11.', '2026-12-07 → 2026-12-11'),
            ('Yes confirm','Moved Harbor Facilities'),
            ('Create an estimate for Billing Fixture','What work'),
            ('Replace the main entrance closer.','Replace the main entrance closer'),
        ]:
            panel.locator('#mosesChatMessage').fill(text)
            with p.expect_response(lambda r:r.url.endswith('/doorks-assistant/chat')) as res:
                panel.get_by_role('button',name='Send message',exact=True).click()
            reply=res.value.json()['answer'];print(text,'→',reply,flush=True);assert want.casefold() in reply.casefold()
        p.reload();p.locator('#navReceptionist').click()
        p.locator('.moses-inbox-filters summary').click()
        p.locator('.moses-queue-tile[data-queue="Reception"]').click()
        p.get_by_role('button',name='Phone intake',exact=True).click()
        expect(p.get_by_role('heading',name='Receptionist',exact=True)).to_be_visible()
        expect(p.get_by_role('heading',name='Recent intake',exact=True)).to_be_visible()
        p.get_by_text('Practice a call',exact=True).click()
        p.get_by_label('Caller’s message').fill('Customer: Test Office. Address: 200 Example Road. Issue: Entry door sticks.')
        p.get_by_role('button',name='Preview readback').click()
        expect(p.locator('[data-readback]')).to_contain_text('Ask for caller, callback')
        expect(p.locator('[data-readback]')).to_contain_text('Practice only. No ticket created.')
        p.get_by_role('button',name='Close Practice a call').click()
        p.get_by_role('button',name='Business Hub',exact=False).first.click()
        for _ in range(2):p.get_by_text('Customers & Contacts',exact=True).filter(visible=True).last.click()
        p.get_by_role('button',name='Open customer Billing Fixture').click()
        drawer=p.locator('.drawer').last
        expect(drawer).to_contain_text('Invoice email (AP)')
        expect(drawer).to_contain_text('Jo Test')
        drawer.get_by_role('button',name='Edit billing').click()
        bill=drawer.locator('form:visible')
        bill.get_by_label('Invoice CC',exact=True).fill('payables@example.test')
        bill.get_by_role('button',name='Save',exact=True).click()
        expect(drawer.get_by_text('payables@example.test',exact=True)).to_be_visible()
        for btn,label,value in [('Add contact','Name','Sam Fixture'),('Add address','Street address','200 Test Road')]:
            drawer.get_by_role('button',name=btn).click()
            form=drawer.locator('form:visible');form.get_by_label(label,exact=True).fill(value)
            form.get_by_role('button',name='Save',exact=True).click()
            expect(drawer.get_by_text(value,exact=True)).to_be_visible()
        drawer.get_by_role('button',name='Close Billing Fixture').click()
        p.get_by_role('button',name='Open customer Billing Fixture').click()
        expect(p.locator('.drawer').last).to_contain_text('200 Test Road')
        expect(p.locator('.drawer').last).to_contain_text('Sam Fixture')
        p.on('dialog',lambda d:d.accept())
        for kind in ('invoice','estimate'):
            p.goto(base+'/ui');p.get_by_role('button',name='Business Hub',exact=False).first.click()
            open_blank_document(p, kind)
            p.locator('#doc_customer').fill('Billing Fixture');p.locator('#doc_work').fill('Main entrance inspection.')
            p.locator('#doc_completed_by').select_option(label='Office Tester')
            p.locator('#doc_tax_rate_select').select_option('7.75');p.locator('#doc_terms').select_option('Net 30')
            p.locator('#part_lookup').fill('TEST668');p.get_by_role('option',name='TEST668',exact=False).click()
            expect(p.locator('.pds-private-pricing').filter(has_text='37.19')).to_contain_text('62.8%')
            table=p.locator('.pds-doc-lines-scroll')
            for width in (390,800,1280):
                p.set_viewport_size(dict(width=width,height=850))
                assert table.evaluate('e=>e.scrollWidth <= e.clientWidth+1'), width
            if screenshots and kind=='estimate':
                p.locator('#doc_items').screenshot(path=str(screenshots/'Generator-pricing.png'))
            p.set_viewport_size(dict(width=1024,height=820))
            p.locator('#doc_save_email').click()
            if kind=='estimate':p.get_by_role('button',name='Continue without freight',exact=False).click()
            box=p.get_by_role('dialog',name='Review PDS document email')
            if kind=='invoice':box.get_by_label('I confirmed the invoice recipient',exact=False).check()
            with p.expect_response(lambda r:r.url.endswith('/decision')) as sent:
                box.get_by_role('button',name='Send email',exact=True).click()
            assert sent.value.ok
            mail=ctx.request.get(base+'/qa682/mail').json()[-1]
            email_text=json.dumps({k:v for k,v in mail.items() if k!='attachments'})
            pdf=base64.b64decode(mail['attachments'][0]['content'])
            printable=subprocess.run(['pdftotext','-','-'],input=pdf,capture_output=True,check=True).stdout.decode()
            assert '100.00' in printable and 'TEST668' in printable
            assert all(secret not in printable+email_text for secret in ('37.19','62.8%','Internal cost'))
            print(kind,'sent to local capture, actual attachment showed sale price only',flush=True)
        browser.close()

if __name__=='__main__':
    run_fixture(SERVER.replace("'price':100","'price':100,'supplier_rate':37.19").replace('uvicorn.run',SETUP+DATA+'\nuvicorn.run'),check)
