"""AR to manual email, using a disposable Desktop ledger and in-memory provider."""
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_quickbooks_batch_680 import ENV, SEED, run_fixture, sync_playwright, expect

REMINDERS = """
from datetime import datetime, timedelta, timezone
from io import BytesIO
from secrets import token_hex
from app.services import pds_native_receivables as ar, moses_email_transport as transport
now = datetime.now(timezone.utc)
today = now.astimezone(ar.PACIFIC).date()
def invoices(request, profile):
    return [
        dict(txn='fixture-'+number, qb_number=number, customer='Fixture Properties',
             customer_list_id='unlinked' if number=='8082' else 'customer1',
             total='75.00', tax='0.00', balance='50.00', invoice_date=str(today-timedelta(days=30)),
             due=str(today+timedelta(days=3 if number=='8084' else -3)),
             as_of=(now-timedelta(days=2) if number=='8081' else now).isoformat())
        for number in ['8081','8082','8083','8084']
    ]
ar.tickets = invoices
os.environ.update(MOSES_DOCUMENTS_FROM='noreply@example.test',PDS_GENERAL_REPLY_TO='reply@example.test',
                  MOSES_EMAIL_PROVIDER='resend',RESEND_API_KEY='re_'+token_hex(8))
outbox = []
def capture(request, timeout):
    data = json.loads(request.data)
    assert data['to'] == ['temporary@example.test'] and len(outbox)==0
    assert '#b42318' in data['html'] and '3 days late</strong> <br>' in data['html']
    assert 'QuickBooks invoice #8083' in data['text'] and '$50.00' in data['text']
    outbox.append(data)
    result = BytesIO(b'{"id":"accepted-only-in-fixture"}')
    result.status = 200
    return result
transport.urlopen = capture
"""


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        ctx = browser.new_context(viewport={'width': 390, 'height': 844})
        api = ctx.request
        for path, data in [('/auth/login',dict(username='documentqa', password=TEST_PASSWORD)),
                           ('/auth/login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+path, data=data).ok
        api.post(base+'/pds-moses-center/morning-review')
        page = ctx.new_page()
        page.set_default_timeout(15000)
        sends, errors = [], []
        page.on('request', lambda r: sends.append(r.url) if r.url.endswith('/send') else None)
        page.on('response', lambda r: errors.append(r.url) if r.status>=500 else None)
        page.on('pageerror', lambda err: errors.append(str(err)))

        def open_ar():
            page.goto(base+'/ui')
            page.locator('#navAccounting').evaluate('e=>e.click()')
            pin = page.get_by_label('Office PIN')
            expect(pin.or_(page.locator('#pdsAcctHubCards'))).to_be_visible(timeout=15000)
            if pin.is_visible():
                pin.fill(TEST_PIN)
                page.get_by_role('button',name='Unlock',exact=True).click()
            page.locator('#pdsAcctHubCards').get_by_role('button',name='Accounts Receivable').click()
            page.get_by_role('button',name='All time',exact=True).click()

        def draft(number, expected):
            card = page.locator('#acct_content article').filter(has_text='QuickBooks #'+number)
            button = card.get_by_role('button',name='Send reminder',exact=True)
            with page.expect_response(lambda r:r.url.endswith('/reminder-draft')) as event:
                button.click()
            assert event.value.status==expected, event.value.text()
            return card, button

        # Inject the tracker response only. Neither the fixture clock nor a live provider is enabled.
        def hold(route):
            result = route.fetch()
            data = result.json()
            data['enabled'] = True
            stale = next(row for row in data['desktop_invoices'] if row['qb_number']=='8081')
            stale.update(customer_enabled=True, automatic_hold='Run Web Connector to verify the current balance.')
            route.fulfill(response=result,json=data)
        page.route('**/pds-quickbooks/desktop/tracker',hold)
        open_ar()
        page.get_by_role('button',name='Reminders on hold · 1',exact=True).click()
        panel = page.locator('.drawer').last
        expect(panel.locator('.pds-breakdown-ticket')).to_have_count(1)
        expect(panel).to_contain_text('Run Web Connector to verify the current balance.')
        panel.get_by_role('button',name='Details & history').click()
        expect(panel).to_contain_text('Reminder on hold · Run Web Connector')
        if screenshots:
            panel.screenshot(path=str(screenshots/'reminder-hold.png'))
        panel.locator('.drawer-close').click()
        panel.locator('.drawer-close').click()
        page.unroute('**/pds-quickbooks/desktop/tracker',hold)
        open_ar()
        for number, reason in [('8081','Run Web Connector'),('8082','Link a QuickBooks customer')]:
            card, button = draft(number, 409)
            expect(card.locator('[role=status]').filter(has_text=reason)).to_be_visible()
            expect(button).to_be_enabled()
            assert card.evaluate('e=>e.scrollWidth<=e.clientWidth+1')
            if screenshots:
                card.screenshot(path=str(screenshots/(number+'-blocked.png')))
        draft('8083', 200)
        mail = page.locator('.pds-mail')
        expect(mail.locator('[data-reminder-note]')).to_contain_text('one-time invoice email')
        expect(mail.locator('[data-to]')).to_have_value('')
        assert mail.locator('[data-cc]').evaluate('e=>e.readOnly')
        assert 'Past due' in mail.locator('[data-subject]').input_value()
        mail.locator('[data-to]').fill('temporary@example.test')
        mail.locator('[data-review]').click()
        preview = mail.locator('[data-preview]')
        for value in ['temporary@example.test','QuickBooks invoice #8083','$50.00','3 days late']:
            expect(preview).to_contain_text(value)
        assert not sends
        if screenshots:
            preview.screenshot(path=str(screenshots/'overdue-review.png'))
        preview.get_by_role('button',name='Send email',exact=True).click()
        expect(mail.locator('[data-status]')).to_contain_text('Submitted to Resend')
        rows = api.get(base+'/pds-quickbooks/desktop/tracker').json()['desktop_invoices']
        sent = next(r for r in rows if r['qb_number']=='8083')
        assert sent['history'][0]['state']=='Accepted'
        assert sent['history'][0]['to']==['temporary@example.test'] and not sent['to']
        page.set_viewport_size({'width': 1280, 'height': 900})
        open_ar()
        draft('8084', 200)
        expect(mail.locator('[data-reminder-note]')).to_be_visible()
        expect(mail.locator('[data-to]')).to_have_value('')
        message = mail.locator('[data-body]').input_value()
        assert 'friendly reminder' in message and 'Due in 3 days' in message
        with page.expect_response(lambda r: r.url.endswith('/reminder-draft')) as created, \
             page.expect_response(lambda r: '/pds-business-mail/' in r.url and r.request.method=='GET') as opened:
            mail.locator('[data-reminder-refresh]').click()
        assert created.value.ok and opened.value.ok
        assert opened.value.url.endswith('/pds-business-mail/'+created.value.json()['id'])
        expect(mail.locator('[data-status]')).to_contain_text('Fresh reminder ready for review')
        expect(mail.locator('[data-body]')).to_have_value(message)
        assert len(sends)==1 and not errors, (sends, errors)
        browser.close()
        print('AR blocked drafts, one-time recipient, preview, fake send, history, upcoming copy and refresh passed.')


if __name__ == '__main__':
    config = ENV + f"os.environ['DOORKS_ACCOUNTING_PIN']={TEST_PIN!r}\n"
    run_fixture(config+SERVER.replace('uvicorn.run(',SEED+REMINDERS+'\nuvicorn.run('), check)
