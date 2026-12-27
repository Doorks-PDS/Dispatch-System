"""Save a real sales-lead recommendation and check personal and office to-dos."""
from datetime import datetime, timezone

from playwright.sync_api import expect, sync_playwright
from browser_calendar_664 import SERVER
from browser_moses_office_662 import run_fixture

SEED = """
lead = job('Recommendation QA','20 Market Street','2026-12-03','sales_lead',crew=[staff['office_admin'],staff['lead']])
job('Overdue QA','1 Market Street','2026-11-23',crew=[staff['office_admin']])
job('Invoice QA','2 Market Street','2026-12-01',status='Complete')
job('Estimate QA','3 Market Street','2026-12-01',status='Quote')
"""
SERVER = SERVER.replace('uvicorn.run(app,', SEED+'\nuvicorn.run(app,')


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        ctx = browser.new_context(viewport={'width':1360,'height':950}, timezone_id='America/Los_Angeles')
        api=ctx.request
        assert api.post(base+'/auth/login',data=dict(username='office_adminrailqa',password='localtest-only-662')).ok
        assert api.post(base+'/auth/login-pin',data=dict(pin='8341')).ok
        page=ctx.new_page()
        page.set_default_timeout(9000)
        page.clock.set_fixed_time(datetime(2026,12,3,18,tzinfo=timezone.utc))
        page.goto(base+'/ui')
        page.locator('#navMyAssignments').click()
        root=page.locator('.pds649-todo')
        schedule=root.locator('.pds-personal-schedule')
        mine=schedule.get_by_role('button',name='Recommendation QA',exact=False)
        expect(mine).to_have_count(1)
        expect(root.locator('[data-personal-paperwork]')).to_contain_text('Overdue QA')
        mine.click()
        ticket=page.locator('.drawer').last
        ticket.get_by_role('button',name='Recommendation Form',exact=True).click()
        form=page.locator('.drawer').last
        expect(form.locator('#cf_form_date')).to_have_value('2026-12-03')
        form.locator('#cf_door_type').select_option(index=1)
        for label,value in [('Time in','0900'),('Time out','1000')]:
            form.get_by_label(label,exact=True).fill(value)
            form.get_by_label(label+' AM',exact=True).click()
        form.locator('#cf_lead_recs').fill('Replace the worn closer.')
        for field in ['review','signoff','checkin']:
            form.locator('#cf_confirm_'+field).check()
        with page.expect_response(lambda r:r.request.method=='POST' and r.url.endswith('/completion')) as save:
            form.get_by_role('button',name='Save Form',exact=True).click()
        assert save.value.ok,save.value.text()
        expect(mine).to_have_count(0)
        expect(root.locator('.pds-personal-schedule')).not_to_contain_text('Recommendation QA')
        page.locator('.drawer').last.get_by_role('button',name='Close Job Details').click()
        page.reload()
        page.locator('#navMyAssignments').click()
        expect(root.locator('[data-personal-paperwork]')).to_contain_text('Overdue QA')
        expect(schedule.locator('.pds-week-column')).to_have_count(5)
        expect(mine).to_have_count(0)
        pending=base+'/pds-scheduling/my-jobs?pending_only=true'
        assert not any(j['customer']=='Recommendation QA' for j in api.get(pending).json()['jobs'])
        root.get_by_role('button',name='Pending team To-Dos',exact=False).click()
        for kind,expected in [('estimate','rgb(253, 227, 227)'),('invoice','rgb(221, 243, 232)')]:
            page.get_by_role('button',name='Office '+kind+'s to review',exact=False).click()
            expect(page.locator('.pds-work-kind.'+kind).first).to_have_css('background-color',expected)
            page.locator('.drawer').last.locator('.drawer-close').click()
        other=browser.new_context().request
        assert other.post(base+'/auth/login',data=dict(username='leadrailqa',password='localtest-only-662')).ok
        assert other.post(base+'/auth/login-pin',data=dict(pin='8341')).ok
        assert other.get(base+'/auth/me').json()['user']['role']=='tech'
        assert other.get(base+'/pds-scheduling/paperwork/team').status==403
        assert any(j['customer']=='Recommendation QA' for j in other.get(pending).json()['jobs'])
        print('Passed filing from My Schedule, employee-specific removal after reload, older unresolved forms, separate office estimate, and red/green badges.')
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER, check)
