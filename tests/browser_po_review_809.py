"""Find an order without its number, prevent an invalid link and verify the receipt."""
from browser_office_review_765 import SERVER as BASE, ACCOUNT_PIN, TEST_PASSWORD, TEST_PIN, run_fixture
from playwright.sync_api import expect, sync_playwright

ORDERS="""
rows=[dict(id='test-'+str(i),po_number='PO-'+str(100+i),vendor='Sample Supply',customer='Campus',work_order='0102-'+str(i),
           date='2026-12-14',ship_to=str(12+i)+' Sample Road',status='Ordered',
           line_items=json.dumps([dict(item='A'+str(i),quantity=1,description='Operator closer')])) for i in range(12)]
rows[4].update(description='North gate',line_items=json.dumps([dict(item='L-13',quantity=2,description='Outside lever')]))
rows[6].update(status='Cancelled')
(orders/'records.json').write_text(json.dumps(rows))
"""
SERVER=BASE.replace('uvicorn.run(',ORDERS+'\nuvicorn.run(')


def check(base,chrome,shots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':390,'height':844})
        api=ctx.request
        for path,body in [('/auth/login',dict(username='documentqa',password=TEST_PASSWORD)),
                          ('/auth/login-pin',dict(pin=TEST_PIN)),('/accounting/unlock',dict(pin=ACCOUNT_PIN))]:
            assert api.post(base+path,data=body).ok
        api.post(base+'/pds-moses-center/morning-review')
        root=base+'/pds-moses-center/cases'
        def add(title,body):
            result=api.post(root,data=dict(sender='Example <shipping@example.test>',subject=title,body=body))
            assert result.ok,result.text()
            return result.json()['id']
        ident=add('Shipping confirmation','The north gate levers have shipped.\nTracking number: SAMPLE500200')
        page=ctx.new_page()
        page.set_default_timeout(12000)
        errors=[]
        page.on('pageerror',lambda exc:errors.append(str(exc)))
        page.goto(base+'/ui')
        page.locator('#navReceptionist').evaluate('e=>e.click()')
        page.locator('.moses-inquiry-ticket').filter(has_text='Shipping confirmation').get_by_role('button',name='Review tracking').click()
        drawer=page.locator('.drawer').filter(has=page.get_by_role('button',name='Approve PO link',exact=True)).last
        expect(drawer).to_be_visible()
        expect(drawer).to_contain_text('Shipping confirmation')
        expect(drawer).to_contain_text('shipping@example.test')
        expect(drawer).to_contain_text('north gate levers')
        expect(drawer).to_contain_text('SAMPLE500200')
        approve=drawer.get_by_role('button',name='Approve PO link',exact=True)
        expect(approve).to_be_disabled()
        expect(drawer.locator('.moses-order-choice').first).to_contain_text('North gate')
        search=drawer.get_by_role('searchbox',name='Search purchase orders')
        candidate=drawer.locator('.moses-order-choice').filter(has_text='PO-104')
        for word in ('L13','0102-4','Outside lever','16 Sample','Campus 104','Sample Supply 16'):
            search.fill(word)
            expect(candidate).to_be_visible()
        expect(candidate).to_contain_text('Outside lever')
        expect(candidate).to_contain_text('Campus')
        expect(candidate).to_contain_text('16 Sample Road')
        candidate.click()
        expect(approve).to_be_enabled()
        search.fill('Impossible Site')
        expect(drawer).to_contain_text('No PO matches')
        expect(approve).to_be_disabled()
        search.fill('PO-106')
        expect(drawer.locator('.moses-order-choice').filter(has_text='PO-106')).to_be_disabled()
        search.fill('North Gate')
        candidate.click()
        assert drawer.evaluate('e=>e.scrollWidth<=e.clientWidth+1')
        if shots: drawer.screenshot(path=str(shots/'purchase-review-phone.png'))
        # A failed save must preserve the source and the current selection for review.
        page.route('**/cases/*/tracking',lambda route:route.fulfill(status=409,json=dict(detail='Review latest shipment.')),times=1)
        approve.click()
        expect(drawer).to_contain_text('Review latest shipment.')
        expect(drawer).to_contain_text('north gate levers')
        expect(candidate).to_have_attribute('aria-pressed','true')
        expect(approve).to_be_enabled()
        approve.click()
        expect(page.locator('.drawer').last.locator('.moses-link-receipt')).to_contain_text('PO-104')
        saved=next(row for row in api.get(root).json()['items'] if row['id']==ident)
        assert saved['order_id']=='test-4' and saved['state']=='Approved'
        page.set_viewport_size({'width':1360,'height':850})
        add('Supplier invoice','Invoice # T-0044\nBill total: $75.00\nSupplier invoice for the north gate.')
        page.goto(base+'/ui')
        page.locator('.pds-office-month>.pds-calendar-rail').get_by_role('button',name='Moses Center',exact=True).click()
        mail=page.locator('.pds-calendar-rail .day-mail')
        mail.get_by_role('button',name='Supplier bill',exact=False).click()
        page.locator('.drawer').last.get_by_role('button',name='Review bill & PO',exact=True).click()
        bill=page.locator('.drawer').filter(has=page.get_by_role('button',name='Approve and record bill')).last
        expect(bill).to_contain_text('north gate')
        bill.get_by_role('searchbox',name='Search purchase orders').fill('Outside lever')
        expect(bill.locator('.moses-order-choice')).to_have_count(1)
        record=bill.get_by_role('button',name='Approve and record bill')
        expect(record).to_be_disabled()
        bill.locator('.moses-order-choice').click()
        expect(record).to_be_enabled()
        # A new office with no imported POs should never present just an empty number field.
        page.route('**/pds-purchase-orders?payables=true&case_link=true',lambda route:route.fulfill(json=dict(items=[])))
        page.locator('.drawer').last.locator('.drawer-close').click()
        page.locator('.drawer').last.get_by_role('button',name='Review bill & PO',exact=True).click()
        expect(bill).to_contain_text('No POs are available.')
        expect(bill).to_contain_text('north gate')
        expect(record).to_be_disabled()
        assert not errors,errors
        browser.close()
        print('Mobile shipping review, safe selection, saved link and calendar bill lookup passed.')


if __name__=='__main__':
    run_fixture(SERVER,check)
