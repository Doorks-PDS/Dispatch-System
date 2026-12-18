"""Follow a purchasing email to its PO and return to that message on mobile."""
from playwright.sync_api import expect, sync_playwright
from network_office_review_773 import server, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture

SEED=r"""
(root/'purchase_orders.json').write_text(json.dumps([dict(id='po-packed',po_number='PO-421',vendor='Sample Lumber',status='Open')]))
inbox.ingest(req,'delayed',center.Input(sender='Office <office@example.test>',subject='FW: Shipment delayed',
    body='From: Notify <notice@lumber.test>\nSubject: Shipment delayed\n\nSupplier: Sample Lumber\nPO # PO-421\nDelivery delayed until Tuesday.'),[],[],automatic=True)
"""


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        context=browser.new_context(viewport={'width':1220,'height':850})
        for path,data in [('/auth/login',dict(username='documentqa',password=TEST_PASSWORD)),('/auth/login-pin',dict(pin=TEST_PIN)),('/platforms/switch',dict(platform='sdc'))]:
            assert context.request.post(base+path,data=data).ok
        page=context.new_page()
        page.set_default_timeout(6500)
        page.goto(base+'/ui')
        page.locator('#sdcOfficeNav').get_by_role('button',name='Atlas Center',exact=True).click()
        page.set_viewport_size({'width':390,'height':844})
        page.locator('.atlas-type-filters summary').click()
        page.get_by_role('button',name='PO updates',exact=True).click()
        inbox=page.get_by_role('dialog',name='Atlas Center')
        inbox.get_by_role('searchbox').fill('po-421')
        item=inbox.locator('button.atlas-mail-ticket')
        expect(item).to_contain_text('Sample Lumber')
        item.click()
        ticket=page.get_by_role('dialog',name='Atlas ticket')
        expect(ticket).to_contain_text('Linked as PO evidence')
        assert ticket.evaluate('node=>node.scrollWidth<=node.clientWidth+1')
        ticket.get_by_role('button',name='Open PO-421').click()
        page.locator('#upoPreview').get_by_role('button',name='Shipment update · FW: Shipment delayed').click()
        expect(ticket).to_contain_text('Delivery delayed until Tuesday.')
        browser.close()
        print('Passed Atlas PO filter, search, mobile ticket, navigate to PO and return to original.')


if __name__=='__main__':
    run_fixture(server.replace('uvicorn.run(',SEED+'\nuvicorn.run('),check)
