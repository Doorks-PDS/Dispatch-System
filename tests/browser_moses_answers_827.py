"""Verify real Draft reply behavior with a disposable PDF, offline receipt and customer."""
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


SEED = r"""
from types import SimpleNamespace
from app.routers import pds_moses_center as center
from app.services import moses_pds_document_email as mail, moses_email_transport as transport
from app.services import pds_desktop_numbers as desktop
req = SimpleNamespace(app=app, state=SimpleNamespace())
job = s.calendar_store.create_job(dict(customer='Sample Offices', address='84 Sample Lane',
    date='2025-02-04', status='Complete', invoice_email='manager@example.test', contact_email='manager@example.test'))
doc = s.documents_store.create_pdf('invoice', dict(number='JS00827', job_id=job['id'],
    customer=job['customer'], job_number=job['job_number'], service_address=job['address'],
    work='Invoice Includes - Front entry\nAdjusted the strike.', terms='Net 30', tax_rate=0,
    items=[dict(kind=kind,code=code,qty=1,rate=rate,description=label,taxable=False)
           for kind,code,rate,label in [('trip','TRIP',190,'Trip Charge'),('fuel','FUEL',20,'Fuel Surcharge'),
                                        ('labor','LABOR',190,'Single technician labor')]]))
assert doc['number']=='JS00827'
subject = 'Invoice #'+doc['number']+' - '+doc['customer']
snap = dict(kind='invoice', workspace='pds', customer=doc['customer'], job_id=job['id'],
            job_number=job['job_number'], filename=doc['filename'], number=doc['number'],
            subject=subject, to='manager@example.test', to_recipients=['manager@example.test'],
            cc_recipients=['invoice@prioritydoors.com'], pdf_sha256=desktop.digest(
                (s.documents_store.dir/doc['filename']).read_bytes()), accounting_source_hash=desktop.source_hash('invoice',doc))
mail._save(mail._file(req),[dict(snapshot=snap, state='sent', completed_at='2025-02-05T00:00:00Z',
                               delivery_status='accepted_by_provider',provider_message_id='offline-827')])
question = ("Thanks for the invoice. It lists a $190 Trip Charge and a separate "
            "Fuel Charge of $20. Could you explain what the trip fee covers?\n\nThank you,\n\nCasey Example\nGeneral Manager")
center.store(req, center.Input(sender='Casey Example <manager@example.test>',
             subject='Re: '+subject, body=question), 'fixture-question', auto_route=True,
             mail=dict(mail_to=['moses@prioritydoors.com'], mail_cc=['invoice@prioritydoors.com']))
outbound = []
def block(*args, **kwargs):
    outbound.append('unexpected')
    raise AssertionError('No transport calls expected.')
transport.send_resend = mail.send_resend_attachment = block
@app.get('/local-out')
def local_out():
    return outbound
"""


def check(base, chrome, shots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        context = browser.new_context(viewport=dict(width=1280, height=900))
        api = context.request
        for path, data in [('login', dict(username='documentqa', password=TEST_PASSWORD)),
                           ('login-pin', dict(pin=TEST_PIN))]:
            assert api.post(base+'/auth/'+path, data=data).ok
        api.post(base+'/pds-moses-center/morning-review')
        jobs = api.get(base+'/calendar/jobs').json()['jobs']
        page = context.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.route('**/send', lambda route: (errors.append('Unexpected send'), route.abort()))
        page.goto(base+'/ui')
        page.locator('#navReceptionist').click()
        ticket = page.locator('.moses-inquiry-ticket').filter(has_text='JS00827').first
        expect(ticket).to_be_visible()
        draft = ticket.get_by_role('button', name='Draft reply', exact=True)
        assert draft.is_visible(), ticket.inner_text()
        with page.expect_response('**/pds-business-mail/*') as initial:
            draft.click()
        record = initial.value.json()
        answer = record['customer_answer']
        assert answer['document']=='Invoice JS00827'
        assert isinstance(answer['review'], list) and answer['revision']
        assert answer['filename'].endswith('.pdf')
        drawer = page.locator('.drawer').last
        body = drawer.get_by_label('Reply', exact=True)
        expect(body).to_be_visible()
        expect(drawer.get_by_label('To', exact=True)).to_have_value('manager@example.test')
        text = body.input_value()
        assert all(term in text.lower() for term in ('technicians', 'fuel', '$190', '$20', '$210')), text
        assert 'accounting team will review' not in text.lower()
        send = drawer.get_by_role('button', name='Approve and send', exact=True)
        expect(send).to_be_disabled()
        source = drawer.get_by_role('link', name='View Invoice JS00827')
        expect(source).to_be_visible()
        pdf = api.get(base + source.get_attribute('href'))
        assert pdf.ok and pdf.body().startswith(b'%PDF')
        for width in (1280, 390):
            page.set_viewport_size(dict(width=width, height=890))
            assert drawer.evaluate("e=>e.scrollWidth<=e.clientWidth+2")
            if shots:
                body.scroll_into_view_if_needed()
                page.screenshot(path=shots/f'reply-{width}.png')
        edited = text.replace('Moses\n', 'Thank you,\nMoses\n')
        assert edited!=text
        body.fill(edited)
        save = drawer.get_by_role('button',name='Save for approval',exact=True)
        save.click()
        expect(send).to_be_enabled()
        expect(body).to_have_value(edited)
        cc = drawer.get_by_label('CC', exact=True)
        cc.fill('unverified@example.test')
        expect(send).to_be_disabled()
        with page.expect_response('**/pds-business-mail/*') as blocked:
            save.click()
        assert blocked.value.status==409
        expect(drawer).to_contain_text('Use the verified invoice or estimate recipients')
        expect(send).to_be_disabled()
        saved = api.get(initial.value.url).json()
        assert saved['body']==edited and saved['customer_answer']==answer
        assert saved['cc']==record['cc']
        assert not errors, errors
        assert api.get(base+'/local-out').json() == []
        assert api.get(base+'/calendar/jobs').json()['jobs'] == jobs
        browser.close()
        print('Verified customer charge reply, invoice reference, mobile layout and editable approval without sending.')


if __name__ == '__main__':
    run_fixture(SERVER.replace('uvicorn.run(',SEED+'\nuvicorn.run('),check)
