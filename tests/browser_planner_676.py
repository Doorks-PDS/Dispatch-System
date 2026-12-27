"""Exercise parts cards, office assignments, and spoken weekend moves on a disposable PDS server."""
from datetime import datetime, timezone
from playwright.sync_api import expect, sync_playwright
from browser_calendar_664 import SERVER as BASE
from browser_moses_office_662 import run_fixture

SERVER = BASE.replace('uvicorn.run(', """
from app.services import moses_schedule_lookup
moses_schedule_lookup.office_today=lambda:date(2026,12,4)
s.users_store.create_user(username='victoriafixture',email='victoria@example.test',name='Victoria Williamson',role='office',password='localtest-only-662',pin='8341',active=True)
for name,kind in [('Counter Hardware','dispatch'),('Parts Pickup Lead','sales_lead')]:
 job(name,'19 Test Road','2026-12-02',kind,status='Parts on Order')
job('Lilac Foods','23 Test Road','2026-12-12','sales_lead',status='Scheduled')
uvicorn.run(""")


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport=dict(width=390,height=844))
        http=ctx.request
        for path,data in [('login',dict(username='officerailqa',password='localtest-only-662')),('login-pin',dict(pin='8341'))]:
            assert http.post(base+'/auth/'+path,data=data).ok
        page=ctx.new_page()
        page.clock.set_fixed_time(datetime(2026,12,4,18,tzinfo=timezone.utc))
        page.goto(base+'/ui')
        rail=page.locator('.pds-calendar-layout > .pds-calendar-rail')
        rail.get_by_label('Work type').select_option('parts_on_order')
        for width in [390,1024,1512]:
            page.set_viewport_size(dict(width=width,height=900))
            for title,button in [('Counter Hardware','Move to Dispatch'),('Parts Pickup Lead','Move to Sales Lead')]:
                card=rail.locator('article').filter(has_text=title)
                back=card.get_by_role('button',name=button)
                moses=card.get_by_role('button',name='Moses Quick Read')
                back.wait_for()
                # The read action is above the separate reopen action and age footer.
                expect(moses).to_be_visible()
                assert moses.bounding_box()['y']+moses.bounding_box()['height']<=back.bounding_box()['y']+1
                assert card.evaluate('e=>e.scrollWidth<=e.clientWidth+2'), (width,card.evaluate("e=>[e.scrollWidth,e.clientWidth,[...e.children].map(c=>[c.className,c.scrollWidth,c.clientWidth])]"))
                expect(card.get_by_role('button',name='Schedule',exact=True)).to_have_count(0)
        card=rail.locator('article').filter(has_text='Parts Pickup Lead')
        with page.expect_response(lambda r:'/quick-read' in r.url):
            card.get_by_role('button',name='Moses Quick Read').click()
        with page.expect_response(lambda r:'/calendar-queue/' in r.url and r.request.method=='PUT') as placed:
            card.locator('.pds-rail-grip').drag_to(page.locator('.cal-cell[data-date="2026-12-08"]'))
        assert placed.value.ok
        editor=page.locator('.pds-visit-editor').last
        for name in ('Jamie Office','Taylor Office'):
            editor.get_by_role('checkbox',name=name).check()
        assert not editor.get_by_role('checkbox',name='Victoria Williamson').count()
        with page.expect_response(lambda r:'/visits/primary' in r.url and r.request.method=='PUT') as saved:
            editor.get_by_role('button',name='Save schedule').click()
        job=saved.value.json()['job']
        assert job['kind']=='sales_lead' and job['status']=='Scheduled' and len(job['assigned_employee_ids'])==2
        page.get_by_role('button',name='Close Job Details').click()
        rail.get_by_label('Work type').select_option('parts_on_order')
        with page.expect_response(lambda r:r.url.endswith('/reopen')) as reopened:
            rail.get_by_role('button',name='Move to Dispatch').click()
        assert reopened.value.json()['status']=='Dispatch'
        page.locator('#workspaceMosesBubble').click()
        panel=page.locator('#workspaceMosesPanel')
        for prompt,expected in [
            ("Move the Lilac Foods sales lead that's on Saturday the 12th to Sunday the 13th.",'2026-12-12 → 2026-12-13'),
            ('Cancel this task','Canceled'),
            ('Move the Lilac grocery sales lead to Sunday the 13th.','What day'),
            ("It's currently on Saturday, December 12th.",'Did you mean'),
            ('Yes.','2026-12-12 → 2026-12-13'),
            ('Cancel this task','Canceled'),
            ('Show me the daily schedule for December 12, 2026','Lilac Foods')]:
            panel.locator('#mosesChatMessage').fill(prompt)
            with page.expect_response(lambda r:r.url.endswith('/doorks-assistant/chat')) as response:
                panel.get_by_role('button',name='Send message',exact=True).click()
            answer=response.value.json()['answer']
            print(prompt,'→',answer,flush=True)
            assert expected in answer
        browser.close()

if __name__=='__main__':
    run_fixture(SERVER,check)
