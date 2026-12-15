"""Edit real PDS/SDC navigation, restore it, and verify office permissions."""
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1380,'height':860})
        def login(context,username):
            for url,payload in [('login',dict(username=username,password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
                assert context.request.post(base+'/auth/'+url,data=payload).ok
        login(ctx,'documentqa')
        page=ctx.new_page()
        page.set_default_timeout(9000)
        for platform,side,group in [('pds','#pdsSidebar','Field Flow'),('sdc','#doorksBusinessSidebar','Business Development')]:
            assert ctx.request.post(base+'/platforms/switch',data={'platform':platform}).ok
            page.goto(base+'/ui')
            sidebar=page.locator(side)
            if platform=='sdc':
                office=page.locator('#sdcOfficeNav')
                expect(office.get_by_role('button').nth(0)).to_have_text('Atlas Center')
                expect(office.get_by_role('button').nth(1)).to_have_text('Business Hub')
                sidebar.get_by_role('button',name='Sales & Inquiry Report').click()
                expect(page.frame_locator('iframe[title]').get_by_role('button',name='Atlas',exact=True)).to_be_visible()
                expect(sidebar.get_by_text('Atlas Software Inquiries',exact=True)).to_have_count(0)
            sidebar.get_by_role('button',name='Platform Editor',exact=True).click()
            editor=page.get_by_role('dialog',name='Platform Editor')
            editor.get_by_label('Workspace section').select_option('Workspace navigation')
            editor.get_by_label('Label for '+group).fill('Field operations')
            editor.get_by_role('button',name='Move '+group+' up').click()
            editor.get_by_role('button',name='Move '+group+' up').click()
            editor.get_by_role('button',name='Publish layout').click()
            expect(editor.get_by_role('status')).to_contain_text('published')
            editor.get_by_role('button',name='Close',exact=True).click()
            page.reload()
            header=sidebar.locator(':scope > section.panel > .panel-hd').first
            expect(header).to_have_text('Field operations')
            sidebar.get_by_role('button',name='Platform Editor',exact=True).click()
            editor.get_by_text('Version history & restore').click()
            editor.get_by_label('Revision to restore').select_option('0')
            editor.get_by_role('button',name='Restore selected version').click()
            expect(editor.get_by_role('status')).to_contain_text('Restored')
            editor.get_by_role('button',name='Close',exact=True).click()
            expect(header).to_contain_text('Job Flow')
        office=browser.new_context()
        login(office,'officeviewer')
        assert office.request.get(base+'/pds-moses-center/cases').status==403
        viewer=office.new_page();viewer.goto(base+'/ui')
        expect(viewer.locator('#navReceptionist')).to_be_hidden()
        expect(viewer.locator('#pdsPlatformEditor')).to_be_hidden()
        print('Published, reloaded and restored both workspace menus. Embedded sales report and office restrictions passed.')
        browser.close()


if __name__=='__main__':
    seed=f"s.users_store.create_user(username='officeviewer',name='Office user',role='office',email='office@example.test',active=True,password={TEST_PASSWORD!r},pin={TEST_PIN!r})\n"
    run_fixture(SERVER.replace('uvicorn.run',seed+'uvicorn.run'),check)
