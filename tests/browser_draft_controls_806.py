"""Local admin review in two real workspaces at desktop and phone widths."""
from playwright.sync_api import expect, sync_playwright
from browser_moses_office_662 import run_fixture
from browser_office_review_765 import SERVER, TEST_PASSWORD, TEST_PIN


def check(base, chrome, _):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        ctx = browser.new_context()
        api = ctx.request
        for path, data in [('login', dict(username='documentqa', password=TEST_PASSWORD)), ('login-pin', dict(pin=TEST_PIN))]:
            assert api.post(base+'/auth/'+path, data=data).ok
        page = ctx.new_page()
        page.set_default_timeout(9000)
        errors = []
        page.on('dialog', lambda d: d.accept())
        page.on('pageerror', lambda e: errors.append(str(e)))
        for p, width in (('pds', 1280), ('sdc', 390)):
            assert api.post(base+'/platforms/switch', data=dict(platform=p)).ok
            if p == 'pds':
                api.post(base+'/pds-moses-center/morning-review')
            page.set_viewport_size(dict(width=width, height=844))
            page.goto(base+'/ui')
            path = base+'/platform-layout/'+p+'/preferences'
            panel = page.locator('#workspaceMosesPanel')
            dlg = page.get_by_role('dialog', name='Draft preferences')

            def ask(message, label='Review draft preferences'):
                if not panel.is_visible():
                    page.locator('#workspaceMosesBubble').click()
                page.locator('#mosesChatMessage').fill(message)
                action = panel.get_by_role('button', name=label, exact=True)
                count = action.count()
                page.get_by_role('button', name='Send message', exact=True).click()
                expect(action).to_have_count(count+1)
                action.last.click()

            ask('Set the draft greeting to Hello')
            expect(dlg.locator('[name=greeting]')).to_have_value('Hello')
            dlg.locator('[name=request_phrase]').select_option('Can you')
            dlg.locator('[name=closing]').select_option('Thanks')
            dlg.locator('[name=ask_availability]').check()
            expect(dlg.locator('p[aria-live]')).to_contain_text('Can you share')
            assert api.get(path).json()['revision'] == 0
            assert dlg.evaluate('d=>d.scrollWidth <= d.clientWidth + 1')
            dlg.get_by_role('button', name='Save preferences').click()
            expect(dlg.get_by_role('status')).to_contain_text('Preferences saved')
            assert api.get(path).json()['values']['closing'] == 'Thanks'
            dlg.get_by_role('button', name='Close').click()

            # Reopen from the chat's general search action after a full reload.
            # This also exercises the workspace switch on a narrow viewport.
            page.goto(base+'/ui')
            ask('Find settings for email greeting' if p == 'pds' else 'Where do I change my email greeting settings?',
                'Find a setting')
            field = page.get_by_role('searchbox', name='Find a setting', exact=True)
            expect(field).to_be_visible()
            expect(field).to_have_value('email greeting')
            results = page.locator('.office-find:visible')
            expect(results.get_by_role('button', name='Reply & scheduling preferences')).to_be_visible()
            expect(results.get_by_role('button', name='Platform Editor')).to_have_count(0)
            field.press('Enter')
            expect(dlg.locator('[name=greeting]')).to_have_value('Hello')
            expect(dlg.locator('[name=closing]')).to_have_value('Thanks')
            expect(dlg.locator('[name=request_phrase]')).to_have_value('Can you')
            expect(dlg.locator('[name=ask_availability]')).to_be_checked()
            dlg.get_by_role('button', name='Close').click()
            field.fill('zzznomatch')
            expect(results.get_by_role('button')).to_have_count(0)
            field.fill('request wording')
            results.get_by_role('button', name='Reply & scheduling preferences').click()
            expect(dlg.locator('p[aria-live]')).to_contain_text('Can you share')
            dlg.get_by_role('button', name='Close').click()
            assert api.get(path).json()['revision'] == 1

            page.goto(base+'/ui')
            ask('Undo draft settings')
            dlg.get_by_role('button', name='Restore selected version').click()
            expect(dlg.locator('[name=greeting]')).to_have_value('auto')
            assert api.get(path).json()['revision'] == 2
            assert not errors, errors
            print(p, 'passed')
        browser.close()


if __name__ == '__main__':
    run_fixture(SERVER, check)
