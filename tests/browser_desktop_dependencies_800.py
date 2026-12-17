"""Create two items in one posting review using a disposable Desktop company."""
from browser_quickbooks_batch_680 import ENV, SEED, run_fixture, sync_playwright, expect
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN

EXTRA = """
with directory.connection(req) as db:
    directory.save_link(req,db,record,'suppliers','s1',dict(id='supplierqb',name='Coastal Door Distribution'),'')
record['item_catalog']['account_examples']=[dict(income='Sales',expense='Purchase Costs',count=5)]
connector._store(connector._path(req),record)
"""


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport=dict(width=1280,height=900))
        api=ctx.request
        for path,data in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+'/auth/'+path,data=data).ok
        page=ctx.new_page()
        errors=[]
        page.on('pageerror',lambda exc: errors.append(str(exc)))
        page.set_default_timeout(9000)
        page.goto(base+'/ui')
        page.locator('#navQuickBooks').click()
        page.locator('#qbhSyncRecords').click()
        expect(page.locator('#qbhNewRecord')).to_be_visible()
        page.locator('[data-qbh-tab=purchase-orders]').click()
        card=page.locator('#qbhPORows article').first
        card.get_by_text('Review for QuickBooks',exact=True).click()
        expect(card.get_by_text('Create item in QuickBooks',exact=True)).to_have_count(2)
        for index in range(2):
            card.get_by_text('Create item in QuickBooks',exact=True).first.click()
            form=card.locator('.qbd-edit').nth(index)
            expect(form.get_by_label('QuickBooks item type')).to_have_value('non_inventory')
            expect(form.get_by_label('Sales income account')).to_have_value('Sales')
            expect(form.get_by_label('Purchase expense account')).to_have_value('Purchase Costs')
            expect(form.get_by_label('Inventory asset account')).to_be_hidden()
        page.set_viewport_size(dict(width=390,height=844))
        assert card.evaluate('n=>n.scrollWidth<=n.clientWidth+1')
        card.get_by_text('Create 2 items & queue purchase order',exact=True).click()
        expect(card).to_contain_text('Waiting for 2 items')
        expect(card).to_contain_text('Test-A, Test-B')
        page.set_viewport_size(dict(width=1280,height=900))
        page.reload()
        page.locator('#navQuickBooks').click()
        page.locator('[data-qbh-tab=purchase-orders]').click()
        expect(card).to_contain_text('Waiting for 2 items')
        page.locator('[data-qbh-tab=invoices]').click()
        invoice=page.locator('#qbhInvoiceRows article').filter(has_text='JS00681')
        page.once('dialog',lambda dialog:dialog.accept())
        invoice.locator('.qbh-prepare').click()
        invoice.get_by_role('button',name='Match customer',exact=True).click()
        expect(invoice.get_by_label('New QuickBooks customer name')).to_have_value('Other QA Company')
        invoice.get_by_text('Create customer in QuickBooks',exact=True).click()
        expect(invoice).to_contain_text('Customer saved in Doorks · Waiting for Web Connector')
        assert not errors,errors
        browser.close()


if __name__=='__main__':
    data=SEED.replace("dict(item='Trip Charge',rate=50,quantity=1)","dict(item='Test-A',rate=20,quantity=1),dict(item='Test-B',rate=30,quantity=1)")
    run_fixture(ENV+SERVER.replace('uvicorn.run',data+EXTRA+'\nuvicorn.run'),check)
