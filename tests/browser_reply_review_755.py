"""Review a forwarded quote, approve a lead, attach its estimate, stop before sending."""
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import CENTER_PIN, SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        context=browser.new_context()
        api=context.request
        assert api.post(base+'/auth/login',data=dict(username='documentqa',password=TEST_PASSWORD)).ok
        assert api.post(base+'/auth/login-pin',data=dict(pin=TEST_PIN)).ok
        assert api.post(base+'/pds-moses-center/unlock',data={'pin':CENTER_PIN}).ok
        response=api.post(base+'/pds-moses-center/manual',multipart=dict(lane='Reception',
            sender='office@example.test',subject='FW: Glass door quote',
            body='From: Mario Example <mario@example.test>\nCan you quote a new closer for this glass door at 120 Example Avenue suite #100?\nThanks\nMario Example\nExample Properties'))
        assert response.ok
        page=context.new_page()
        page.goto(base+'/ui')
        page.locator('#navReceptionist').evaluate('b=>b.click()')
        page.get_by_role('button',name='FW: Glass door quote',exact=False).click()
        page.locator('.drawer').last.get_by_text('Edit intake details',exact=True).click()
        approve=page.locator('.drawer').last.get_by_role('button',name='Approve routing to Estimates')
        approve.click()
        expect(approve).to_be_hidden()
        expect(page.get_by_label('Reply email')).to_have_value('mario@example.test')
        page.on('dialog',lambda dialog:dialog.accept())
        page.get_by_role('button',name='Approve sales lead').click()
        expect(page.get_by_role('button',name='Reopen',exact=True)).to_be_visible()
        case=api.get(base+'/pds-moses-center/cases').json()['items'][0]
        assert case['state']=='Approved' and case['job_id']
        doc=api.post(base+'/documents/estimate',data=dict(job_id=case['job_id'],customer=case['customer'],address=case['address'],work='Review glass door closer.',items=[dict(description='Test closer',qty=1,rate=100)]))
        assert doc.ok,doc.text()
        name=doc.json()['doc']['filename']
        page.locator('.drawer').last.get_by_role('button',name='Draft reply',exact=True).click()
        expect(page.get_by_label('To',exact=True)).to_have_value('mario@example.test')
        assert set(page.get_by_label('CC',exact=True).input_value().split('; '))=={'documentqa@example.test','reception@prioritydoors.com'}
        page.get_by_label('Saved estimate').select_option(name)
        page.get_by_role('button',name='Save for approval').click()
        expect(page.get_by_text('Attached: '+name,exact=True)).to_be_visible()
        expect(page.get_by_role('button',name='Approve and send')).to_be_enabled()
        assert api.get(base+'/pds-moses-center/cases').json()['items'][0]['my_reply']['status']=='draft'
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER,check)
