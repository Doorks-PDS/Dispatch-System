"""Exercise an estimating visit and an office registration follow-up in a local workspace."""
import re
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import SERVER, CENTER_PIN, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1440,'height':720})
        api=ctx.request
        for path,body in [('/auth/login',dict(username='documentqa',password=TEST_PASSWORD)),
                          ('/auth/login-pin',dict(pin=TEST_PIN)),('/pds-moses-center/unlock',dict(pin=CENTER_PIN))]:
            assert api.post(base+path,data=body).ok
        case='/pds-moses-center/cases'
        registration=dict(subject='Fw: Vendor registration',sender='office@example.test',body=(
            'From: Service desk <reg@example.test>\nSent: Tuesday, 15 December 2026 10:00:00\n'
            'Subject: Vendor registration\n\nExample Center has notified the commission of its intent to conduct business. '
            'Please return the registration application and business license within 30 days of this email.'))
        mixed=dict(subject='Vendor partnership',sender='operations@example.test',body=(
            'I am writing on behalf of Harbor Foundation. We need to repair a door. Please arrange an on-site assessment. '
            'We require NET 30 payment terms and a copy of your W-9 form.'))
        for row in [registration,mixed]:
            assert api.post(base+case,data=row).ok
        page=ctx.new_page();page.goto(base+'/ui');page.locator('#navReceptionist').click()
        page.locator('.moses-intake .moses-case').filter(has_text=registration['subject']).click()
        expect(page.get_by_text('2027-01-14',exact=True)).to_be_visible()
        with page.expect_response(lambda r:r.url.endswith(case) and r.request.method=='GET') as refreshed, \
             page.expect_response(lambda r:r.url.endswith('/paperwork') and r.request.method=='POST') as update:
            page.get_by_label('Business license',exact=True).check()
        assert update.value.ok,update.value.text()
        assert refreshed.value.ok,refreshed.value.text()
        expect(page.get_by_label('Business license',exact=True)).to_be_checked()
        page.get_by_role('button',name='Set calendar follow-up').click()
        dialog=page.get_by_role('dialog',name='New task')
        expect(dialog.get_by_label('Date (optional)',exact=True)).to_have_value('2027-01-14')
        dialog.get_by_role('button',name='Save task').click()
        expect(page.get_by_role('button',name='Edit calendar follow-up')).to_be_visible()
        assert len(api.get(base+'/pds-scheduling/paperwork/tasks').json()['items'])==1
        page.reload();page.locator('#navReceptionist').click()
        page.locator('.moses-intake .moses-case').filter(has_text=registration['subject']).click()
        expect(page.get_by_label('Business license',exact=True)).to_be_checked()
        page.get_by_role('button',name='Close Review email').click()
        page.locator('.moses-intake .moses-case').filter(has_text=mixed['subject']).click()
        expect(page.get_by_label('Confirm NET 30 terms')).to_be_visible()
        page.locator('.drawer').last.get_by_role('button',name=re.compile('^(?:Quick|Draft) reply$')).click()
        expect(page.get_by_label('Reply',exact=True)).to_have_value(re.compile('on-site assessment'))
        sidebar=page.locator('#pdsSidebar')
        bounds=sidebar.bounding_box()
        assert bounds['y']>=0 and bounds['y']+bounds['height']>690,bounds
        if screenshots:page.screenshot(path=str(screenshots/'vendor-quick-reply.png'))
        browser.close()
        print('Passed registration, due date, checklist persistence, one calendar task and mixed-request reply.')


if __name__=='__main__':
    run_fixture(SERVER,check)
