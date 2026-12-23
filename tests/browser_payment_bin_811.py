"""Accounts Receivable with real local drawers and synthetic Desktop sync data."""
from browser_receivable_tickets_687 import ENV, FIXTURE_SERVER, SEED, EXTRA, RECORDS, run_fixture, sync_playwright, expect

BATCH = """
from app.services import pds_native_receivables as ar
from datetime import timedelta
now=datetime.now(ar.PACIFIC).date()
start=now.replace(day=1)
prior=start-timedelta(days=1)
def invoice(key,number,balance,customer,*payments):
    row=dict(txn=key,qb_number=number,customer=customer,invoice_date=str(prior),due=str(now),
             total='100.00',balance=balance,tax='0.00',jobsite='Fixture Street',po_number='Order-'+key,
             payments=[dict(date=str(d),amount=value) for d,value in payments])
    return row
ar.store_page(ar.location(req),scope,'batch1',1,[
    invoice('txn687',ref['quickbooks_number'],'0','Fixture Properties',(start,'75'),(prior,'25')),
    invoice('full','X11','0','Paid East',(start,'45'),(now,'55')),
    invoice('partial','X11','70','Partial West',(now,'30')),
    invoice('credit','X12','0','Settled by credit'),
    invoice('previous-month','X13','0','Prior month',(prior,'100')),
    invoice('open','X14','100','Office review')
],0)
"""


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':390,'height':844},timezone_id='America/Los_Angeles')
        for path,data in [('login',dict(username='officeqa',password='localtest-only-662')),('login-pin',dict(pin='8341'))]:
            assert ctx.request.post(base+'/auth/'+path,data=data).ok
        page=ctx.new_page()
        errors=[]
        page.on('pageerror',lambda err:errors.append(str(err)))
        page.set_default_timeout(9000)
        page.goto(base+'/ui')
        page.locator('#navAccounting').evaluate('e=>e.click()')
        page.get_by_label('Office PIN').fill('1234')
        page.get_by_role('button',name='Unlock',exact=True).click()
        page.get_by_role('button',name='Accounts Receivable',exact=False).last.click()
        main=page.locator('#acct_content .qbh-invoices:visible').first
        drawer=page.locator('.drawer').last
        def close():
            drawer.locator('.drawer-close').click()
        def payment(label):
            page.get_by_role('button',name=label,exact=True).click()
            expect(drawer.get_by_role('searchbox')).to_be_visible()
        expect(main).to_contain_text('Partial West')
        expect(main).to_contain_text('Office review')
        for name in ['JS00680','Paid East','Settled by credit','Prior month']:
            expect(main).not_to_contain_text(name)
        payment('Monthly payments received · $205.00')
        expect(drawer.locator('article:visible')).to_have_count(3)
        expect(drawer).not_to_contain_text('Prior month')
        expect(drawer.locator('article').filter(has_text='JS00680')).to_contain_text('Payment received$75.00')
        fully=drawer.locator('article').filter(has_text='Paid East')
        expect(fully).to_contain_text('Payment received$100.00')
        expect(fully).to_contain_text('$45.00')
        expect(fully).to_contain_text('$55.00')
        expect(fully).to_contain_text('StatusPaid')
        if screenshots:
            page.screenshot(path=str(screenshots/'payments-390.png'))
        search=drawer.get_by_role('searchbox')
        search.fill('Order-partial')
        expect(fully).to_be_hidden()
        expect(drawer.locator('article:visible')).to_have_count(1)
        expect(drawer.locator('article:visible')).to_contain_text('Balance due$70.00')
        search.fill('X12')
        expect(drawer.locator('article:visible')).to_contain_text('Settled by credit')
        expect(drawer.locator('article:visible')).not_to_contain_text('Payment received')
        drawer.locator('article:visible').get_by_role('button',name='Details & history').click()
        expect(drawer).to_contain_text('No balance due')
        expect(drawer.get_by_role('button',name='Mark paid in Doorks')).to_have_count(0)
        close()
        close()
        page.set_viewport_size({'width':1280,'height':844})
        page.get_by_role('button',name='All time',exact=True).click()
        payment('All-time payments received · $330.00')
        expect(drawer.locator('article:visible')).to_have_count(4)
        expect(drawer.locator('article').filter(has_text='JS00680')).to_contain_text('Payment received$100.00')
        expect(drawer.locator('article').filter(has_text='Prior month')).to_be_visible()
        close()
        main.locator('article').filter(has_text='Office review').get_by_role('button',name='Details & history').click()
        page.once('dialog',lambda dialog:dialog.accept())
        drawer.get_by_role('button',name='Mark paid in Doorks').click()
        expect(drawer).to_contain_text('awaiting Desktop confirmation')
        close()
        expect(main).not_to_contain_text('Office review')
        payment('All-time payments received · $330.00')
        drawer.get_by_role('searchbox').fill('Office review')
        drawer.locator('article:visible').get_by_role('button',name='Details & history').click()
        page.once('dialog',lambda dialog:dialog.accept())
        drawer.get_by_role('button',name='Reopen tracker invoice').click()
        expect(drawer).to_contain_text('Invoice reopened.')
        close()
        expect(drawer.get_by_role('searchbox')).to_have_value('Office review')
        expect(drawer).to_contain_text('No matching invoices.')
        expect(drawer).not_to_contain_text('Office marked paid')
        close()
        expect(main).to_contain_text('Office review')
        assert not errors,errors
        print('Desktop and phone A/R verified for current and prior receipts, credits, partials and office reopen.')
        browser.close()


if __name__=='__main__':
    run_fixture(ENV+"os.environ['DOORKS_ACCOUNTING_PIN']='1234'\n"+FIXTURE_SERVER.replace(
        'uvicorn.run',SEED+EXTRA+RECORDS+BATCH+'\nuvicorn.run'),check)
