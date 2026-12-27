"""Use isolated mail transports to test a lost save and edits before final approval."""
from playwright.sync_api import expect, sync_playwright
from browser_mail_health_813 import SEED, SERVER, TEST_PASSWORD, TEST_PIN, run_fixture


def check(base, chrome, shots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        ctx = browser.new_context(viewport={'width': 1280, 'height': 900})
        api = ctx.request
        for path, data in [('/auth/login', dict(username='documentqa',password=TEST_PASSWORD)),
                           ('/auth/login-pin', dict(pin=TEST_PIN))]:
            assert api.post(base+path, data=data).ok
        assert api.post(base+'/pds-moses-center/cases', data=dict(
            sender='desk@example.test', subject='Entry doors', body='Are the repairs completed?')).ok
        p = ctx.new_page()
        errors = []
        writes = []
        p.on('pageerror', lambda err: errors.append(str(err)))
        p.on('request', lambda req: writes.append(req.post_data_json['action'])
             if req.method=='POST' and '/sdc/accounting/inbox/' in req.url and req.url.endswith('/reply') else None)
        p.set_default_timeout(20000)
        p.set_default_navigation_timeout(60000)
        def click(name):
            p.get_by_role('button',name=name,exact=True).last.click()
        def delivered():
            return api.get(base+'/local-out').json()
        p.goto(base+'/ui',wait_until='networkidle')
        p.locator('#navReceptionist').click()
        # Hold the attachment lookup. No field should invite typing before
        # initial setup finishes, even when the draft itself is already visible.
        pending = []
        p.route('**/pds-moses-center/cases/*/estimates', lambda route: pending.append(route), times=1)
        with p.expect_request('**/pds-moses-center/cases/*/estimates'):
            click('Quick reply')
        drawer = p.locator('.drawer').last
        expect(drawer).to_contain_text('Loading reply and checking attachments')
        subject = drawer.get_by_label('Subject', exact=True)
        expect(subject).to_be_hidden()
        expect(drawer.get_by_role('button',name='Save for approval')).to_be_hidden()
        pending.pop().continue_()
        send = p.get_by_role('button',name='Approve and send',exact=True)
        expect(subject).to_be_visible()
        subject.fill('Door status follow-up')
        expect(subject).to_have_value('Door status follow-up')
        click('Save for approval')
        expect(send).to_be_enabled()
        expect(drawer).to_contain_text('Subject · Door status follow-up')
        # Mutate a field without an input event, like a browser autofill.
        drawer.get_by_label('To', exact=True).evaluate("el=>el.value='other@example.test'")
        click('Approve and send')
        expect(send).to_be_disabled()
        assert delivered()==[]
        drawer.get_by_label('To',exact=True).fill('desk@example.test')
        click('Save for approval')
        click('Approve and send')
        expect(drawer).to_contain_text('Accepted by the email provider.')
        assert delivered()==['moses']

        assert api.post(base+'/platforms/switch',data={'platform':'sdc'}).ok
        p.reload(wait_until='networkidle')
        p.locator('#sdcOfficeNav').get_by_role('button',name='Atlas Center',exact=True).click()
        click('Draft reply')
        detail = p.get_by_role('dialog',name='Atlas ticket')
        message = detail.get_by_label('Reply',exact=True)
        expect(message).to_have_value(__import__('re').compile('11 languages'))
        message.fill('Thank you for reaching out about the workshop.')
        subject = detail.get_by_label('Subject',exact=True)
        subject.fill('Workshop availability')
        recipient = detail.get_by_label('To',exact=True)
        recipient.fill('another.person.who.has.a.very.long.mailbox.name@example.test')
        expect(detail).to_contain_text('Recipient changed. The original was client@example.test.')
        for width in (1280,390,320):
            p.set_viewport_size({'width':width,'height':850})
            expect(detail.get_by_role('button',name='Use original recipient')).to_be_visible()
            assert detail.evaluate('el=>el.scrollWidth<=el.clientWidth+1')
        click('Use original recipient')
        expect(recipient).to_have_value('client@example.test')
        expect(send).to_be_disabled()
        def drop_response(route):
            assert route.fetch().ok
            route.abort()
        p.route('**/sdc/accounting/inbox/*/reply',drop_response,times=1)
        click('Save reply draft')
        expect(detail).to_contain_text('Reply saved.')
        expect(detail).to_contain_text('Ready for client@example.test')
        expect(detail).to_contain_text('Subject · Workshop availability')
        expect(message).to_have_value('Thank you for reaching out about the workshop.')
        expect(send).to_be_enabled()
        assert writes==['save'] and delivered()==['moses']
        recipient.fill('other@example.test')
        expect(send).to_be_disabled()
        click('Use original recipient')
        expect(send).to_be_enabled()
        message.fill('Thank you for reaching out. Which dates work for you?')
        expect(send).to_be_disabled()
        click('Save reply draft')
        expect(send).to_be_enabled()
        click('Approve and send')
        expect(detail).to_contain_text('Reply · Accepted')
        assert writes==['save','save','send'] and delivered()==['moses','atlas']
        assert not errors,errors
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run(',SEED+'\nuvicorn.run('),check)
