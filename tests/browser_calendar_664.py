"""Sign into a disposable PDS server and exercise the role-specific calendars."""
from datetime import datetime, timezone

from playwright.sync_api import sync_playwright
from browser_moses_office_662 import FIXTURE_SERVER, run_fixture

SEED = """
from datetime import date
from pathlib import Path
from uuid import uuid4
import json
from app.routers import pds_personal_paperwork as paperwork
from app.services import pds_sick_leave
pds_sick_leave.office_today=lambda:date(2026,12,3)
paperwork.office_today=lambda:date(2026,12,3)
path=paperwork.initialize(s.data_dir)
path.write_text(json.dumps(dict(start='2026-12-02',skipped=[])))
staff={}
for role,name in [('tech','Avery Field'),('lead','Morgan Field'),('hybrid','Parker Field'),('office','Jamie Office'),('office_admin','Taylor Office')]:
 u=s.users_store.create_user(username=role+'railqa',name=name,email=role+'@example.test',role=role,password='localtest-only-662',pin='8341',active=True)
 staff[role]=u['id']
data=s.users_store._load()
for u in data['items']:u['created_at']='2026-11-01T09:00:00'
s.users_store._save(data)
def job(name,site,day,kind='dispatch',crew=None,order='',time='',note='',**extra):
 j=s.calendar_store.create_job(dict(customer=name,address=site,date=day,kind=kind,**extra))
 if crew:
  s.calendar_store.update_job(j['id'],dict(assigned_employee_ids=crew,published_stop_order=order,published_visit_time=time,crew_note=note))
 return j
team=[staff['lead'],staff['tech'],staff['hybrid']]
maple=job('Harbor Square Properties','112 Maple Drive, San Diego','2026-12-01',estimate_number='RE00301',po_number='HSP-504',contact='Jamie Fielding',description='West entrance closer leaks oil. Check both entry doors.')
orders=Path(s.data_dir)/'pds_purchase_orders'
orders.mkdir(exist_ok=True)
(orders/'records.json').write_text(json.dumps([dict(job_id=maple['id'],po_number='PO-00421')]))
job('Harbor Square Properties','221 Bay Road, San Diego','2026-12-01','sales_lead',invoice_number='JS00501')
job('Cedar Point Market','417 Cedar Avenue','2026-12-02')
job('Pacific Medical Offices','79 Coast Boulevard','2026-12-03','sales_lead')
job('Marina Commons','308 Harbor Street','2026-12-03',crew=team,order='1',time='07:30',note='Pick up the closer at the shop.')
job('Juniper Plaza','88 Laurel Avenue','2026-12-03',crew=team,note='Call the site contact before heading over.')
job('Ash Street Offices','140 Ash Street','2026-12-02',crew=team)
job('North Park Market','312 Juniper Lane','2026-12-02','sales_lead',crew=[staff['tech']])
job('Valley Center','19 Sample St','2026-12-03',crew=[staff['tech']],order='2',time='14:00')
for i in range(15):
 job(['Bayview Office Park','Pacific Glassworks','Canyon Village','Parkside Center','Mesa Business Park'][i%5],f'{100+i} Oak Avenue','2026-12-'+str(4+i).zfill(2),crew=team)
for name in ['Mesa Center','Seaside Market','Alta Plaza','Westside Commons','Bayshore Center','Summit Offices','College Square','Oak Point']:
 job(name,'19 Oak Street','2026-12-02',status='Scheduled')
for i in range(5):
 job('Weekend Office '+str(i+1),'22 Park Lane','2026-12-05',status='Scheduled')
for i in range(105):
 job('Warehouse Annex '+str(i+1),f'{400+i} Trade Street','2026-12-21',status='Scheduled')
 job('Open Warehouse '+str(i+1),f'{400+i} Trade Street','2026-12-21')
records={}
for title,day,assignee in [('Get sign-off at Marina Commons','','lead'),('Collect signed delivery slip','','tech'),('Verify cylinder finish','2026-12-04','hybrid')]:
 key=str(uuid4())
 records[key]=dict(id=key,title=title,date=day,employee_id=staff[assignee],assignee=assignee,notes='',done=False,revision=1)
(Path(s.data_dir)/'pds_calendar_tasks.json').write_text(json.dumps(records))
s.notifications_store.create({'to':'leadrailqa','from':'officeqa','message':'The shop has your closer ready for pickup.'})
"""
SERVER = FIXTURE_SERVER.replace("uvicorn.run(", SEED+"\nuvicorn.run(")


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        errors=[]
        def signin(role,width=1512,height=950):
            ctx=browser.new_context(viewport=dict(width=width,height=height),timezone_id='America/Los_Angeles')
            assert ctx.request.post(base+'/auth/login',data=dict(username=role+'railqa',password='localtest-only-662')).ok
            assert ctx.request.post(base+'/auth/login-pin',data=dict(pin='8341')).ok
            page=ctx.new_page()
            page.clock.set_fixed_time(datetime(2026,12,3,18,tzinfo=timezone.utc))
            page.on('pageerror',lambda e:errors.append(str(e)))
            page.goto(base+'/ui',wait_until='domcontentloaded')
            page.locator('.pds-calendar-rail').wait_for()
            return ctx,page
        ctx,page=signin('office')
        rail=page.locator('.pds-calendar-layout > .pds-calendar-rail')
        search=rail.get_by_role('searchbox')
        rail.get_by_role('button',name='Show more').wait_for()
        assert rail.locator('article').count()==16
        rail.get_by_role('button',name='Show more').click()
        page.wait_for_function("document.querySelectorAll('.pds-calendar-rail article').length===32")
        assert page.locator('.cal-dow').all_text_contents()==['Sat / Sun','Mon','Tue','Wed','Thu','Fri']
        assert page.locator('.cal-weekend').first.locator('.cal-cell').evaluate_all('(a)=>a.map(e=>e.dataset.date)')==['2026-11-28','2026-11-29']
        def aligned():
            rail_box=rail.bounding_box()
            toggle=page.get_by_role('button',name='Standard calendar')
            if toggle.count():
                toggle_box=toggle.bounding_box()
                assert abs((rail_box['x']+rail_box['width']/2)-(toggle_box['x']+toggle_box['width']/2))<3,(rail_box,toggle_box)
            else:
                assert rail.get_by_role('searchbox').is_visible()
                assert rail_box['x']>=0 and rail_box['x']+rail_box['width']<=page.viewport_size['width']

            grid_box=page.locator('.cal-grid').bounding_box()
            for action in page.locator('.pds-calendar-intake button:visible').all():
                box=action.bounding_box()
                assert box['x']>=grid_box['x']-2 and box['x']+box['width']<=grid_box['x']+grid_box['width']+2
        aligned()
        crowded=page.locator('.cal-cell[data-date="2026-12-21"]')
        weekend=page.locator('.cal-cell[data-date="2026-12-05"]')
        crowded.locator('.pds-more-visits:visible').wait_for()
        visible=crowded.locator('.cal-item:visible').count()
        assert visible>=6 and crowded.locator('.pds-more-visits').inner_text()==f'+{105-visible} more', (visible,crowded.inner_text())
        assert weekend.locator('.cal-item:visible').count()==2
        crowded.scroll_into_view_if_needed()
        assert 75<=rail.bounding_box()['y']<200,rail.bounding_box()
        print(f'Office desktop displayed {visible} of 105 weekday visits; weekend displayed 2.',flush=True)
        crowded.locator('.pds-more-visits').click()
        daily=page.locator('.drawer').last
        daily.get_by_text('105 visits',exact=False).first.wait_for()
        daily.get_by_role('button',name='Next',exact=True).click()
        daily.locator('.pds-day-pages').get_by_text('Page 2',exact=False).wait_for()
        daily.get_by_role('button',name='Close Daily Schedule',exact=False).click()
        rail.locator('.pds-rail-list').evaluate('(e)=>e.scrollTop=0')
        page.evaluate('window.scrollTo(0,0)')
        if screenshots:
            page.get_by_text('Request completed',exact=True).first.wait_for(state='hidden',timeout=12000)
            page.screenshot(path=str(screenshots/'PDS-Office-Calendar.png'))
        page.locator('#workspaceMosesBubble').click()
        chat=page.locator('#workspaceMosesPanel')
        def say(text):
            chat.locator('#mosesChatMessage').fill(text)
            with page.expect_response(lambda r:'/doorks-assistant/chat' in r.url) as reply:
                chat.get_by_role('button',name='Send message',exact=True).click()
            answer=reply.value.json()
            print(text,'→',answer['answer'],flush=True)
            return answer
        assert 'Harbor Square' in say('Hey Moses, what still needs a date?')['answer']
        assert say('Um, pencil Cedar Point from the open work bin in for Monday')['task_decision']
        assert say('Wait, actually Tuesday instead')['task_decision']
        with page.expect_response(lambda r:'/doorks-assistant/chat' in r.url) as reply:
            chat.get_by_role('button',name='Yes, save date',exact=True).last.click()
        assert reply.value.json()['schedule_changed']
        assert ctx.request.get(base+'/pds-scheduling/calendar-queue?q=Cedar+Point').json()['total']==0
        page.reload(wait_until='domcontentloaded')
        search.fill('RE00301')
        card=rail.locator('article').filter(has_text='112 Maple Drive')
        card.wait_for()
        assert not card.get_by_role('button',name='Choose date').count()
        quick=card.get_by_role('button',name='Moses Quick Read',exact=False)
        with page.expect_response(lambda r:r.url.endswith('/quick-read')) as reading:quick.click()
        assert reading.value.ok
        card.locator('.pds-work-read').get_by_text('West entrance closer leaks oil.',exact=False).wait_for()
        if screenshots:
            page.get_by_text('Request completed',exact=True).first.wait_for(state='hidden',timeout=12000)
            page.screenshot(path=str(screenshots/'PDS-Open-Work-Quick-Read.png'))
        quick.click()
        assert not card.locator('.pds-work-read').is_visible()
        card.locator('summary').click()
        assert 'HSP-504' in card.inner_text()
        rail.get_by_role('button',name='Expand Open work',exact=False).click()
        expanded=page.locator('.pds-expanded-work')
        rich=expanded.locator('article').filter(has_text='112 Maple Drive')
        rich.get_by_text('Contact · Jamie Fielding').wait_for()
        assert expanded.get_by_role('searchbox').input_value()=='RE00301'
        for label in ['Dispatch','Estimate RE00301','Supplier PO PO-00421','Customer PO HSP-504','West entrance closer leaks oil.']:
            assert label in rich.inner_text()
        assert rich.get_attribute('draggable')=='false'
        rich.get_by_role('button',name='Moses Quick Read',exact=False).click()
        rich.locator('.pds-work-read').get_by_text('West entrance closer leaks oil.',exact=False).wait_for()
        if screenshots:
            expanded.get_by_role('searchbox').fill('Harbor Square')
            expanded.locator('article').filter(has_text='221 Bay Road').wait_for()
            rich.get_by_role('button',name='Moses Quick Read',exact=False).click()
            rich.locator('.pds-work-read').get_by_text('West entrance closer leaks oil.',exact=False).wait_for()
            page.get_by_text('Request completed',exact=True).first.wait_for(state='hidden',timeout=12000)
            page.screenshot(path=str(screenshots/'PDS-Ready-To-Schedule.png'))
        rich.get_by_role('button',name='Open ticket',exact=True).click()
        page.get_by_role('button',name='Close Job Details').click()
        assert rich.is_visible()
        page.get_by_role('button',name='Close Ready to schedule').click()
        card.get_by_role('button',name='Harbor Square Properties').click()
        plain=page.locator('.drawer').last
        plain.get_by_role('button',name='Scheduler',exact=True).wait_for()
        assert plain.get_by_role('button',name='Scheduler',exact=True).get_attribute('aria-expanded')=='false'
        assert not plain.locator('.pds-visit-editor').count()
        plain.get_by_role('button',name='Scheduler',exact=True).click()
        assert plain.get_by_label('Notify customer').get_attribute('aria-expanded')=='false'
        plain.get_by_label('Notify customer').click()
        assert plain.get_by_label('Notify customer').get_attribute('aria-expanded')=='true'
        plain.get_by_role('button',name='Scheduler',exact=True).click()
        plain.get_by_role('button',name='Scheduler',exact=True).click()
        assert plain.get_by_label('Notify customer').get_attribute('aria-expanded')=='false'
        plain.get_by_role('button',name='Close Job Details').click()
        with page.expect_response(lambda r:'/calendar-queue/' in r.url and r.request.method=='PUT') as placed:
            card.locator('.pds-rail-grip').drag_to(page.locator('[data-date="2026-12-06"].cal-cell'))
        assert placed.value.ok and placed.value.json()['day']=='2026-12-06'
        drawer=page.locator('.drawer').last
        toggle=drawer.get_by_role('button',name='Scheduler',exact=True)
        editor=drawer.locator('.pds-visit-editor')
        editor.wait_for()
        assert toggle.get_attribute('aria-expanded')=='true'
        assert drawer.get_by_label('Update PDS job status').input_value()=='Dispatch'
        assert editor.get_by_label('Visit date').input_value()=='2026-12-06'
        assert editor.get_by_label('Notify customer').get_attribute('aria-expanded')=='false'
        assert editor.bounding_box()['y']<drawer.locator('.pds-ticket-reference-grid').bounding_box()['y']
        editor.get_by_role('checkbox',name='Avery Field').check()
        editor.get_by_label('Time or stop order').click()
        editor.locator('input[type=time]').fill('08:30')
        editor.get_by_label('Stop order',exact=True).fill('1')
        editor.get_by_role('button',name='Visit instructions',exact=True).click()
        editor.get_by_placeholder('Instructions for this visit').fill('Pick up the lockset at the shop.')
        if screenshots:page.screenshot(path=str(screenshots/'PDS-Ticket-Scheduler.png'))
        with page.expect_response(lambda r:'/visits/primary' in r.url and r.request.method=='PUT') as visit_saved:
            editor.get_by_role('button',name='Save schedule').click()
        saved_job=visit_saved.value.json()['job']
        assert saved_job['status']=='Scheduled' and saved_job['crew_note']=='Pick up the lockset at the shop.' and saved_job['published_visit_time']=='08:30'
        assert saved_job['published_stop_order']=='1' and len(saved_job['assigned_employee_ids'])==1
        drawer.get_by_text('Schedule saved',exact=True).wait_for()
        drawer.get_by_role('button',name='Close Job Details').click()

        rail.get_by_text('No matching open work.').wait_for()
        search.fill('Harbor Square')
        rail.get_by_label('Work type').select_option('sales_lead')
        card=rail.locator('article').filter(has_text='221 Bay Road')
        card.wait_for()
        assert not page.get_by_role('button',name='Ready to schedule',exact=True).count()
        rail.get_by_role('button',name='Expand Open work',exact=False).click()
        expanded.get_by_role('searchbox').fill('221 Bay')
        expanded.locator('article').filter(has_text='221 Bay Road').get_by_role('button',name='Schedule',exact=True).click()
        picker=page.get_by_role('dialog',name='Choose a date')
        picker.get_by_label('Calendar date').fill('2026-12-05')
        with page.expect_response(lambda r:'/calendar-queue/' in r.url and r.request.method=='PUT') as placed:picker.get_by_text('Save date').click()
        assert placed.value.ok and placed.value.json()['day']=='2026-12-05'
        editor.wait_for()
        assert drawer.get_by_label('Update PDS job status').input_value()=='Sales Lead'
        assert 'Sales Lead #' in drawer.inner_text() and editor.get_by_label('Visit date').input_value()=='2026-12-05'
        assert editor.get_by_label('Notify customer').get_attribute('aria-expanded')=='false'
        drawer.get_by_role('button',name='Close Job Details').click()

        page.get_by_role('button',name='Close Ready to schedule').click()
        rail.get_by_text('No matching open work.').wait_for()
        page.get_by_role('button',name='Next month').click()
        assert page.locator('.cal-dow').count()==6 and rail.is_visible()
        assert 'January' in page.locator('.cal-month').inner_text()
        rail.get_by_role('button',name='Expand Open work',exact=False).click()
        page.locator('.pds-expanded-work').get_by_role('searchbox').wait_for()
        page.get_by_role('button',name='Close Ready to schedule').click()
        page.reload(wait_until='domcontentloaded')
        rail.wait_for()
        rail.get_by_role('button',name='Show more').wait_for()
        page.set_viewport_size(dict(width=390,height=844))
        page.reload(wait_until='domcontentloaded')
        rail.wait_for()
        assert rail.get_attribute('open') is None
        assert rail.evaluate('e=>e.tagName')=='SECTION' and search.is_visible()
        search.fill('Get sign-off')
        rail.locator('article').filter(has_text='Get sign-off').get_by_role('button',name='Schedule',exact=True).click()
        picker.get_by_label('Calendar date').fill('2026-12-10')
        with page.expect_response(lambda r:'/calendar-queue/' in r.url and r.request.method=='PUT') as saved:picker.get_by_text('Save date').click()
        assert saved.value.ok
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
        ctx.close()
        ctx,page=signin('office_admin',1024,768)
        rail=page.locator('.pds-calendar-layout > .pds-calendar-rail')
        rail.get_by_role('button',name='Show more').wait_for()
        aligned()
        assert rail.locator('article[draggable=true]').count()==16
        page.set_viewport_size(dict(width=390,height=844))
        busy=page.locator('.cal-cell[data-date="2026-12-21"]')
        busy.locator('.pds-more-visits:visible').wait_for()
        assert busy.locator('.cal-item:visible').count()>2
        assert rail.get_by_role('searchbox').is_visible() and page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
        if screenshots:
            page.evaluate('window.scrollTo(0,0)')
            page.get_by_text('Request completed',exact=True).first.wait_for(state='hidden',timeout=12000)
            page.screenshot(path=str(screenshots/'PDS-Office-Mobile.png'))
        ctx.close()
        for role in ('lead','tech','hybrid'):
            ctx,page=signin(role)
            rail=page.locator('.pds-calendar-layout > .pds-calendar-rail')
            rail.get_by_role('button',name='Marina Commons',exact=True).wait_for()
            rail.get_by_text('Missing timecard',exact=True).wait_for()
            aligned()
            assert not rail.locator('[draggable=true]').count()
            assert 'First job · 7:30 AM' in rail.inner_text() and 'Flexible order' in rail.inner_text()
            assert page.locator('.cal-dow').count()==7 and ctx.request.get(base+'/pds-scheduling/calendar-queue').status==403
            assert rail.get_by_role('button',name='Valley Center').count()==int(role=='tech')
            assert rail.get_by_text('The shop has your closer ready for pickup.').count()==int(role=='lead')
            if screenshots and role!='hybrid':
                page.screenshot(path=str(screenshots/('PDS-'+('Lead' if role=='lead' else 'Technician')+'-Calendar.png')))
            if role=='tech':
                page.set_viewport_size(dict(width=1024,height=768))
                assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
                assert rail.bounding_box()['y']>=page.locator('.cal-grid').bounding_box()['y']+page.locator('.cal-grid').bounding_box()['height']-1
                row=rail.locator('article').filter(has_text='Ash Street Offices')
                page.once('dialog',lambda d:d.dismiss());row.get_by_text('Didn’t visit').click()
                assert row.is_visible()
                page.once('dialog',lambda d:d.accept())
                with page.expect_response(lambda r:'/paperwork/did-not-visit' in r.url) as done:row.get_by_text('Didn’t visit').click()
                assert done.value.ok
                row.wait_for(state='detached')
                rail.get_by_role('button',name='Marina Commons',exact=True).click()
                page.get_by_text('Job Details',exact=True).last.wait_for()
                page.get_by_role('button',name='Close Job Details').click()
            page.get_by_role('button',name='Standard calendar').click()
            assert page.locator('.cal-dow').count()==7 and not rail.count()
            page.reload(wait_until='domcontentloaded')
            page.get_by_role('button',name='My day view').click()
            rail.get_by_role('button',name='Expand My day',exact=False).click()
            page.locator('.pds649-todo').get_by_role('heading',name='To-Do List',exact=True).wait_for()
            ctx.close()
        assert not errors,errors
        print('Passed office drag/drop and search, 100+ queue paging, Saturday/Sunday placement, layout persistence, mobile task placement, field role isolation, private alerts, stop order, visit opening and paperwork resolution. Prompted for crew on drop, saved the assigned technician, first stop, arrival time and crew note, and kept notifications closed.')
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER,check)
