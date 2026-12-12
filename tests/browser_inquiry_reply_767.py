"""Review a forwarded status inquiry and the side-panel queue in a local staff session."""
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import SERVER, CENTER_PIN, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1380,'height':900})
        api=ctx.request
        for path,data in [('/auth/login',{'username':'documentqa','password':TEST_PASSWORD}),('/auth/login-pin',{'pin':TEST_PIN}),
                          ('/pds-moses-center/unlock',{'pin':CENTER_PIN})]:
            assert api.post(base+path,data=data).ok
        case={'sender':'desk@example.test','subject':'Ballroom door work','body':'Were the ballroom doors completed?'}
        assert api.post(base+'/pds-moses-center/cases',data=case).ok
        page=ctx.new_page()
        page.goto(base+'/ui')
        page.locator('#navReceptionist').click()
        page.get_by_role('button',name='Quick reply').click()
        assert 'dispatch' in page.get_by_label('Reply',exact=True).input_value()
        assert 'AI assistant' not in page.get_by_label('Reply',exact=True).input_value()
        expect(page.get_by_role('button',name='Approve and send')).to_be_disabled()
        page.get_by_role('button',name='Save for approval').click()
        expect(page.get_by_role('button',name='Approve and send')).to_be_enabled()
        page.reload()
        page.locator('#navEstimateInvoice').click()
        page.locator('.second-handle').click()
        panel=page.locator('.second-screen')
        open_work=panel.get_by_role('button',name='Open Work',exact=True)
        if not open_work.is_visible():panel.get_by_role('button',name='Menu',exact=True).click()
        open_work.click()
        frame=page.frame_locator('#pdsSecondFrame')
        expect(frame.get_by_label('Search open work')).to_be_visible()
        expect(frame.get_by_label('Work type')).to_be_visible()
        assert not frame.locator('.cal-grid').is_visible()
        print('Quick reply, save for approval, explicit send gate and embedded Open Work verified.')
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER,check)
