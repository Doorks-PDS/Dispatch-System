"""Verify ordinary back, canceling the menu and explicit navigation from nested tickets."""
import secrets
from datetime import datetime, timezone
from browser_calendar_664 import SERVER as CALENDAR_SERVER
from browser_moses_office_662 import run_fixture
from playwright.sync_api import sync_playwright, expect


PASSWORD=secrets.token_urlsafe(24)
PIN=str(secrets.randbelow(9000)+1000)
SERVER=CALENDAR_SERVER.replace('uvicorn.run(',f"s.users_store.create_user(username='navigationqa',name='Navigation QA',email='navigation@example.test',role='office_admin',password={PASSWORD!r},pin={PIN!r},active=True)\nuvicorn.run(")


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        for width in (390,1280):
            ctx=browser.new_context(viewport={'width':width,'height':850},is_mobile=width<768,has_touch=width<768,timezone_id='America/Los_Angeles')
            api=ctx.request
            for path,data in [('login',dict(username='navigationqa',password=PASSWORD)),('login-pin',dict(pin=PIN))]:
                assert api.post(base+'/auth/'+path,data=data).ok
            p=ctx.new_page()
            p.set_default_timeout(6000)
            p.clock.set_fixed_time(datetime(2026,12,3,18,tzinfo=timezone.utc))
            p.goto(base+'/ui')
            if width<768:
                search=p.locator('.pds-calendar-rail input[type=search]').first
                search.focus()
                assert search.evaluate('e=>parseFloat(getComputedStyle(e).fontSize)>=16')
                assert p.evaluate('visualViewport.scale===1 && document.documentElement.scrollWidth<=innerWidth+1')
            p.locator('.cal-cell[data-date="2026-12-03"] [aria-label*="Open daily schedule"]').click()
            day=p.locator('.drawer').last
            day.locator('.pds-day-ticket').first.click()
            expect(p.locator('.drawer').last.locator('.drawer-title')).to_have_text('Job Details')
            if width<768:
                inline=p.locator('.drawer').last.get_by_role('textbox',name='Customer PO #',exact=True)
                inline.focus()
                assert inline.evaluate('e=>parseFloat(getComputedStyle(e).fontSize)>=16')
                p.locator('#pdsMenuToggle').click()
                p.keyboard.press('Escape')
                expect(p.locator('.drawer')).to_have_count(2)
            p.keyboard.press('Escape')
            expect(p.locator('.drawer')).to_have_count(1)
            day.locator('.pds-day-ticket').first.click()
            if width<768:p.locator('#pdsMenuToggle').click()
            p.locator('#navJobFlow').click()
            expect(p.locator('#workspaceTitle')).to_have_text('Job Flow')
            expect(p.locator('.drawer')).to_have_count(0)
            ctx.close()
            print(f'Passed calendar → daily schedule → ticket → Job Flow at {width}px',flush=True)
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER,check)
