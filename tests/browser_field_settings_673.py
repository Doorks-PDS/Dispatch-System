"""Check the employee rankings and reopen a van's service panel using local data."""
from playwright.sync_api import sync_playwright
from browser_document_flags_668 import SERVER
from browser_moses_office_662 import run_fixture

SERVER = SERVER.replace('uvicorn.run', "s.employees_store.create({'name':'Fleet Tester','role':'tech'})\nuvicorn.run")


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        ctx = browser.new_context()
        assert ctx.request.post(base+'/auth/login',data=dict(username='officeqa',password='localtest-only-662')).ok
        assert ctx.request.post(base+'/auth/login-pin',data={'pin':'8341'}).ok
        p=ctx.new_page()
        p.set_default_timeout(8000)
        p.goto(base+'/ui')
        p.get_by_role('button',name='Accounting Hub',exact=False).first.click()
        p.get_by_label('Office PIN').fill('9660')
        p.get_by_role('button',name='Unlock',exact=True).click()
        p.get_by_text('Employees',exact=True).filter(visible=True).last.click()
        p.get_by_role('button',name='Technician rankings').click()
        p.get_by_role('button', name='Fleet Tester',exact=True).click()
        p.get_by_label('Overall experience').select_option('8')
        p.get_by_label('Troubleshooting').select_option('9')
        p.get_by_role('button',name='Save skills').click()
        p.get_by_text('Skill profile saved.').wait_for()
        p.get_by_role('button',name='Close',exact=True).last.click()
        p.get_by_role('button',name='Fleet Tester',exact=True).click()
        assert p.get_by_label('Overall experience').input_value()=='8'
        p.goto(base+'/ui')
        p.get_by_role('button',name='Fleet Hub',exact=False).first.click()
        p.get_by_label('Select technician or lead').select_option(label='Fleet Tester')
        p.get_by_role('button', name='Create / Enable Van').click()
        for _ in range(2):
            p.get_by_role('button',name='Vehicle Info',exact=False).first.click()
            p.get_by_text('Service, Incident & Maintenance History',exact=True).wait_for()
            p.locator('.drawer-close').last.click()
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER,check)
