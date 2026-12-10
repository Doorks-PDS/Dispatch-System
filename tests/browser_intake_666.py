"""Create tickets and tasks using the actual New Intake form on an isolated server."""
from playwright.sync_api import sync_playwright

from browser_calendar_664 import SERVER
from browser_moses_office_662 import run_fixture

REGISTER = """
from app.routers import pds_calendar_queue
pds_calendar_queue.office_today=paperwork.office_today
s.calendar_store.create_job({'customer':'Foresight Sports','job_number':'1126-44','date':'2026-11-11'})
orders=Path(s.data_dir)/'pds_purchase_orders'/'records.json'
rows=json.loads(orders.read_text())
rows.append(dict(id='qa-order',po_number='PO-00882',vendor='QA Supply',status='Ordered',total='98.75',customer='Harbor Square Properties'))
orders.write_text(json.dumps(rows))
"""


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        context=browser.new_context(viewport={'width':1440,'height':950})
        http=context.request
        assert http.post(base+'/auth/login',data={'username':'officerailqa','password':'localtest-only-662'}).ok
        assert http.post(base+'/auth/login-pin',data={'pin':'8341'}).ok
        page=context.new_page()
        errors=[]
        page.on('pageerror',lambda err:errors.append(str(err)))
        page.goto(base+'/ui')
        def new(kind):
            page.get_by_role('button',name='New Intake',exact=True).click()
            page.get_by_role('button',name=kind,exact=True).click()
            return page.locator('.pds-office-intake')
        def create(card, unscheduled=False):
            with page.expect_response(lambda r:r.url.endswith('/calendar/jobs') and r.request.method=='POST') as reply:
                card.get_by_role('button',name='Save',exact=True).click()
                if unscheduled:
                    prompt=card.get_by_role('group',name='Schedule this visit?')
                    assert prompt.locator('xpath=following-sibling::*[1]').get_by_role('button',name='Save',exact=True).count()==1
                    prompt.get_by_role('button',name='Save to Open Work').click()
            data=reply.value.json()
            assert reply.value.ok,data
            card.wait_for(state='detached')
            return data['job']
        def queue(term):
            return http.get(base+'/pds-scheduling/calendar-queue',params={'q':term}).json()['items']
        card=new('New Dispatch')
        card.locator('#nj_customer').fill('Open Intake Fixture')
        page.wait_for_function("document.querySelector('#nj_job_number')?.value")
        open_number=card.locator('#nj_job_number').input_value()
        assert card.locator('#nj_job_number').evaluate('el=>el.readOnly')
        assert card.locator('#nj_date').input_value()==''
        assert http.post(base+'/auth/logout').ok
        page.evaluate("window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true}))")
        shield=page.get_by_role('dialog',name='Tablet session')
        shield.get_by_text('Your session expired.',exact=False).wait_for(timeout=5000)
        shield.get_by_label('Password',exact=True).fill('localtest-only-662')
        shield.get_by_role('button',name='Sign in',exact=True).click()
        shield.get_by_label('Staff PIN',exact=True).fill('8341')
        shield.get_by_role('button',name='Verify PIN').click()
        shield.wait_for(state='hidden',timeout=5000)
        assert card.locator('#nj_job_number').input_value()==open_number
        def preferences(form):
            form.get_by_text('Technician preferences',exact=True).click()
            for name in ['Morgan Field · lead','Parker Field · hybrid','Avery Field · tech']:
                form.get_by_role('button',name=name,exact=True).click()
            form.get_by_role('button',name='2. Parker Field · hybrid',exact=True).click()
            assert form.get_by_role('button',name='2. Avery Field · tech',exact=True).count()==1
            form.get_by_label('Required staffing').select_option('crew')
            form.get_by_label('Total people including lead').fill('3')
        preferences(card)
        opened=create(card, unscheduled=True)
        def verify_preferences(job):
            setting=http.get(base+'/pds-scheduling/dispatch-ranks/'+job['id']).json()
            names={p['id']:p['name'] for p in setting['roster']}
            assert [names[uid] for uid in setting['ranked']]==['Morgan Field','Avery Field'] and setting['crew_size']==3
            assert 'technician_preferences' not in job
        verify_preferences(opened)
        assert not opened.get('date')
        assert queue(open_number)[0]['id']==opened['id']
        card=new('New Sales Lead')
        card.locator('#nj_customer').fill('Marina Intake')
        card.get_by_role('button',name='Save',exact=True).click()
        page.get_by_role('button',name='Choose a date').click()
        card.get_by_label('Visit date',exact=True).fill('2026-12-09')
        card.get_by_label('Avery Field',exact=True).check()
        card.get_by_label('Morgan Field',exact=True).check()
        card.get_by_label('Jamie Office',exact=True).check()
        card.get_by_label('Taylor Office',exact=True).check()
        card.get_by_label('Stop order (optional)').fill('1')
        card.get_by_label('Arrival time (optional)').fill('08:15')
        card.get_by_label('Crew note (optional)').fill('Meet at the west lobby.')
        if screenshots:page.screenshot(path=str(screenshots/'PDS-Scheduled-Intake.png'))
        preferences(card)
        lead=create(card)
        verify_preferences(lead)
        assert lead['kind']=='sales_lead' and lead['status']=='Scheduled' and lead['job_number'].isdigit()
        assert len(lead['assigned_employee_ids'])==4 and lead['crew_note']=='Meet at the west lobby.'
        assert lead['published_stop_order']=='1' and lead['published_visit_time']=='08:15' and not queue('Marina Intake')
        card=new('New Dispatch')
        card.locator('#nj_customer').fill('Harbor Square Properties')
        page.wait_for_function("document.querySelector('#nj_job_number')?.value")
        parts_number=card.locator('#nj_job_number').input_value()
        assert card.locator('#nj_job_number').evaluate('el=>el.readOnly')
        card.locator('#nj_po').fill('CUSTOMER-21')
        card.get_by_label('Status',exact=True).select_option('Parts on Order')
        card.get_by_label('Supplier / PDS PO # (optional)').fill('PO-00882')
        card.get_by_label('Link this existing PDS').check()
        if screenshots:page.screenshot(path=str(screenshots/'PDS-Parts-Intake.png'))
        parts=create(card)
        assert parts['po_number']=='CUSTOMER-21' and parts['parts_order']['po_number']=='PO-00882' and queue(parts_number)[0]['id']==parts['id']
        po=next(r for r in http.get(base+'/pds-purchase-orders').json()['items'] if r.get('id')=='qa-order')
        assert po['job_id']==parts['id'] and po['work_order_number']==parts_number and po['total']=='98.75'
        for day in ['', '2026-12-09']:
            title='Intake task '+(day or 'undated')
            new('New Task')
            dlg=page.get_by_role('dialog',name='New task')
            dlg.get_by_label('Task',exact=True).fill(title)
            assert not dlg.get_by_label('Date (optional)',exact=True).input_value()
            if day:
                dlg.get_by_label('Date (optional)',exact=True).fill(day)
                dlg.get_by_label('Time (optional)').fill('14:30')
                dlg.get_by_label('Assigned to').select_option(label='Avery Field')
                dlg.get_by_label('Related job # (optional)').fill(open_number)
            with page.expect_response(lambda r:r.url.endswith('/paperwork/tasks') and r.request.method=='POST') as reply:
                dlg.get_by_role('button',name='Save task').click()
            assert reply.value.ok,reply.value.text()
            task=reply.value.json()
            assert task['date']==day and bool(queue(title))==bool(not day)
            if day:assert task['time']=='14:30' and task['job_id']==opened['id']
            dlg.wait_for(state='detached')
        page.locator('#workspaceMosesBubble').click()
        panel=page.locator('#workspaceMosesPanel')
        def say(message):
            panel.locator('#mosesChatMessage').fill(message)
            with page.expect_response(lambda r:'/doorks-assistant/chat' in r.url) as response:
                panel.get_by_role('button',name='Send message',exact=True).click()
            data=response.value.json()
            print(message,'→',data['answer'],flush=True)
            return data
        draft=say('Hey Moses, create a task to pick up closer arms, leave it unscheduled')
        assert draft['task_decision'] and 'Open work' in draft['answer'] and not queue('closer arms')
        assert 'in Open work' in say('yes confirm')['answer']
        assert len(queue('closer arms'))==1
        review=say("Move the four Saint sports job number 1126–44 Today's date")
        assert review.get('task_decision') and 'Foresight Sports' in review['answer'] and '2026-11-11' in review['answer']
        assert 'Canceled' in say('Cancel this task')['answer']
        assert not errors,errors
        print('Passed intake through the browser: open dispatch, sales lead scheduled with field and office staff, linked PO and separate customer reference, undated task and timed assigned task.')
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run(',REGISTER+'\nuvicorn.run('),check)
