"""Review real inbox cards on a disposable company without sending or approving anything."""
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture

SEED = """
from types import SimpleNamespace
from app.routers import pds_moses_center as center
from app.services import pds_qbwc as connector, pds_desktop_directory as directory
import os
os.environ.update(PDS_QUICKBOOKS_EDITION='desktop', PDS_QBWC_PUBLIC_URL='https://fixture.example.test')
req=SimpleNamespace(app=app,state=SimpleNamespace())
record=dict(company='Example',username='fixture',file='fixture.qbw',origin=connector._origin(),verified_at=directory.now())
connector._store(connector._path(req),record)
for i,(title,body) in enumerate([
    ('Re: Invoice #71002', 'Send future invoices to ap@example.test. Our payment terms are Net 45.'),
    ('Shipping confirmation PO #71001', 'Fedex tracking #999000000012.'),
    ('FW: PO #71008 has shipped from Example', 'Delivery Address:\\nWILL CALL\\nCarrier: WILL CALL/PICK UP\\nTracking Information: PERSON.ABC123'),
    ('Re: Invoice #71009', 'Our terms are Net 45. Please update Bill To.\\nBill to:\\nExample Health\\n123 Sample Road\\nSpringfield, CA 99999-1111\\nRegards,\\nTeam'),
    ('Re: Billing address', 'Please send invoices to ap@example.test instead of old@example.test.')
]):
    row=center.Input(sender='customer@example.test',subject=title,body=body)
    mail=dict(mail_to=['inbox@example.test'])
    if i==1:
        # Only show a scheduled Web Connector retry when intake really queued it.
        mail['mail_trust']='office'
    center.store(req,row,'inbound-'+str(i),auto_route=True,mail=mail)
    if i==1:
        from app.services import moses_mail_actions
        moses_mail_actions.process(req,'inbound-'+str(i))
"""


def check(base, chrome, _):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(permissions=['clipboard-read','clipboard-write'])
        for path,data in [('login',{'username':'documentqa','password':TEST_PASSWORD}),('login-pin',{'pin':TEST_PIN})]:
            assert ctx.request.post(base+'/auth/'+path,data=data).ok
        page=ctx.new_page()
        page.set_default_timeout(5000)
        errors=[]
        page.on('pageerror',lambda err: errors.append(str(err)))
        for width in [1280,390]:
            page.set_viewport_size(dict(width=width,height=910))
            page.goto(base+'/ui')
            page.locator('#navReceptionist').evaluate('e=>e.click()')
            cards=page.locator('.moses-inquiry-ticket')
            pending=cards.filter(has_text='71001')
            expect(pending.get_by_text('Review tracking')).to_have_count(0)
            pending.get_by_role('button',name='View status').click()
            drawer=page.locator('.drawer').last
            expect(drawer).to_contain_text('Waiting for QuickBooks PO #71001')
            expect(drawer.get_by_role('button',name='Review tracking')).to_have_count(0)
            drawer.get_by_role('button',name='Check PO sync').click()
            drawer.locator('.drawer-close').click()
            cards.filter(has_text='71002').get_by_role('button',name='Review billing details').click()
            panel=drawer.locator('.moses-order-review')
            expect(panel).to_contain_text('Review invoice email and terms')
            for name,expected in [('Copy invoice email','ap@example.test'),('Copy terms','Net 45')]:
                panel.get_by_role('button',name=name).click()
                expect(panel).to_contain_text('Copied.')
                assert page.evaluate('navigator.clipboard.readText()')==expected
            assert panel.evaluate('el=>el.scrollWidth<=el.clientWidth+1')
            drawer.locator('.drawer-close').click()
            pending=cards.filter(has_text='71008')
            expect(pending).to_contain_text('Will call · Awaiting availability')
            expect(pending).not_to_contain_text('Ready for pickup')
            pending.get_by_role('button',name='View status').click()
            expect(drawer).to_contain_text('Will call · Awaiting availability')
            expect(drawer.get_by_role('button',name='Review tracking')).to_have_count(0)
            drawer.locator('.drawer-close').click()
            cards.filter(has_text='71009').get_by_role('button',name='Review billing details').click()
            expect(panel).to_contain_text('Proposed Bill To')
            panel.get_by_role('button',name='Copy Bill To').click()
            expect(panel).to_contain_text('Copied.')
            assert page.evaluate('navigator.clipboard.readText()')=='Example Health\n123 Sample Road\nSpringfield, CA 99999-1111'
            drawer.locator('.drawer-close').click()
            cards.filter(has_text='Billing address').get_by_role('button',name='Review billing details').click()
            expect(panel).to_contain_text('old or conflicting')
            expect(panel.get_by_role('button',name='Copy invoice email')).to_have_count(0)
            drawer.locator('.drawer-close').click()
        assert not errors,errors
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run',SEED+'\nuvicorn.run'),check)
