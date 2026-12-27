"""Local sign-in and real field forms on tablet and phone viewports."""
from datetime import datetime, timezone
from playwright.sync_api import sync_playwright
from browser_calendar_664 import SERVER
from browser_moses_office_662 import run_fixture


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        for role,width in [('tech',820),('lead',980),('hybrid',390),('office',390)]:
            ctx=browser.new_context(viewport={'width':width,'height':1000}, timezone_id='America/Los_Angeles')
            assert ctx.request.post(base+'/auth/login', data=dict(username=role+'railqa',password='localtest-only-662')).ok
            assert ctx.request.post(base+'/auth/login-pin', data={'pin':'8341'}).ok
            page=ctx.new_page()
            page.clock.set_fixed_time(datetime(2026,12,3,18,tzinfo=timezone.utc))
            page.goto(base+'/ui')
            rail=page.locator('.pds-calendar-layout > .pds-calendar-rail')
            rail.wait_for()
            if width==390:
                grid=page.locator('.pds-calendar-layout .cal-grid')
                grid.wait_for()
                # Compare both rectangles in the same frame as the calendar loads.
                page.wait_for_function("""() => {
                    const grid=document.querySelector('.pds-calendar-layout .cal-grid');
                    const rail=document.querySelector('.pds-calendar-layout > .pds-calendar-rail');
                    return grid && rail && rail.getBoundingClientRect().top>=grid.getBoundingClientRect().bottom-1;
                }""")
            if role=='office':
                assert rail.get_by_label('Work type').locator('option[value=parts_on_order]').count()==1
                assert rail.locator('article').first.get_attribute('data-kind')=='dispatch'
            else:
                if not rail.get_attribute('open') and not rail.evaluate('x=>x.open'):rail.locator('summary').first.click()
                card=rail.locator('article').filter(has_text='Ash Street Offices')
                card.get_by_role('button',name='Completion form').click()
                notes=page.locator('#cf_tech_notes')
                notes.fill('Removed the damaged shoe. Left the original rail in place.')
                page.wait_for_timeout(450)
                assert notes.input_value()=='Removed the damaged shoe. Left the original rail in place.'
                assert not page.locator('#workspaceMosesPanel').is_visible()
                page.locator('.drawer').last.get_by_role('button',name='Close',exact=True).last.click()
                rail.get_by_role('button',name='Fill timecard').first.click()
                page.locator('#tc_date').wait_for()
                assert page.locator('#tc_date').input_value()=='2026-12-02'
                assert not page.locator('#workspaceMosesPanel').is_visible()
            print(role,width,'passed',flush=True)
            ctx.close()
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER,check)
