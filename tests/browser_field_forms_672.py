from browser_calendar_664 import SERVER
from browser_moses_office_662 import run_fixture
from playwright.sync_api import sync_playwright
from datetime import datetime, timezone

def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        for width in (390,1280):
            ctx=browser.new_context(viewport={'width':width,'height':950},timezone_id='America/Los_Angeles')
            assert ctx.request.post(base+'/auth/login',data={'username':'techrailqa','password':'localtest-only-662'}).ok
            assert ctx.request.post(base+'/auth/login-pin',data={'pin':'8341'}).ok
            page=ctx.new_page()
            page.clock.set_fixed_time(datetime(2026,12,3,18,45,tzinfo=timezone.utc))
            page.goto(base+'/ui')
            rail=page.locator('details.pds-calendar-rail')
            rail.wait_for()
            if not rail.evaluate('e=>e.open'):rail.locator('summary strong').click()
            for form in ('Completion form','Recommendation form'):
                rail.get_by_role('button',name=form,exact=True).first.click()
                panel=page.locator('.drawer').last
                tools=panel.locator('.pds-form-tool')
                assert tools.first.evaluate('e=>e===e.parentElement.firstElementChild')
                for tool in tools.all():
                    tool.locator('summary').click()
                    assert tool.evaluate('e=>e.open')
                    tool.locator('summary').click()
                panel.get_by_label('Use current time for Time in',exact=True).click()
                assert panel.locator('#cf_time_in').input_value()=='11:00'
                panel.get_by_label('Time in',exact=True).fill('1017')
                panel.get_by_label('Time in AM',exact=True).click()
                assert panel.locator('#cf_time_in').input_value()=='10:17'
                panel.get_by_label('Use current time for Time out',exact=True).click()
                assert panel.locator('#cf_time_out').input_value()=='11:00'
                panel.locator('.drawer-close').click()
                print(width,form,'passed',flush=True)
            ctx.close()
        browser.close()
if __name__ == '__main__':
    run_fixture(SERVER,check)
