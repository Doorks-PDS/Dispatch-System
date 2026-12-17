"""Verify both editable document emails against a local, captured mail transport."""
import base64
from playwright.sync_api import expect, sync_playwright
from browser_billing_workflow_677 import SETUP
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


SEED = """
import json
mail=[]
def record(request, *args, **kwargs):
    mail.append(json.loads(request.data))
    return MailReceipt()
transport.urlopen=record
@app.get('/local-mail-capture')
def captured():
    return mail
s.calendar_store.update_job(job['id'],dict(approved=True,estimate_number='RE00677',po_number='20401'))
"""

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=')


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        ctx = browser.new_context(viewport={'width':1200,'height':880})
        api = ctx.request
        assert api.post(base+'/auth/login',data=dict(username='documentqa',password=TEST_PASSWORD)).ok
        assert api.post(base+'/auth/login-pin',data=dict(pin=TEST_PIN)).ok
        job = next(j for j in api.get(base+'/calendar/jobs').json()['jobs'] if j['customer']=='Billing Fixture')
        sign = api.post(base+'/documents/signoff', data={'job_id':job['id']}).json()['doc']['filename']
        def photo(name):
            return {'name':name,'mimeType':'image/png','buffer':PNG}
        assert api.post(base+'/calendar/jobs/'+job['id']+'/attachments', multipart={'files':photo('opening.png')}).ok
        page = ctx.new_page()
        page.set_default_timeout(9000)
        errors = []
        page.on('pageerror',lambda e:errors.append(str(e)))
        for index, kind in enumerate(['Invoices','Estimates']):
            page.set_viewport_size({'width':1200,'height':880})
            page.goto(base+'/ui')
            page.locator('#navEstimateInvoice').click()
            page.locator('#pdsBusinessCards').get_by_text(kind,exact=True).click()
            row = page.locator('.jobrow').filter(has_text='Billing Fixture').last
            row.get_by_role('button',name='Email',exact=True).click()
            dialog = page.get_by_role('dialog',name='Review PDS document email')
            message = dialog.get_by_role('textbox',name='Email message',exact=True)
            expect(message).to_be_visible()
            initial = message.input_value()
            if not index:
                assert 'Hello, (APPROVED ESTIMATE #RE00677 / PO #20401)' in initial, initial
                dialog.get_by_label('I confirmed the invoice recipient',exact=False).check()
            else:
                assert 'APPROVED ESTIMATE' not in initial
            if index:
                # If the server restores the standard sign-off, require a new review.
                message.fill('Please see the attached estimate.')
                dialog.get_by_role('button',name='Send email',exact=True).click()
                expect(message).to_have_value('Please see the attached estimate.\n\nThank you,\nPriority Door Systems')
                assert len(api.get(base+'/local-mail-capture').json())==index
            dialog.get_by_label('Attach '+sign,exact=False).check()
            dialog.get_by_label('Attach opening.png',exact=False).check()
            if index:
                dialog.get_by_role('button',name='Remove opening.png from email').click()
            message.fill('Test a change')
            dialog.get_by_role('button',name='Restore original').click()
            expect(message).to_have_value(initial)
            edited = initial.replace('\n','\nPlease see the signed ticket.\n',1)
            message.fill(edited)
            if not index:
                dialog.locator('input[type=file]').set_input_files(photo('return.png'))
                expect(dialog.get_by_label('Attach return.png',exact=False)).to_be_checked()
                expect(message).to_have_value(edited)
            else:
                expect(dialog.get_by_label('Attach return.png',exact=False)).not_to_be_checked()
            page.set_viewport_size({'width':390,'height':844})
            assert dialog.evaluate('e=>e.scrollWidth<=e.clientWidth+1')
            if screenshots:
                message.scroll_into_view_if_needed()
                page.screenshot(path=str(screenshots/(kind+'.png')))
            with page.expect_response(lambda r:r.url.endswith('/decision')) as receipt:
                dialog.get_by_role('button',name='Send email',exact=True).click()
            assert receipt.value.json()['sent']
            emails = api.get(base+'/local-mail-capture').json()
            assert len(emails)==index+1
            sent = emails[-1]
            assert sent['text']==edited
            files = [f['filename'] for f in sent['attachments']]
            assert files==(['RE00677.pdf',sign] if index else ['JS00677.pdf',sign,'opening.png','return.png']), files
        assert not errors,errors
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run',SETUP+SEED+'\nuvicorn.run'),check)
