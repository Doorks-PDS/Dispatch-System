"""Confirm and cancel roster-only changes on disposable office and crew records."""
from playwright.sync_api import expect, sync_playwright
from browser_moses_office_662 import run_fixture
from browser_office_review_765 import SERVER, TEST_PASSWORD, TEST_PIN

SEED="""
s.employees_store.create(dict(name='Jordan Reed',role='tech',email='crew@example.test'))
s.users_store.create_user(name='Jordan Reed',username='crew-demo',role='tech',active=True,email='crew@example.test',pin=str(__import__('secrets').randbelow(9000)+1000),password=__import__('secrets').token_hex(19))
"""


def check(base, chrome, _):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        ctx = browser.new_context()
        api = ctx.request
        for path, data in [('login', dict(username='documentqa', password=TEST_PASSWORD)), ('login-pin', dict(pin=TEST_PIN))]:
            assert api.post(base+'/auth/'+path, data=data).ok
        page = ctx.new_page()
        page.set_default_timeout(15000)
        errors = []
        page.on('dialog', lambda d: d.accept())
        page.on('pageerror', lambda e: errors.append(str(e)))
        assert api.post(base+'/platforms/switch', data=dict(platform='pds')).ok
        api.post(base+'/pds-moses-center/morning-review')
        page.goto(base+'/ui')
        panel = page.locator('#workspaceMosesPanel')
        dlg = page.get_by_role('dialog', name='Review employee status')

        def verify(active):
            roster = api.get(base+'/employees').json()['items']
            entry=next(item for item in roster if item['name']=='Jordan Reed')
            assert entry['active']==active and entry['login_active'] and entry['role']=='tech'

        def ask(message):
            if not panel.is_visible():
                page.locator('#workspaceMosesBubble').click()
            page.locator('#mosesChatMessage').fill(message)
            action = panel.get_by_role('button', name='Review employee status', exact=True)
            count = action.count()
            page.get_by_role('button', name='Send message', exact=True).click()
            expect(action).to_have_count(count+1)
            action.last.click()
            expect(dlg).to_contain_text('Jordan Reed')
            expect(dlg).to_contain_text('Login access')
            assert dlg.evaluate("el=>el.scrollWidth<=el.clientWidth+1")

        verify(True)
        page.locator("#workspaceMosesBubble").click()
        page.locator("#mosesChatMessage").fill("Mark Jordan inactive")
        page.get_by_role("button",name="Send message",exact=True).click()
        expect(panel).to_contain_text("Use the full employee name")
        ask("Jordan Reed")
        dlg.get_by_role('button',name='Cancel').click()
        expect(dlg).to_have_count(0)
        verify(True)
        for width, active, command in [(1280,False,'Deactivate employee Jordan Reed'),(390,True,'Reactivate employee Jordan Reed')]:
            page.set_viewport_size(dict(width=width,height=844))
            ask(command)
            verify(not active)
            dlg.get_by_role('button',name='Mark active' if active else 'Mark inactive',exact=True).click()
            expect(dlg).to_contain_text('Employee status updated')
            verify(active)
            dlg.get_by_role('button',name='Close').click()
            expect(dlg).to_have_count(0)
        assert not errors,errors
        browser.close()
        print('PDS employee review, cancel, deactivate, reactivate and login preservation passed')


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run(',SEED+'\nuvicorn.run('),check)
