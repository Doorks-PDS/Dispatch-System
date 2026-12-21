"""Follow one missing PO on mobile, with a concurrent desktop reviewer."""
from playwright.sync_api import expect, sync_playwright
from network_office_review_773 import server, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture

SEED=r"""
inbox.ingest(req,'customer-question',center.Input(sender='buyer1000@example.test',subject='Delivery question',
    body='Can you check the status of order SD-1000?'),[],[],automatic='direct')
(root/'purchase_orders.json').write_text(json.dumps([
    dict(id='first',po_number='PO-00301',vendor='Sample Lumber',status='Open',customer='Old wing',
         description='Redwood boards',date='2026-12-01',ship_to='19 Example Way'),
    dict(id='second',po_number='PO-00302',vendor='Sample Lumber',status='Open',customer='Library annex',
         description='White oak panels',date='2026-12-10',ship_to='21 Example Way')]))
inbox.ingest(req,'missing-order',center.Input(sender='Office <office@example.test>',subject='FW: Shipment rescheduled',
    body='From: Notify <notice@lumber.test>\nSubject: Shipment rescheduled\n\nSupplier: Sample Lumber\nTracking #: AB8734567\nNew delivery to 21 Example Way on Friday.'),[],[],automatic=True)
"""


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        context=browser.new_context(viewport={'width':1220,'height':850})
        for path,data in [('/auth/login',dict(username='documentqa',password=TEST_PASSWORD)),('/auth/login-pin',dict(pin=TEST_PIN)),('/platforms/switch',dict(platform='sdc'))]:
            assert context.request.post(base+path,data=data).ok

        def open_ticket(width):
            page=context.new_page()
            page.set_default_timeout(6500)
            page.goto(base+'/ui')
            page.locator('#sdcOfficeNav').get_by_role('button',name='Atlas Center',exact=True).click()
            page.set_viewport_size({'width':width,'height':844})
            inbox=page.get_by_role('dialog',name='Atlas Center')
            inbox.get_by_role('searchbox').fill('AB8734567')
            expect(inbox).to_contain_text('PO not found')
            inbox.get_by_role('button',name='Compare orders').click()
            ticket=page.get_by_role('dialog',name='Atlas ticket')
            expect(ticket).to_contain_text('New delivery to 21 Example Way')
            expect(ticket.locator('.atlas-po-picker article')).to_have_count(2)
            assert ticket.evaluate('node=>node.scrollWidth<=node.clientWidth+1')
            return page,inbox,ticket

        desktop,_,stale=open_ticket(1220)
        phone,inbox,ticket=open_ticket(390)
        search=ticket.get_by_role('searchbox')
        search.fill('Nonexistent project')
        expect(ticket).to_contain_text('No matching orders.')
        search.fill('library oak')
        options=ticket.locator('.atlas-po-picker article')
        expect(options).to_have_count(1)
        expect(options).to_contain_text('White oak panels')
        expect(options).to_contain_text('21 Example Way')
        options.get_by_role('button',name='Link PO-00302').click()
        expect(ticket).to_contain_text('Linked as PO evidence')
        expect(ticket).to_contain_text('New delivery to 21 Example Way')
        stale.get_by_role('button',name='Link PO-00301').click()
        expect(stale).to_contain_text('This message changed')
        ticket.get_by_role('button',name='Close',exact=True).click()
        expect(inbox.locator('.atlas-mail-ticket')).to_have_count(0)
        inbox.get_by_role('button',name='Filed by Atlas').click()
        expect(inbox.locator('.atlas-mail-ticket')).to_contain_text('PO-00302')
        inbox.locator('.atlas-mail-ticket').click()
        ticket.get_by_role('button',name='Open PO-00302').click()
        phone.locator('#upoPreview').get_by_role('button',name='Shipment update · FW: Shipment rescheduled').click()
        expect(ticket).to_contain_text('New delivery to 21 Example Way')
        ticket.get_by_role('button',name='Close',exact=True).click()
        phone.evaluate("window.atlasInbox.open()")
        inbox.get_by_role('searchbox').fill('Delivery question')
        inbox.locator('.atlas-mail-ticket').click()
        expect(ticket.get_by_role('button',name='Open order SD-1000')).to_be_visible()
        ticket.locator('summary',has_text='Reply by email').click()
        draft='We are checking the delivery date and will follow up.'
        ticket.get_by_label('Reply',exact=True).fill(draft)
        ticket.get_by_role('button',name='Save reply draft').click()
        expect(ticket).to_contain_text('Reply saved.')
        ticket.get_by_role('button',name='Close',exact=True).click()
        inbox.get_by_role('button',name='Draft replies').click()
        expect(inbox.locator('.atlas-mail-ticket')).to_have_count(1)
        inbox.locator('.atlas-mail-ticket').click()
        expect(ticket.get_by_label('Reply',exact=True)).to_have_value(draft)
        ticket.get_by_role('button',name='Open order SD-1000').click()
        order=phone.get_by_role('dialog',name='SDC order ticket')
        order.locator('summary',has_text='Atlas Center emails (1)').click()
        order.get_by_role('button',name='Delivery question').click()
        expect(ticket).to_contain_text('Reply · Draft')
        browser.close()
        print('Passed Atlas PO comparison, stale desktop conflict, saved reply and order round trips.')


if __name__=='__main__':
    run_fixture(server.replace('uvicorn.run(',SEED+'\nuvicorn.run('),check)
