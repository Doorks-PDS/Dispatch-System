"""Exercise Save and Save & Email with separate local office and administrator sessions."""
from browser_billing_workflow_677 import SERVER, SETUP
from browser_moses_office_662 import run_fixture
from playwright.sync_api import sync_playwright, expect

STAFF = """
s.users_store.create_user(username='officeonly', name='Office Only', role='office',
    email='staff@example.test', password='localtest-only-662', pin='8341', active=True)
"""


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        for username, admin in [('officeqa', True), ('officeonly', False)]:
            ctx = browser.new_context()
            assert ctx.request.post(base+'/auth/login', data=dict(username=username,password='localtest-only-662')).ok
            assert ctx.request.post(base+'/auth/login-pin', data={'pin':'8341'}).ok
            p = ctx.new_page()
            p.set_default_timeout(7000)
            p.on('dialog', lambda dialog:dialog.accept())
            for email in (False, True):
                p.goto(base+'/ui')
                p.get_by_role('button',name='Business Hub',exact=False).first.click()
                p.get_by_text('Generator',exact=True).filter(visible=True).first.click()
                p.locator('#newDocumentKind').select_option('invoice')
                p.locator('#openDocBuilder').click()
                p.locator('#doc_customer').fill('Billing Fixture')
                p.locator('#doc_work').fill('Main entrance inspection.')
                p.locator('#doc_completed_by').select_option(label='Office Tester')
                p.locator('#doc_tax_rate_select').select_option('7.75')
                p.locator('#doc_terms').select_option('Net 30')
                p.locator('#part_lookup').fill('TEST668')
                p.get_by_role('option',name='TEST668',exact=False).click()
                with p.expect_response(lambda r:r.url.endswith('/documents/invoice') and r.request.method=='POST') as saved:
                    p.locator('#doc_save_email' if email else '#doc_generate').click()
                assert saved.value.ok
                if email:
                    dialog=p.get_by_role('dialog',name='Review PDS document email')
                    expect(dialog).to_be_visible()
                    dialog.get_by_role('button',name='Close',exact=True).click()
                prompt=p.get_by_role('button',name='Review QuickBooks matches')
                if admin:
                    expect(prompt).to_be_visible()
                    prompt.click()
                    expect(p.locator('.drawer').last).to_contain_text('Connect QuickBooks Desktop')
                else:
                    expect(prompt).to_have_count(0)
            ctx.close()
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run',SETUP+STAFF+'\nuvicorn.run'),check)
