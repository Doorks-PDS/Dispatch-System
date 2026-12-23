"""Holiday artwork stays behind genuine jobs in an isolated office and field calendar."""
from datetime import datetime, timezone

from playwright.sync_api import expect, sync_playwright
from browser_calendar_664 import SERVER, run_fixture


EXTRA = """
job('Winter Market', '12 Test Way', '2026-12-25', crew=team, status='Scheduled')
for i in range(105):
    job('Year End Site '+str(i+1), '30 Test Way', '2026-12-31', crew=team, status='Scheduled')
for i in range(5):
    job('Holiday Site '+str(i+1), '44 Test Way', '2026-07-04', crew=team, status='Scheduled')
"""
# The base calendar stress test seeds 210 extra Dec 21 jobs. Use the New Year's
# Eve load instead so this test starts within the normal fixture timeout.
FIXTURE = SERVER.replace('for i in range(105):', 'for i in range(0):', 1)
FIXTURE = FIXTURE.replace('uvicorn.run(', EXTRA+'\nuvicorn.run(')


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        errors = []

        def signin(role, month, width=1512, year=2026):
            ctx = browser.new_context(viewport=dict(width=width, height=940), timezone_id='America/Los_Angeles')
            assert ctx.request.post(base+'/auth/login', data=dict(username=role+'railqa', password='localtest-only-662')).ok
            assert ctx.request.post(base+'/auth/login-pin', data=dict(pin='8341')).ok
            page = ctx.new_page()
            page.on('pageerror', lambda e: errors.append(str(e)))
            page.clock.set_fixed_time(datetime(year, month, 3, 18, tzinfo=timezone.utc))
            page.goto(base+'/ui', wait_until='domcontentloaded')
            page.locator('.cal-cell[data-holiday]').first.wait_for()
            return ctx, page

        def cell(day):
            return page.locator('.cal-cell[data-date="'+day+'"]')

        def crop(locator, name):
            if screenshots:
                locator.screenshot(path=str(screenshots/('holiday-'+name+'.png')))

        def crop_week(day, name):
            if screenshots:
                cell(day).evaluate("e=>e.scrollIntoView({block:'center',behavior:'instant'})")
                row = cell(day).bounding_box()
                grid = page.locator('.cal-grid').bounding_box()
                page.screenshot(path=str(screenshots/('holiday-'+name+'.png')),
                                clip=dict(x=grid['x'], y=row['y'], width=grid['width'], height=row['height']))

        def verify(day, title, count, artwork=False):
            target = cell(day)
            target.locator('.cal-holiday').wait_for()
            page.evaluate('() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))')
            button = target.locator('.cal-daynum')
            expect(button).to_have_accessible_name(f'{day}, {count} scheduled visits. Open daily schedule · {title}')
            expect(target.locator('.cal-holiday span')).to_have_text(title)
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+1')
            count_shown = target.locator('.cal-item:visible').count()
            if count:
                assert count_shown > 0
                expect(target.locator('.pds-day-count')).to_have_text(str(count))
                if count > count_shown:
                    expect(target.locator('.pds-more-visits:visible')).to_have_text(f'+{count-count_shown} more')
            else:
                assert not count_shown and not target.locator('.pds-day-count').count()
            if artwork:
                expect(target.locator('.cal-holiday svg')).to_be_visible()
            conflicts = target.evaluate("""cell => {
              const box=cell.getBoundingClientRect();
              const visible = sel=>[...cell.querySelectorAll(sel)].map(e=>e.getBoundingClientRect()).filter(r=>r.height&&r.width);
              const workers=visible('.cal-daynum,.cal-item,.pds-more-visits,.pds-calendar-errand,.pds-cal-timeoff');
              const art=visible('.cal-holiday svg,.cal-holiday span');
              return art.filter(r=>r.top<box.top-1 || r.bottom>box.bottom+1 || r.left<box.left-1 || r.right>box.right+1 ||
                workers.some(w=>r.top<w.bottom-0.5 && r.bottom>w.top+0.5 && r.left<w.right && r.right>w.left));
            }""")
            assert not conflicts, (day, conflicts)

        def close_day():
            page.get_by_role('button', name='Close Daily Schedule', exact=False).click()

        ctx, page = signin('office', 12)
        expect(cell('2026-12-23').locator('.cal-holiday')).to_have_count(0)
        verify('2026-12-24', 'Christmas Eve', 0, True)
        verify('2026-12-25', 'Merry Christmas', 1, True)
        verify('2026-12-31', 'New Year’s Eve', 105)
        verify('2027-01-01', 'Happy New Year', 0, True)
        crop(cell('2026-12-25'), 'office')
        crop(cell('2026-12-31'), 'busy')
        cell('2026-12-24').click()
        drawer = page.locator('.drawer').last
        expect(drawer.locator('.cal-holiday-daily')).to_have_text('Christmas Eve')
        expect(drawer).to_contain_text('No jobs scheduled')
        close_day()
        cell('2026-12-31').locator('.pds-more-visits').click()
        expect(drawer).to_contain_text('105 visits')
        drawer.get_by_role('button', name='Next', exact=True).click()
        expect(drawer).to_contain_text('Page 2')
        expect(drawer.locator('.cal-holiday-daily')).to_have_count(1)
        close_day()

        rail=page.locator('.pds-calendar-layout > .pds-calendar-rail')
        rail.get_by_role('searchbox').fill('RE00301')
        job=rail.locator('article').filter(has_text='112 Maple Drive')
        with page.expect_response(lambda r: '/calendar-queue/' in r.url and r.request.method=='PUT') as placement:
            job.locator('.pds-rail-grip').drag_to(cell('2026-12-25'))
        assert placement.value.ok and placement.value.json()['day']=='2026-12-25'
        editor=drawer.locator('.pds-visit-editor')
        expect(editor.get_by_label('Visit date')).to_have_value('2026-12-25')
        editor.get_by_role('checkbox',name='Avery Field').check()
        with page.expect_response(lambda r: '/visits/primary' in r.url and r.request.method=='PUT') as saved:
            editor.get_by_role('button',name='Save schedule').click()
        assert saved.value.ok and saved.value.json()['job']['status']=='Scheduled'
        drawer.get_by_text('Schedule saved',exact=True).wait_for()
        drawer.get_by_role('button',name='Close Job Details').click()
        page.reload(wait_until='domcontentloaded')
        verify('2026-12-25', 'Merry Christmas', 2, True)
        cell('2026-12-25').locator('.cal-daynum').click()
        expect(drawer.locator('.cal-holiday-daily')).to_have_text('Merry Christmas')
        expect(drawer.locator('.pds-day-ticket')).to_have_count(2)
        expect(drawer).to_contain_text('Harbor Square Properties')
        crop(drawer, 'daily')
        close_day()
        for width in (390, 320):
            page.set_viewport_size(dict(width=width, height=844))
            verify('2026-12-24', 'Christmas Eve', 0, True)
            verify('2026-12-25', 'Merry Christmas', 2, True)
            verify('2026-12-31', 'New Year’s Eve', 105)
            crop_week('2026-12-25', 'mobile-'+str(width))
        ctx.close()

        ctx, page = signin('office', 7)
        weekend=page.locator('.cal-weekend').filter(has=cell('2026-07-04'))
        verify('2026-07-04', 'Independence Day', 5)
        expect(weekend.locator('.cal-holiday')).to_have_count(1)
        expect(weekend.locator('.cal-cell')).to_have_count(2)
        crop(weekend, 'weekend')
        cell('2026-07-04').locator('.cal-daynum').click()
        expect(page.locator('.drawer').last.locator('.cal-holiday-daily')).to_have_text('Independence Day')
        expect(page.locator('.drawer').last.locator('.pds-day-ticket')).to_have_count(5)
        close_day()
        page.set_viewport_size(dict(width=320, height=844))
        verify('2026-07-04', 'Independence Day', 5)
        crop(weekend, 'weekend-mobile')
        ctx.close()

        ctx, page = signin('office', 12, year=2027)
        weekend = page.locator('.cal-weekend').filter(has=cell('2027-12-25'))
        verify('2027-12-25', 'Merry Christmas', 0, True)
        crop(weekend, 'weekend-empty')
        cell('2027-12-25').click()
        expect(page.locator('.drawer').last.locator('.cal-holiday-daily')).to_have_text('Merry Christmas')
        close_day()
        ctx.close()

        ctx, page = signin('tech', 12, 390)
        expect(page.locator('.cal-dow')).to_have_count(7)
        verify('2026-12-25', 'Merry Christmas', 2, True)
        verify('2026-12-24', 'Christmas Eve', 0, True)
        crop_week('2026-12-25', 'field')
        cell('2026-12-25').locator('.cal-daynum').click()
        drawer=page.locator('.drawer').last
        expect(drawer.locator('.cal-holiday-daily')).to_have_text('Merry Christmas')
        drawer.locator('.pds-day-ticket').filter(has_text='Harbor Square Properties').click()
        page.get_by_role('button', name='Close Job Details').wait_for()
        ctx.close()
        assert not errors,errors
        browser.close()
        print('Verified holiday date placement, split weekend, 105 visits, role layouts, phone, daily details and job save.')


if __name__=='__main__':
    run_fixture(FIXTURE, check)
