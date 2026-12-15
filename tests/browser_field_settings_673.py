"""Check the employee rankings and reopen a van's service panel using local data."""
from playwright.sync_api import sync_playwright
from browser_document_flags_668 import ACCOUNTING_PIN, SERVER
from browser_moses_office_662 import run_fixture

SERVER = SERVER.replace('uvicorn.run', "s.employees_store.create({'name':'Fleet Tester','role':'tech'})\ns.users_store.create_user(username='fieldvan',name='Van Driver',role='tech',password='local-fixture-driver',pin='8123',active=True,email='van@example.test')\ns.employees_store.create({'name':'Van Driver','role':'tech'})\nuvicorn.run")


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        ctx = browser.new_context()
        assert ctx.request.post(base+'/auth/login',data=dict(username='officeqa',password='localtest-only-662')).ok
        assert ctx.request.post(base+'/auth/login-pin',data={'pin':'8341'}).ok
        p=ctx.new_page()
        p.set_default_timeout(8000)
        p.goto(base+'/ui')
        p.get_by_role('button',name='Business Hub',exact=False).first.click()
        p.get_by_role('button',name='Business Settings',exact=False).last.click()
        p.get_by_role('button',name='Employee crew profiles',exact=False).click()
        p.get_by_role('button',name='Technician rankings').click()
        p.get_by_role('button', name='Fleet Tester',exact=True).click()
        p.get_by_label('Overall experience').select_option('8')
        p.get_by_label('Troubleshooting').select_option('9')
        p.get_by_role('button',name='Save skills').click()
        p.get_by_text('Skill profile saved.').wait_for()
        p.get_by_role('button',name='Close',exact=True).last.click()
        p.get_by_role('button',name='Fleet Tester',exact=True).click()
        assert p.get_by_label('Overall experience').input_value()=='8'
        p.get_by_text('Version history & restore',exact=True).click()
        p.get_by_role('button',name='Restore selected version').click()
        p.get_by_label('Overall experience').wait_for()
        from playwright.sync_api import expect
        expect(p.get_by_label('Overall experience')).not_to_have_value('8')
        p.goto(base+'/ui')
        def ask(message, action):
            p.goto(base+'/ui')
            p.locator('#workspaceMosesBubble').click()
            p.locator('#mosesChatMessage').fill(message)
            p.get_by_role('button',name='Send message',exact=True).click()
            chat=p.locator('#workspaceMosesPanel')
            expect(chat.locator('.ops-chat-preview').last).to_be_visible()
            chat.get_by_role('button',name=action,exact=True).last.click()
        ask('Set Fleet Tester dispatch priority to first','Review crew profile')
        expect(p.get_by_role('combobox',name='Dispatch priority',exact=True)).to_have_value('first')
        p.get_by_role('button',name='Save skills').click()
        expect(p.get_by_text('Skill profile saved.',exact=True)).to_be_visible()
        ask('Add expense category called Shop towels','Review expense category')
        p.get_by_label('Office PIN').fill(ACCOUNTING_PIN)
        p.get_by_role('button',name='Unlock',exact=True).click()
        expect(p.get_by_label('New category')).to_have_value('Shop towels')
        assert 'Shop towels' not in ctx.request.get(base+'/receipts/categories').json()['items']
        p.get_by_role('button',name='Add category',exact=True).click()
        expect(p.get_by_text('Category available.',exact=True)).to_be_visible()
        assert 'Shop towels' in ctx.request.get(base+'/receipts/categories').json()['items']
        p.goto(base+'/ui')
        p.get_by_role('button',name='Fleet Hub',exact=False).first.click()
        p.get_by_label('Select technician or lead').select_option(label='Van Driver')
        p.get_by_role('button', name='Create / Enable Van').click()
        for _ in range(2):
            p.get_by_role('button',name='Vehicle Info',exact=False).first.click()
            p.get_by_text('Service, Incident & Maintenance History',exact=True).wait_for()
            p.locator('.drawer-close').last.click()
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER,check)
