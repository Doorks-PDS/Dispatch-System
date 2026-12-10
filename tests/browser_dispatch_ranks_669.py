"""Save an admin ranking, then ask for it through the chat composer."""
from playwright.sync_api import sync_playwright
from browser_calendar_664 import SERVER
from browser_moses_office_662 import run_fixture


def check(base,chrome,screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context()
        for uri,data in [('login',dict(username='office_adminrailqa',password='localtest-only-662')),('login-pin',dict(pin='8341'))]:
            assert ctx.request.post(base+'/auth/'+uri,data=data).ok
        p=ctx.new_page()
        p.set_default_timeout(7000)
        p.goto(base+'/ui')
        rail=p.locator('.pds-calendar-layout > .pds-calendar-rail')
        rail.get_by_role('searchbox').fill('Cedar Point')
        rail.get_by_role('button',name='Cedar Point Market',exact=True).click()
        drawer=p.locator('.drawer').last
        drawer.get_by_role('button',name='Scheduler',exact=True).click()
        drawer.get_by_text('Technician preferences',exact=True).click()
        drawer.get_by_role('button',name='Avery Field · tech').click()
        drawer.get_by_role('button',name='Morgan Field · lead').click()
        drawer.get_by_label('Required staffing').select_option('crew')
        drawer.get_by_label('Total people including lead').fill('3')
        drawer.get_by_role('button',name='Save preferences').click()
        drawer.get_by_text('Preferences saved.',exact=True).wait_for()
        drawer.get_by_role('button',name='Preview day recommendations').click()
        # All three field staff have an existing commitment on this fixture day.
        drawer.get_by_text('No available ranked or rated technician for this day.',exact=True).wait_for()
        drawer.get_by_role('button',name='Close Job Details').click()
        p.locator('#workspaceMosesBubble').click()
        for prompt,expected in [('Hey Moses, show me technician preferences','Which date'),('2026-12-02','Cedar Point Market · No available match')]:
            p.locator('#mosesChatMessage').fill(prompt)
            with p.expect_response(lambda r:r.url.endswith('/doorks-assistant/chat')) as sent:
                p.get_by_role('button',name='Send message',exact=True).click()
            assert expected in sent.value.json()['answer'],sent.value.json()['answer']
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER,check)
