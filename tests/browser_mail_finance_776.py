"""Open the actual Atlas queues, follow an automatic charge, and return it to review."""
from playwright.sync_api import expect, sync_playwright
from browser_moses_office_662 import run_fixture
from network_office_review_773 import TEST_PASSWORD, TEST_PIN, server

SEED = r"""
from app.services import mail_finance
for ending,ref in [('12345','R-111'),('98765','R-222')]:
    note='Merchant: QA Ad Network\nReceipt # '+ref+'\nTransaction date: 2026-12-04\nAd account: QA\nAmount paid: $'+('42.25' if ref=='R-111' else '60.00')+'\nAmerican Express ending in '+ending
    inbox.ingest(req,ref,center.Input(subject='Your receipt '+ref,sender='office@example.test',body=note),[],[],automatic=True)
    mail_finance.process(req,'sdc',ref)
"""


def check(base, chrome, _):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        for width, ref, ending in [(1250, 'R-111', '12345'), (390, 'R-222', '98765')]:
            context = browser.new_context(viewport=dict(width=width, height=850))
            api = context.request
            for path, data in [('/auth/login', dict(username='documentqa', password=TEST_PASSWORD)),
                               ('/auth/login-pin', dict(pin=TEST_PIN)), ('/platforms/switch', dict(platform='sdc'))]:
                assert api.post(base+path, data=data).ok
            page = context.new_page()
            page.set_default_timeout(10000)
            page.goto(base+'/ui')
            page.wait_for_function("document.body.dataset.platform === 'sdc' && !!window.atlasInbox")
            page.evaluate("window.atlasInbox.open()")
            hub = page.get_by_role('dialog', name='Atlas Center', exact=True)
            link = hub.get_by_role('button', name='Your receipt '+ref)
            expect(link).to_have_count(0)
            hub.locator('.atlas-type-filters summary').click()
            hub.locator('.atlas-queues').get_by_role('button', name='Expense receipt').click()
            link.click()
            case = page.get_by_role('dialog', name='Atlas ticket')
            expect(case.locator('.atlas-finance-summary')).to_contain_text('American Express ••'+ending)
            expect(case).to_contain_text('2026-12-04')
            expect(case.get_by_role('button', name='Review suggested reply')).to_be_visible()
            assert case.evaluate('el => el.scrollWidth <= el.clientWidth+1')
            page.once('dialog', lambda dialog: dialog.accept())
            case.get_by_role('button', name='Revoke filing').click()
            expect(case).to_contain_text('Returned to review')
            case.locator('summary', has_text='Original email').click()
            expect(case.locator('pre')).to_contain_text(ref)
            case.get_by_role('button', name='Close').click()
            hub.get_by_role('button', name='Needs review').click()
            expect(link).to_be_visible()
            context.close()
        browser.close()
        print('Desktop and mobile verified filing, masked card, original, draft reply controls, review queue and retraction.')


if __name__ == '__main__':
    run_fixture(server.replace('uvicorn.run(', SEED+'\nuvicorn.run('), check)
