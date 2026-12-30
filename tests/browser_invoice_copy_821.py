"""Exercise PDS portal correspondence against a disposable server and captured transport."""
import re
from hashlib import sha256

from playwright.sync_api import expect, sync_playwright

from browser_moses_billing_board_725 import SERVER, SETUP, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture
from browser_document_mail_801 import PNG


CAPTURE = """
from hashlib import sha256
from fastapi import Request
from app.services import pds_invoice_tracker as tracker, pds_quickbooks_bridge as qb
attempts = []
def capture(message, content, filename, *args, **kwargs):
    assert content.startswith(b'%PDF')
    attempts.append(dict(message, filename=filename, digest=sha256(content).hexdigest()))
    if message['to'] == 'hold@example.test':
        raise OSError('Simulated interruption, no provider contact')
    return 'mock-821-' + str(len(attempts))
transport.send_resend_attachment = capture
@app.get('/fixture-821/{job_id}')
def captured(job_id: str, request: Request):
    job = s.calendar_store.get_job(job_id)
    return dict(attempts=attempts, issued=sorted(tracker.accepted(request)),
                queued=sorted(qb._load(qb._ledger_path(request))['items']),
                status=job['status'], invoice=job.get('invoice_number'),
                uploads=board.read_packet(board.upload_log(request)))
"""


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        ctx = browser.new_context(viewport=dict(width=1280, height=855), service_workers='block')
        ctx.route('**/*', lambda route: route.continue_() if route.request.url.startswith(base + '/') else route.abort())
        api = ctx.request
        assert api.post(base + '/auth/login', data=dict(username='documentqa', password=TEST_PASSWORD)).ok
        assert api.post(base + '/auth/login-pin', data=dict(pin=TEST_PIN)).ok
        delivery = base + '/crm/document-delivery'
        name = 'North Entry'
        account = next(c for c in api.get(delivery).json()['items'] if c['name'] == name)
        assert api.patch(delivery + '/' + account['id'],
                         data=dict(invoice=True, url='https://fixture.example.test/upload')).ok
        endpoint = base + '/moses-action-center/pds/billing-board'

        def row(saved=True):
            rows = api.get(endpoint + ('?saved=true' if saved else '')).json()['rows']
            return next(r for r in rows if r['customer'] == name and r['kind'] == 'invoice')

        work = row(False)
        job = work['job_id']
        path = endpoint + '/invoice/' + job
        assert api.post(path + '/prepare', data=dict(revision=work['revision'])).ok
        assert api.post(path + '/stage', data=dict(revision=row()['revision'])).ok
        invoice = row()
        number = invoice['number']
        assert invoice['upload'] and number.startswith('JS')
        pdf = api.get(base + '/documents/download/' + number + '.pdf')
        assert pdf.ok and pdf.body().startswith(b'%PDF')
        digest = sha256(pdf.body()).hexdigest()

        def captured():
            return api.get(base + '/fixture-821/' + job).json()

        def history():
            return api.get(base + '/moses-pds-email/invoice/' + number + '/history').json()['items']

        page = ctx.new_page()
        page.set_default_timeout(9000)
        errors, writes, downloads, tabs = [], [], [], []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('request', lambda req: writes.append(req.url) if req.method == 'POST' else None)
        page.on('download', lambda file: downloads.append(file.suggested_filename))
        ctx.on('page', lambda popup: tabs.append(popup.url))
        board = page.locator('#pdsMosesWorkQueue section.billing-board[data-moses-tab=invoice]')
        card = board.locator('article').filter(has_text=name)
        review = page.get_by_role('dialog', name='Review PDS document email')
        body = review.get_by_role('textbox', name='Email message', exact=True)
        recipient = review.get_by_placeholder('ap@customer.com; manager@customer.com')
        cc = review.get_by_placeholder('Additional recipients')
        purpose = review.get_by_role('combobox', name='Email purpose')
        send = review.get_by_role('button', name=re.compile(r'^Send (email|again)$'))

        def button(host, label):
            return host.get_by_role('button', name=label, exact=True)

        def drafts():
            page.goto(base + '/ui')
            page.locator('#workspaceMosesBubble').wait_for()
            page.evaluate("document.dispatchEvent(new CustomEvent('pds-open-draft-library',{detail:{kind:'invoice'}}))")
            expect(board).to_be_visible()

        def uploaded():
            summary = board.get_by_text('Marked uploaded', exact=True)
            if not card.is_visible():
                summary.click()
            expect(card).to_be_visible()
            expect(button(card, 'Email')).to_be_enabled()
            expect(button(card, 'Upload')).to_be_enabled()

        def close():
            button(review, 'Close').click()
            expect(review).to_have_count(0)

        drafts()
        page.once('dialog', lambda dialog: dialog.accept())
        button(card, 'Mark already uploaded').click()
        expect(board.get_by_text('Marked uploaded', exact=True)).to_be_visible()
        uploaded()
        original = captured()
        assert len(original['uploads']['invoice/' + number]) == 1 and not history()
        assert not original['attempts'] and not original['queued'] and not original['issued']
        writes.clear()

        def verify(count):
            state = captured()
            assert len(state['attempts']) == count
            assert {k: v for k, v in state.items() if k != 'attempts'} == {
                k: v for k, v in original.items() if k != 'attempts'}
            assert not any('/upload-status' in w or '/stage' in w or '/billing-email' in w for w in writes)
            assert not errors and not downloads and not tabs, (errors, downloads, tabs)
            assert row()['upload_receipt']['uploaded']

        def compose(host, mode, count):
            expect(button(host, 'Email for PO update')).to_have_count(0)
            expect(button(host, 'Email copy')).to_have_count(0)
            button(host, 'Email').click()
            expect(review).to_have_count(1)
            expect(body).to_be_visible()
            expect(purpose).to_have_value('invoice_copy')
            expect(body).to_have_value(re.compile('Attached is a copy of invoice'))
            if mode == 'po_update':
                purpose.select_option(mode)
                expect(body).to_have_value(re.compile('Please update the purchase order'))
            expect(review).to_contain_text(number)
            expect(review).to_contain_text('invoice@prioritydoors.com')
            expect(recipient).to_have_value('ap@example.test')
            expect(send).to_be_enabled()
            message = body.input_value()
            note = ('Please update the purchase order' if mode == 'po_update'
                    else 'Attached is a copy of invoice')
            assert note in message and 'Payment is due' not in message and 'Please remit' not in message, message
            assert number in message
            if mode == 'po_update':
                assert 'invoice total of $' in message and 'revised PO' in message
            assert len(history()) == count
            verify(count)

        def submit(count, address, held=False):
            recipient.fill(address)
            confirm = review.get_by_label('I confirmed the invoice recipient', exact=False)
            if confirm.is_visible():
                confirm.check()
            cc.fill('contact@example.test')
            message = body.input_value().replace('\n', '\nReference: Receiving office.\n', 1)
            body.fill(message)
            verify(count)
            with page.expect_response(lambda r: r.url.endswith('/decision')) as decision:
                send.click()
            result = decision.value.json()
            assert result['state'] == ('uncertain' if held else 'sent'), result
            expect(review).to_contain_text('Send outcome uncertain' if held else 'Email accepted')
            if held:
                expect(send).to_be_disabled()
            else:
                assert result['status_sync'] == 'not_applicable'
            verify(count + 1)
            attempt = captured()['attempts'][-1]
            assert attempt['to'] == address and attempt['text'] == message
            assert set(attempt['cc']) == {'contact@example.test', 'invoice@prioritydoors.com'}
            assert attempt['filename'] == number + '.pdf' and attempt['digest'] == digest
            records = history()
            assert len(records) == count + 1 and records[-1]['state'] == result['state']
            assert records[-1]['to'] == address
            close()

        compose(card, 'invoice_copy', 0)
        recipient.fill('someone@example.test')
        cc.fill('team@example.test')
        body.fill('Edited invoice copy.')
        review.locator('input[type=file]').set_input_files(
            dict(name='entry.png', mimeType='image/png', buffer=PNG))
        photo = review.get_by_label('Attach entry.png', exact=False)
        expect(photo).to_be_checked()
        purpose.select_option('po_update')
        expect(body).to_have_value(re.compile('Please update the purchase order'))
        expect(send).to_be_enabled()  # Recipient and message editing resume after the history check.
        body.fill('Edited PO request.')
        expect(body).to_have_value('Edited PO request.')
        purpose.select_option('invoice_copy')
        expect(body).to_have_value('Edited invoice copy.')
        purpose.select_option('po_update')
        expect(body).to_have_value('Edited PO request.')
        expect(recipient).to_have_value('someone@example.test')
        expect(cc).to_have_value('team@example.test')
        expect(photo).to_be_checked()
        expect(send).to_be_enabled()
        # A stale or mismatched response cannot silently change the purpose
        # or leave the previous message available to send.
        def mismatch(route):
            reply = route.fetch()
            route.fulfill(response=reply, json={**reply.json(), 'number': 'JS9999999'})

        page.route(re.compile(r'/preview\?invoice_copy=true$'), mismatch, times=1)
        purpose.select_option('invoice_copy')
        expect(review).to_contain_text('Could not change the email purpose')
        expect(purpose).to_have_value('po_update')
        expect(send).to_be_disabled()
        verify(0)
        close()
        expect(board.get_by_text('Marked uploaded', exact=True)).to_be_visible()
        uploaded()
        compose(card, 'po_update', 0)
        submit(0, 'purchasing@example.test')
        assert row()['bucket'] == 'Marked uploaded'
        page.goto(base + '/ui')
        page.locator('#navEstimateInvoice').click()
        waiting = []
        page.route('**/crm/document-delivery', lambda route: waiting.append(route))
        page.locator('#pdsBusinessCards').get_by_text('Invoices', exact=True).click()
        saved = page.locator('.jobrow').filter(has_text=name).last
        # Until the portal preference arrives, the future Upload button must
        # not look like an Email action or open the portal on a fast click.
        expect(saved.get_by_text('Checking delivery…', exact=True)).to_be_visible()
        expect(button(saved, 'Email')).to_have_count(0)
        assert waiting
        for pending in waiting:
            pending.continue_()
        page.unroute('**/crm/document-delivery')
        expect(button(saved, 'Upload')).to_be_enabled()
        compose(saved, 'po_update', 1)
        expect(send).to_have_text('Send again')
        purpose.select_option('invoice_copy')
        expect(send).to_have_text('Send email')
        expect(review).to_contain_text('purchasing@example.test')
        close()
        page.set_viewport_size(dict(width=390, height=844))
        compose(saved, 'invoice_copy', 1)
        assert review.evaluate('el=>el.scrollWidth<=el.clientWidth+2')
        if screenshots:
            page.screenshot(path=str(screenshots / 'invoice-copy-mobile.png'))
        submit(1, 'records@example.test')
        page.set_viewport_size(dict(width=1280, height=855))
        drafts()
        uploaded()
        compose(card, 'invoice_copy', 2)
        submit(2, 'hold@example.test', held=True)
        drafts()
        expect(button(card, 'Review delivery history')).to_be_visible()
        expect(button(card, 'Email')).to_have_count(0)
        expect(button(card, 'Email copy')).to_have_count(0)
        expect(button(card, 'Email for PO update')).to_have_count(0)
        button(card, 'Review delivery history').click()
        expect(page.get_by_text('Invoice copy · Outcome unconfirmed', exact=True)).to_be_visible()
        for label in ('PO update request', 'Invoice copy'):
            expect(page.get_by_text(label + ' · Accepted by Resend', exact=False)).to_be_visible()
        expect(page.get_by_text('Review send hold', exact=True)).to_be_visible()
        assert [item['state'] for item in history()] == ['sent', 'sent', 'uncertain']
        verify(3)
        print('Uploaded invoice PO and copy reviews, captured recipients and PDF, history and uncertain hold passed.')
        browser.close()


if __name__ == '__main__':
    run_fixture(SERVER.replace('uvicorn.run', SETUP + CAPTURE + '\nuvicorn.run'), check)
