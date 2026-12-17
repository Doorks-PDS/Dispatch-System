"""Check editable contextual replies in a disposable office with all sends blocked."""
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


SEED = r"""
from types import SimpleNamespace
from app.routers import pds_moses_center as center
req=SimpleNamespace(app=app,state=SimpleNamespace())
for i,(subject,body) in enumerate([
    ('Re: Estimate #RE00781','Could we schedule the installation early Thursday if the parts arrive? We close at noon.\n\nOn Monday, Person wrote:\nApproved.'),
    ('Re: Invoice #JS00735','Please send future invoices to invoicing@example.test. Our payment terms are Net 45.'),
    ('Fw: Key copies', 'Can you review?\n\n----- Forwarded message -----\nFrom: Buyer <buyer@example.test>\nSubject: Key copies\n\nCan you make duplicate keys for our building?'),
]):
    item=center.Input(sender='Staff <desk@example.test>',subject=subject,body=body)
    center.store(req,item,'reply-demo-'+str(i),auto_route=True,mail=dict(mail_to=['office@example.test'],mail_trust='office'))
"""


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        context=browser.new_context(viewport=dict(width=1280,height=860))
        api=context.request
        for path,data in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+'/auth/'+path,data=data).ok
        api.post(base+'/pds-moses-center/morning-review')
        initial=api.get(base+'/calendar/jobs').json()['jobs']
        page=context.new_page()
        errors=[]
        page.on('pageerror',lambda err:errors.append(str(err)))
        page.set_default_timeout(7000)
        def prevent_send(route):
            errors.append('No messages should be sent.')
            route.abort()
        page.route('**/send',prevent_send)
        page.goto(base+'/ui')
        rail=page.locator('.pds-office-month>.pds-calendar-rail')
        rail.get_by_role('button',name='Moses Center',exact=True).click()
        inbox=rail.locator('.day-mail')
        schedule=inbox.locator('article').filter(has_text='RE00781')
        schedule.get_by_role('button',name='Draft reply',exact=True).click()
        drawer=page.locator('.drawer').last
        expect(drawer.locator('.moses-reply-context')).to_contain_text('Scheduling request')
        expect(drawer.get_by_text('Use approval acknowledgment in draft')).to_have_count(0)
        body=drawer.get_by_label('Reply',exact=True)
        assert 'thursday' in body.input_value().lower()
        send=drawer.get_by_role('button',name='Approve and send')
        expect(send).to_be_disabled()
        edited='Thanks for checking in. I’ll check on parts and confirm Thursday availability with dispatch.'
        body.fill(edited)
        expect(drawer.locator('.moses-date-flag')).to_be_visible()
        drawer.get_by_role('button',name='Save for approval').click()
        expect(send).to_be_enabled()
        body.fill('Additional edit')
        expect(send).to_be_disabled()
        page.reload()
        page.locator('#navReceptionist').click()
        ticket=page.locator('.moses-inquiry-ticket').filter(has_text='RE00781').first
        ticket.get_by_role('button',name='Resume reply',exact=True).click()
        expect(body).to_have_value(edited+'\n\nThank you,\nPriority Door Systems')
        expect(send).to_be_disabled()
        drawer.locator('.drawer-close').click()
        page.set_viewport_size(dict(width=390,height=844))
        keys=page.locator('.moses-inquiry-ticket').filter(has_text='Key copies')
        keys.get_by_role('button',name='Draft reply',exact=True).click()
        expect(drawer.locator('.moses-reply-context')).to_contain_text('Key request')
        assert 'key' in body.input_value().lower()
        expect(drawer.get_by_label('To',exact=True)).to_have_value('buyer@example.test')
        expect(send).to_be_disabled()
        drawer.locator('.drawer-close').click()
        billing=page.locator('.moses-inquiry-ticket').filter(has_text='JS00735')
        billing.get_by_role('button',name='Review billing details',exact=True).click()
        expect(drawer.get_by_role('button',name='Draft reply',exact=True)).to_have_count(1)
        drawer.get_by_role('button',name='Draft reply',exact=True).click()
        expect(drawer.locator('.moses-reply-context')).to_contain_text('Billing correction')
        expect(drawer.get_by_label('To',exact=True)).to_have_value('desk@example.test')
        assert 'invoicing@example.test' not in drawer.get_by_label('CC',exact=True).input_value()
        expect(send).to_be_disabled()
        assert api.get(base+'/calendar/jobs').json()['jobs']==initial
        assert not errors,errors
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run',SEED+'\nuvicorn.run'),check)
