"""Exercise job to RFQ to explicit simulated submission in a disposable PDS server."""
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


STUB = '''
s.calendar_store.create_job(dict(customer='Sample Door Plant',status='Dispatch',address='6 Example Lane',date='2026-12-11'))
from app.services import moses_email_transport as simulated
from app.routers import pds_supplier_quotes as pricing
def fake_send(message):
    assert message['to']=='buyer@vendor.test' and message['cc']==['documentqa@example.test']
    assert [a['filename'] for a in message['attachments']]==['door.pdf']
    return 'simulated-rfq'
simulated.send_resend=fake_send
simulated.ready=lambda sender:None
pricing._email_readiness=lambda recipient='':dict(send_ready=True,setup_issues=[],reply_to='reply@office.test',**{'from':'sender@office.test'})
'''


def check(base,chrome,screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        context=browser.new_context(viewport={'width':1300,'height':900})
        api=context.request
        assert api.post(base+'/auth/login',data=dict(username='documentqa',password=TEST_PASSWORD)).ok
        assert api.post(base+'/auth/login-pin',data=dict(pin=TEST_PIN)).ok
        supplier=api.post(base+'/pds-purchase-orders/suppliers',data=dict(data=dict(
            name='Demo Supply',email='primary@vendor.test',contact_emails='east@vendor.test; west@vendor.test')))
        assert supplier.ok
        ident=supplier.json()['item']['id']
        def quotes():
            return api.get(base+'/pds-supplier-quotes').json()['items']
        page=context.new_page()
        page.set_default_timeout(15000)
        errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.on('dialog',lambda d:d.accept())
        page.goto(base+'/ui')
        page.locator('#workspaceMosesBubble').wait_for()
        def nav(id):
            page.locator(id).evaluate('b=>b.click()')
        def button(scope,name):
            return scope.get_by_role('button',name=name,exact=True)
        nav('#navAllJobs')
        page.locator('.jobrow').filter(has_text='Sample Door Plant').first.click()
        page.get_by_role('button',name='Request supplier quote',exact=True).last.click()
        modal=page.get_by_role('dialog',name='＋ Supplier Quote Request')
        modal.locator('[name=supplier_id]').select_option(ident)
        assert modal.locator('[name=job_number]').input_value()
        email=modal.locator('[name=recipient_email]')
        expect(email).to_have_value('primary@vendor.test')
        button(modal,'west@vendor.test').click()
        expect(email).to_have_value('west@vendor.test')
        modal.locator('[name=description]').fill('Please quote a custom storefront panel.')
        modal.locator('[type=file]').set_input_files(dict(name='door.pdf',mimeType='application/pdf',buffer=b'%PDF-1.4 sample'))
        for width in (390,320):
            page.set_viewport_size(dict(width=width,height=844))
            assert modal.evaluate('e=>e.scrollWidth<=e.clientWidth+1')
        button(modal,'Review & send').click()
        expect(button(modal,'Send email')).to_be_enabled()
        assert len(quotes())==1 and quotes()[0]['status']=='draft'
        expect(modal.locator('.rfq-meta')).to_contain_text('west@vendor.test')
        expect(modal.locator('.rfq-meta')).to_contain_text('documentqa@example.test')
        assert modal.evaluate('e=>e.scrollWidth<=e.clientWidth+1')
        button(modal,'Edit request').click()
        email.fill('buyer@vendor.test')
        button(modal,'Review & send').click()
        expect(modal.locator('.rfq-meta')).to_contain_text('buyer@vendor.test')
        expect(modal.locator('a')).to_have_count(1)
        if screenshots:page.screenshot(path=screenshots/'rfq-preview.png')
        button(modal,'Send email').click()
        expect(modal).to_contain_text('Request submitted')
        row,=quotes()
        assert row['sent_to']=='buyer@vendor.test' and row['sent_cc']==['documentqa@example.test']
        assert row['provider_message_id']=='simulated-rfq' and row['status']=='awaiting_supplier'
        button(modal,'Done').click()
        expect(modal).to_have_count(0)
        page.set_viewport_size(dict(width=1300,height=900))
        page.locator('.drawer-close:visible').last.click()
        nav('#navJobFlow')
        button(page.locator('#workspaceBody'),'Moses — Job Flow assistant').click()
        queue=page.locator('#pdsMosesWorkQueue')
        queue.get_by_role('button',name='Supplier Pricing').click()
        button(queue,'+ Request Supplier Quote').click()
        modal.locator('[name=supplier_id]').select_option(ident)
        email.fill('south@vendor.test')
        modal.locator('[name=description]').fill('Please quote a custom jamb.')
        button(modal,'Save Draft').click()
        card=queue.locator('article').filter(has_text='custom jamb')
        expect(card).to_contain_text('south@vendor.test')
        button(card,'Review Email & Send').click()
        expect(modal.locator('.rfq-meta')).to_contain_text('south@vendor.test')
        button(modal,'Edit request').click()
        expect(email).to_have_value('south@vendor.test')
        button(modal,'Close without saving').click()
        button(queue,'Close ×').click()
        nav('#navPartsList')
        page.locator('[aria-controls=pdsQuoteQueue]').click()
        page.locator('#pdsQuoteQueue').get_by_role('button',name='Edit & send').first.click()
        expect(email).to_have_value('south@vendor.test')
        modal.locator('[name=quantity]').fill('4')
        modal.locator('[name=notes]').fill('Quote price with freight included.')
        button(modal,'Review & send').click()
        expect(modal.locator('.rfq-text')).to_contain_text('Quote price with freight included.')
        button(modal,'Keep draft').click()
        assert len(quotes())==2 and quotes()[0]['quantity']==4
        assert not errors,errors
        print('RFQ ticket, mobile review, explicit simulated send, draft resume, Job Flow and parts catalog passed')
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run(',STUB+'\nuvicorn.run('),check)
