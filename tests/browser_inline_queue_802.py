"""A draft stays local. Confirm the order, then resolve only the two missing choices."""
from browser_quickbooks_batch_680 import ENV, SEED, FIXTURE_SERVER, run_fixture, sync_playwright, expect

EXTRA = """
items.save_page(req,record,{'run':'a'*32},[ET.fromstring(
    '<ItemNonInventoryRet><ListID>hinge</ListID><FullName>Hardware:Hinge</FullName></ItemNonInventoryRet>')],0)
connector._store(connector._path(req),record)
"""


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        ctx = browser.new_context(viewport={'width': 1260, 'height': 860})
        api = ctx.request
        for path, data in [('login', dict(username='officeqa', password='localtest-only-662')),
                           ('login-pin', dict(pin='8341'))]:
            assert api.post(base+'/auth/'+path, data=data).ok
        page = ctx.new_page()
        errors = []
        queue_calls = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.on('request', lambda r: queue_calls.append(r.url) if r.url.endswith('/queue-ready') else None)
        page.set_default_timeout(10000)
        po = api.get(base+'/pds-quickbooks/purchase-orders').json()['purchase_orders'][0]
        page.goto(base+'/ui')
        page.locator('#workspaceMosesBubble').click()
        chat = page.locator('#workspaceMosesPanel')
        for message in ['Make me a PO for three bronze hinges.', 'QA Door Supply']:
            chat.locator('#mosesChatMessage').fill(message)
            with page.expect_response(lambda r: r.url.endswith('/doorks-assistant/chat')):
                chat.get_by_role('button', name='Send message', exact=True).click()
        chat.get_by_role('button', name='Review purchase order').last.click()
        page.locator('#upoForm [name=work_order_number]').fill(po['job_number'])
        page.locator('#upoLines [data-key=item]').fill('Bronze Fixture')
        page.locator('#upoLines [data-key=rate]').fill('12.50')
        page.locator('#upoTax').fill('0')
        page.locator('#upoShipping').fill('0')
        page.get_by_text('Shipping & tracking', exact=True).click()
        page.locator('#upoForm [name=ship_to]').fill('Warehouse pickup')
        page.locator('#upoSave').click()
        handoff = page.locator('.drawer').last
        confirm = handoff.get_by_role('button', name='Confirm order placed with supplier')
        expect(confirm).to_be_visible()
        assert not queue_calls
        confirm.click()
        handoff.get_by_role('searchbox', name='Find a QuickBooks name').fill('Coastal Door')
        handoff.get_by_role('button', name='Link this account', exact=True).click()
        page.set_viewport_size(dict(width=390, height=844))
        expect(handoff).to_contain_text('Choosing the final item')
        assert not any(k.startswith('supplier_po:') for k in api.get(base+'/pds-quickbooks/status').json()['desktop']['postings'])
        handoff.get_by_role('combobox', name='QuickBooks item for', exact=False).fill('Hinge')
        handoff.get_by_role('option', name='Hardware:Hinge').click()
        expect(handoff).to_contain_text('Queued for Web Connector.')
        receipts = api.get(base+'/pds-quickbooks/status').json()['desktop']['postings']
        assert [v['state'] for k, v in receipts.items() if k.startswith('supplier_po:')] == ['queued']
        assert len(set(queue_calls)) == 1
        assert not errors, errors
        print("Verified the original saved PO automatically queued after its final item choice.")
        browser.close()


if __name__ == '__main__':
    run_fixture(ENV+FIXTURE_SERVER.replace('uvicorn.run(', SEED+EXTRA+'\nuvicorn.run('), check)
