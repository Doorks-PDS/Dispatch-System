"""Verify desktop side navigation preserves a partially edited invoice."""
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN, open_blank_document
from browser_moses_office_662 import run_fixture


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        ctx = browser.new_context(viewport={'width':1280, 'height':900})
        for route, payload in [('login', {'username':'documentqa','password':TEST_PASSWORD}), ('login-pin', {'pin':TEST_PIN})]:
            assert ctx.request.post(base+'/auth/'+route, data=payload).ok
        page = ctx.new_page()
        page.goto(base+'/ui')
        page.locator('#navEstimateInvoice').evaluate('b=>b.click()')
        page.locator('.second-handle').click()
        pane = page.locator('.second-screen')
        pane.get_by_role('button',name='Menu',exact=True).click()
        expect(pane.get_by_role('button',name='Job Flow',exact=True)).to_be_visible()
        assert pane.bounding_box()['width'] <= 320
        pane.get_by_role('button',name='Collapse',exact=True).click()
        open_blank_document(page,'invoice')
        frame = page.frame_locator('#pdsSecondFrame')
        expect(frame.locator('#workspaceTitle')).to_have_text('All Jobs',timeout=20000)
        body = page.locator('.overlay textarea').filter(visible=True).first
        body.fill('Unsaved invoice example')
        pane = page.locator('.second-screen')
        pane.get_by_role('button',name='Menu',exact=True).click()
        pane.get_by_role('button',name='Job Flow',exact=True).click()
        expect(frame.locator('#workspaceTitle')).to_have_text('Job Flow')
        pane.get_by_role('button',name='Collapse',exact=True).click()
        expect(body).to_have_value('Unsaved invoice example')
        page.locator('.second-handle').click()
        expect(frame.locator('#workspaceTitle')).to_have_text('Job Flow')
        page.set_viewport_size({'width':390,'height':844})
        expect(pane).to_be_hidden()
        expect(page.locator('.second-handle')).to_be_hidden()
        page.locator('#doc_cancel').click()
        dialog=page.get_by_role('dialog')
        dialog.get_by_role('button',name='Keep editing').click()
        expect(body).to_have_value('Unsaved invoice example')
        page.locator('#doc_cancel').click()
        dialog.get_by_role('button',name='Save draft').click()
        expect(body).to_have_count(0)
        page.set_viewport_size({'width':1280,'height':900})
        page.once('dialog',lambda d:d.accept())
        page.locator('#doc_new_button').click()
        expect(page.locator('#doc_work')).to_have_value('Unsaved invoice example')
        assert not ctx.request.get(base+'/documents?type=invoice').json()['items']
        browser.close()


if __name__ == '__main__':
    run_fixture(SERVER.replace("name='Document QA'","name='Jason Brewster'"), check)
