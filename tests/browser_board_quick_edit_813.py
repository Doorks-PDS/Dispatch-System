"""Run linked batch preparation and in-place review through a local-only mail adapter."""
import re

from playwright.sync_api import expect, sync_playwright
from browser_moses_billing_board_725 import SERVER, SETUP, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


SEED = """
from types import SimpleNamespace
from app.routers.data import _parts_path, _write_json_file
_write_json_file(_parts_path(SimpleNamespace(app=app)),dict(items=[
    dict(id='qa-guide',part_number='G-225',description='Stainless guide',price=46.5)]))
sent=[]
def capture(msg,pdf,filename,*args,**kw):
    assert pdf.startswith(b'%PDF')
    sent.append([msg['to'],filename])
    return 'accepted-'+str(len(sent))
transport.send_resend_attachment=capture
@app.get('/captured-mail')
def messages():return dict(sent=sent)
"""


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        ctx = browser.new_context(viewport={'width': 1420, 'height': 940})
        api = ctx.request
        endpoint = base + '/moses-action-center/pds/billing-board'

        def post(path, **data):
            res = api.post(path, data=data)
            assert res.ok, res.text()
            return res.json()

        def by_name(name, kind='invoice'):
            return next(row for row in api.get(endpoint).json()['rows']
                        if row['kind'] == kind and row['customer'] == name)

        def messages():
            return api.get(base + '/captured-mail').json()['sent']

        post(base + '/auth/login', username='documentqa', password=TEST_PASSWORD)
        post(base + '/auth/login-pin', pin=TEST_PIN)
        jobs = {j['customer']: j for j in api.get(base + '/calendar/jobs').json()['jobs']}
        for name in ['North Entry', 'South Entry']:
            job = jobs[name]
            quote = post(base + '/documents/estimate', customer=name, job_id=job['id'], job_number=job['job_number'],
                         customer_id=job['customer_id'], work='Adjust the closer.', terms='Net 45', tax_rate=8.25,
                         items=[dict(code='CREW', kind='labor', description='Crew labor', qty=2, rate=217, taxable=False)])['doc']
            if name == 'North Entry':
                approved = quote['number']
                assert api.put(base + '/document-approvals/estimate:' + approved, data=dict(
                    approved=True, filename=quote['filename'], estimate_number=approved)).ok
        next_invoice = api.get(base + '/documents/next-number/invoice').json()['number']
        page = ctx.new_page()
        page.set_default_timeout(12500)
        errors = []
        page.on('pageerror', lambda exc: errors.append(str(exc)))
        page.on('dialog', lambda d: d.accept() if d.message.startswith('Discard your changes') else
                (errors.append(d.message), d.dismiss()))
        page.goto(base + '/ui')
        page.locator('#workspaceMosesBubble').wait_for()
        page.evaluate("document.dispatchEvent(new CustomEvent('pds-open-draft-library',{detail:{kind:'invoice'}}))")
        board = page.locator('#pdsMosesWorkQueue')

        def button(parent, name):
            return parent.get_by_role('button', name=name, exact=True)

        def ticket(name):
            return board.locator('article.billing-board-ticket').filter(has_text=name)

        button(board, 'Choose jobs to draft').click()
        for name in ['North Entry', 'South Entry', 'Third Entry']:
            ticket(name).get_by_role('switch').check()
        button(board, 'Prepare drafts').click()
        confirm = board.get_by_role('dialog', name='Confirm invoice drafts')
        go = button(confirm, 'Continue')
        expect(go).to_be_disabled()
        source = confirm.get_by_label(re.compile('Invoice source for North'))
        expect(source).to_contain_text('Approved ' + approved)
        source.get_by_role('radio',name=re.compile(approved)).check()
        expect(go).to_be_disabled()
        confirm.get_by_label(re.compile('Invoice source for South')).get_by_role('radio',name=re.compile('Use field paperwork')).check()
        expect(go).to_be_enabled()
        go.click()
        north = ticket('North Entry')
        expect(north).to_contain_text('Source estimate ' + approved)
        expect(north).to_contain_text('Net 45')
        assert not by_name('South Entry')['estimate_pending']
        assert not by_name('South Entry')['source_estimate_number']
        expect(ticket('Third Entry')).to_contain_text('Single tech labor')
        ticket('Third Entry').get_by_role('switch').check()
        button(north, 'Quick edit').click()
        edit = page.get_by_role('region', name='Quick edit invoice')
        expect(edit.get_by_label('Hours')).to_have_value('2')
        edit.get_by_label('Hours').fill('2.5')
        edit.get_by_label('Payment terms').fill('Net 60')
        edit.get_by_label('Find a part or service').fill('G-225')
        edit.get_by_role('button', name=re.compile('Stainless guide')).click()
        edit.get_by_label('Qty').fill('2')
        button(edit, 'Add line').click()
        edit.get_by_label('Description').last.fill('Parking')
        edit.get_by_label('Unit price').last.fill('12.50')
        button(edit, 'Add part').click()
        button(edit, 'Remove line 4').click()
        expect(edit).to_contain_text('Total $655.67')
        for width in [1350, 390, 320]:
            page.set_viewport_size(dict(width=width,height=850))
            assert edit.evaluate("e=>[e,e.querySelector('form'),...e.querySelectorAll('.billing-quick-line')].every(n=>n.scrollWidth<=n.clientWidth+2)")
            expect(button(edit,'Save draft')).to_be_in_viewport()
            if screenshots:
                page.screenshot(path=screenshots / f'quick-invoice-{width}.png')
        button(edit, 'Save draft').click()
        expect(edit).to_have_count(0)
        expect(north).to_contain_text('Net 60')
        expect(north).to_contain_text('Parking')
        expect(north).to_contain_text('Source estimate ' + approved)
        expect(ticket('Third Entry').get_by_role('switch')).to_be_checked()
        previous = by_name('North Entry')
        assert previous['can_stage'] and previous['invoice_summary']['amount'] == '655.67'
        button(north, 'Quick edit').click()
        edit.get_by_label('Payment terms').fill('Due now')
        button(edit, 'Cancel').click()
        expect(edit).to_have_count(0)
        assert previous == by_name('North Entry')
        assert api.get(base + '/documents/next-number/invoice').json()['number'] == next_invoice
        assert not messages()
        page.set_viewport_size(dict(width=1280,height=900))
        row = by_name('Estimate Labor', 'estimate')
        post(endpoint+'/estimate/'+row['job_id']+'/prepare',revision=row['revision'])
        button(board,'Estimates').click()
        estimate = ticket('Estimate Labor')
        button(estimate,'Quick edit').click()
        edit = page.get_by_role('region',name='Quick edit estimate')
        expect(edit).to_contain_text('Confirm recommended material')
        expect(button(edit,'Save & review email')).to_be_disabled()
        button(edit,'Add part').click()
        edit.locator('.billing-quick-line').last.get_by_label('Item').fill('G-225')
        edit.get_by_label('Description').last.fill('Stainless guide')
        edit.get_by_label('Unit price').last.fill('46.50')
        edit.get_by_label('Payment terms').fill('Net 45')
        edit.get_by_label('Tax rate (%)').fill('7.75')
        for box in edit.locator('.billing-quick-checks input').all():
            box.check()
        button(edit,'Save & review email').click()
        review = page.get_by_role('dialog',name='Review selected emails')
        expect(review).to_contain_text('buyer@example.test')
        expect(review).to_contain_text('Net 45')
        assert not messages()
        button(review,'Send 1 email').click()
        expect(review).to_contain_text('1 accepted')
        assert len(messages()) == 1 and messages()[0][0] == 'buyer@example.test'
        assert messages()[0][1].startswith('RE')
        button(review,'Done').click()
        button(board,'Email batch').click()
        board.get_by_role('switch',name='Select all').check()
        button(board,'Review emails (3)').click()
        expect(button(review,'Send 3 emails')).to_be_enabled()
        expect(review).to_contain_text('$655.67')
        assert len(messages()) == 1
        button(review,'Send 3 emails').click()
        expect(review).to_contain_text('3 accepted',timeout=15000)
        assert len(set(doc for _,doc in messages())) == 4
        assert all(addr=='ap@example.test' and doc.startswith('JS') for addr,doc in messages()[1:])
        assert not errors, errors
        browser.close()
        print('Batch sources, card edits, responsive review and isolated delivery of four unique PDFs passed.')


if __name__ == '__main__':
    setup = SETUP.replace('"parts_required":"None"', '"parts_required":"Guide hardware"')
    run_fixture(SERVER.replace('uvicorn.run(',setup+SEED+'\nuvicorn.run('),check)
