"""Walk from the real SDC office menu through Atlas and back to the accounting source."""
from playwright.sync_api import expect, sync_playwright
from browser_moses_office_662 import run_fixture
from browser_office_review_765 import SERVER, TEST_PASSWORD, TEST_PIN

seed="""
from app.routers import pds_moses_center as center
from app.services import sdc_mail_intake as inbox
from types import SimpleNamespace
os.environ.update(PDS_INBOUND_MOSES='moses@demo.resend.app',SDC_ATLAS_FROM='atlas@example.test',RESEND_API_KEY='unused',PDS_INBOUND_WEBHOOK_SECRET='fixture')
req=SimpleNamespace(app=app)
inbox.ingest(req,'card-payment',center.Input(subject='We processed your payment',sender='American Express <alerts@example.test>',body='Get Outlook for iOS\\n___________\\nThanks for your payment processed on Dec 14, 2026.\\n[cid:footer]'),[],[])
inbox.ingest(req,'source-bill',center.Input(subject='Workshop supplier invoice',sender='Wood Co <shop@example.test>',body='Vendor: Wood Co\\nInvoice # WO-32\\nInvoice date: 12/02/2026\\nInvoice total: $91.20'),[],[])
inbox.ingest(req,'source-expense',center.Input(subject='Paint shop receipt',sender='Shop <pay@example.test>',body='Merchant: Paint Shop\\nTransaction date: 2026-12-03\\nYour receipt # P-42\\nTotal paid: $27.88'),[],[])
inbox.ingest(req,'forwarded-expense',center.Input(subject='Second copy',sender='Shop <pay@example.test>',body='Merchant: Paint Shop\\nTransaction date: 2026-12-03\\nYour receipt # P-42\\nTotal paid: $27.88'),[],[])
"""
server=SERVER.replace('uvicorn.run(',seed+'\nuvicorn.run(')


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1240,'height':850})
        api=ctx.request
        for path,data in [('/auth/login',dict(username='documentqa',password=TEST_PASSWORD)),('/auth/login-pin',dict(pin=TEST_PIN)),('/platforms/switch',dict(platform='sdc'))]:
            assert api.post(base+path,data=data).ok
        p=ctx.new_page();p.set_default_timeout(8000);p.goto(base+'/ui')
        p.locator('#sdcOfficeNav').get_by_role('button',name='Atlas Center',exact=True).click()
        hub=p.get_by_role('dialog',name='Atlas Center',exact=True)
        expect(hub.get_by_text('atlas@demo.resend.app')).to_be_visible()
        notice=hub.get_by_role('article').filter(has_text='We processed your payment')
        notice.get_by_role('button',name='Review notice',exact=True).click()
        detail=p.get_by_role('dialog',name='Atlas ticket',exact=True)
        expect(detail.locator('.atlas-mail-preview')).to_have_text('Thanks for your payment processed on Dec 14, 2026.')
        expect(detail.get_by_text('This confirms a card payment.',exact=False)).to_be_visible()
        expect(detail.get_by_label('Amount',exact=True)).to_have_count(0)
        expect(detail.get_by_text('Reply by email')).to_have_count(0)
        detail.get_by_text('Original email and attachments').click()
        expect(detail.locator('pre')).to_contain_text('Get Outlook for iOS')
        detail.get_by_role('button',name='Move to Reviewed').click()
        expect(notice).to_have_count(0)
        hub.get_by_role('article').filter(has_text='Workshop supplier invoice').get_by_role('button',name='Review supplier bill').click()
        detail=p.get_by_role('dialog',name='Atlas ticket',exact=True)
        expect(detail.get_by_label('Amount',exact=True)).to_have_value('91.20')
        detail.get_by_label('Review notes').fill('Workshop order')
        detail.get_by_role('button',name='Save draft').click()
        expect(detail.get_by_text('Draft saved.')).to_be_visible()
        detail.get_by_role('button',name='File open supplier bill').click()
        expect(detail.get_by_text('Filed in SDC Accounting.')).to_be_visible()
        detail.get_by_role('button',name='Close',exact=True).click()
        hub.get_by_role('article').filter(has_text='Paint shop receipt').get_by_role('button',name='Review expense').click()
        detail.get_by_role('button',name='File paid expense').click()
        expect(detail.get_by_role('status')).to_contain_text('Confirm')
        detail.get_by_label('I verified this expense was paid.').check()
        detail.get_by_role('button',name='File paid expense').click()
        expect(detail.get_by_text('Filed in SDC Accounting.')).to_be_visible()
        detail.get_by_text('Reply by email').click();detail.get_by_label('Reply',exact=True).fill('Thank you, we have your receipt.')
        detail.get_by_role('button',name='Save reply draft').click()
        expect(detail.get_by_role('button',name='Approve and send')).to_be_enabled()
        p.set_viewport_size({'width':390,'height':830})
        assert detail.evaluate('e=>e.scrollWidth<=e.clientWidth+1')
        assert detail.get_by_label('Amount',exact=True).evaluate('e=>parseFloat(getComputedStyle(e).fontSize)>=16')
        detail.get_by_role('button',name='Close',exact=True).click()
        duplicate=hub.get_by_role('article').filter(has_text='Second copy')
        expect(duplicate).to_contain_text('same merchant, amount and receipt number')
        duplicate.get_by_role('button',name='Compare expense').click()
        detail.get_by_role('button',name='Use this existing expense').click()
        expect(detail.get_by_role('status')).to_contain_text('Linked to the existing expense')
        assert len(api.get(base+'/accounting-ledger/sdc/bills').json()['items'])==1
        assert len(api.get(base+'/sdc/accounting/spending?period=all').json()['items'])==1
        print('SDC navigation, bill filing, paid receipt filing, draft reply, accounting records and mobile width passed.')
        browser.close()


if __name__=='__main__':
    run_fixture(server,check)
