"""Local end-to-end office delivery. The fixture replaces the outbound mail transport."""
from browser_document_integrity_719 import open_blank_document
from playwright.sync_api import sync_playwright, expect
from browser_billing_workflow_677 import SERVER, SETUP
from browser_moses_office_662 import run_fixture

SEED = """
os.environ['PDS_SCHEDULE_EMAIL_SEND_ENABLED']='true'
ids=[]
for short in ['Ivy','Max']:
    name=short+' Example'
    uid=s.users_store.create_user(username=short,email=short.lower()+'@example.test',name=name,role='tech',
        password='local-only-679-test',pin='3740',active=True)
    employee=s.employees_store.create(dict(name=name,email=short.lower()+'@example.test',role='tech'))
    ids.append(employee['id'])
s.calendar_store.update_job(job['id'],dict(status='Dispatch'))
visit=s.calendar_store.create_job(dict(kind='dispatch',customer='Crew Fixture',date='2026-12-07',status='Scheduled'))
s.calendar_store.update_job(visit['id'],dict(assigned_employee_ids=ids,published_stop_order=1))
solo=s.calendar_store.create_job(dict(kind='dispatch',customer='Solo Fixture',date='2026-12-07',status='Scheduled'))
s.calendar_store.update_job(solo['id'],dict(assigned_employee_ids=ids[:1],published_stop_order=2))
"""

def check(base,chrome,screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        office=browser.new_context(viewport={'width':1100,'height':850})
        assert office.request.post(base+'/auth/login',data=dict(username='officeqa',password='localtest-only-662')).ok
        assert office.request.post(base+'/auth/login-pin',data={'pin':'8341'}).ok
        p=office.new_page()
        p.set_default_timeout(20000)
        p.set_default_navigation_timeout(60000)
        expect.set_options(timeout=20000)
        p.on('dialog',lambda d:d.accept())
        for kind in ('invoice','estimate'):
            p.goto(base+'/ui')
            p.get_by_role('button',name='Business Hub',exact=False).first.click()
            open_blank_document(p, kind)
            p.locator('#doc_customer').fill('Billing Fixture')
            p.locator('#doc_work').fill('Main entrance inspection.')
            p.locator('#doc_completed_by').select_option(label='Office Tester')
            p.locator('#doc_tax_rate_select').select_option('7.75')
            p.locator('#doc_terms').select_option('Net 30')
            p.locator('#part_lookup').fill('TEST668')
            p.get_by_role('option',name='TEST668',exact=False).click()
            p.locator('#doc_save_email').click()
            if kind=='estimate':
                freight=p.get_by_role('dialog',name='Review estimate',exact=True)
                freight.get_by_role('button',name='Continue without freight',exact=False).click()
            box=p.get_by_role('dialog',name='Review PDS document email')
            expect(box.locator('textarea').first).to_have_value('contact@example.test')
            if kind=='invoice':
                box.get_by_label('I confirmed the invoice recipient',exact=False).check()
            with p.expect_response(lambda r:r.url.endswith('/decision')) as reply:
                box.get_by_role('button',name='Send email',exact=True).click()
            assert reply.value.json()['status_sync']=='not_applicable'
            expect(box.get_by_role('status').first).to_contain_text('Email accepted.')
            print(kind, 'generated without a job and sent to the local mail capture',flush=True)
        p.goto(base+'/ui')
        rail=p.locator('.pds-calendar-rail')
        amount=rail.get_by_role('button',name='View estimate',exact=False).first
        with p.expect_response(lambda r:'/documents/download/RE00677.pdf' in r.url) as pdf:
            amount.click()
        assert pdf.value.ok and 'application/pdf' in pdf.value.headers['content-type']
        assert office.request.get(pdf.value.url).body().startswith(b'%PDF')
        p.locator('.drawer-close').last.click()
        rail.get_by_role('button',name='Billing Fixture',exact=True).click()
        move=p.get_by_role('button',name='Move to Open Work')
        assert move.evaluate("(b)=>b.parentNode.contains(document.querySelector('[aria-label=\"Update PDS job status\"]')) && b.getBoundingClientRect().top < [...b.parentNode.querySelectorAll('button')].find(e=>e.textContent==='Save date').getBoundingClientRect().top")
        p.get_by_role('button',name='Close Job Details').click()
        p.get_by_role('button',name='All Jobs',exact=False).first.click()
        p.locator('.jobrow').filter(has_text='Crew Fixture').locator('.jobrow-name').click()
        p.get_by_role('button',name='Scheduler',exact=True).click()
        ticket=p.locator('.pds-visit-editor')
        notify=ticket.get_by_role('button',name='Notify technicians')
        notify.click()
        picker=ticket.locator('.pds-reminder-picker')
        expect(picker.get_by_label('Message for the assigned crew')).to_be_visible()
        assert picker.locator('select,details').count()==0
        picker.get_by_role('button',name='Email',exact=True).click()
        picker.get_by_label('Message for the assigned crew').fill('Ticket crew note')
        expect(picker.get_by_role('button',name='Send 2 emails')).to_be_enabled()
        with p.expect_response(lambda r:r.url.endswith('/staff/remind')) as ticket_send:
            picker.get_by_role('button',name='Send 2 emails').click()
        assert sum(r['status']=='Submitted' for r in ticket_send.value.json()['results'])==2
        notify.click()
        expect(picker.get_by_label('Message for the assigned crew')).to_be_hidden()
        print('Sent from the dispatch ticket to both staff through its Notify technicians button.',flush=True)
        p.goto(base+'/ui');p.locator('#navMyAssignments').click()
        review=p.get_by_role('dialog',name='Review crew schedules')
        # The launch button includes the current dispatch date on both screens.
        p.locator('.pds-day-reminders .crew-review-launch').click()
        expect(review).to_be_visible()
        review.get_by_role('button',name='Close',exact=True).click()
        expect(review).to_be_hidden()
        p.get_by_role('button',name='Weekly Dispatch Scheduler').click()
        p.locator('.pds-week-shell .crew-review-launch').click()
        review.locator('input[type=date]').fill('2026-12-07')
        assert review.locator('select,details').count()==0
        for customer,note in [('Crew Fixture','Load the door together'),('Solo Fixture','Collect the closer')]:
            card=review.locator('.crew-stop-card').filter(has_text=customer)
            expect(card).to_contain_text('Ivy Example')
            if customer=='Crew Fixture':
                expect(card).to_contain_text('Max Example')
            else:
                expect(card).not_to_contain_text('Max Example')
            card.get_by_role('button',name='Add note').click()
            card.get_by_role('textbox').fill(note)
        review.get_by_role('button',name='Recipients & individual notes',exact=False).click()
        review.get_by_label('Note for Ivy Example',exact=True).fill('Pick up hinges')
        review.get_by_label('Note for Max Example',exact=True).fill('Meet manager')
        review.get_by_role('button',name='Preview messages',exact=True).click()
        for name,note,other in [('Ivy','Pick up hinges','Meet manager'),('Max','Meet manager','Pick up hinges')]:
            message=review.locator('.crew-message').filter(has_text=name+' Example')
            message.get_by_role('button').click()
            expect(message.locator('pre')).to_contain_text(note)
            expect(message.locator('pre')).not_to_contain_text(other)
            expect(message.locator('pre')).to_contain_text('Load the door together')
            assert ('Collect the closer' in message.locator('pre').inner_text())==(name=='Ivy')
        if screenshots:
            p.set_viewport_size(dict(width=390,height=844))
            assert review.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
            p.screenshot(path=str(screenshots/'Crew-schedule-review.png'))
        with p.expect_response(lambda r:r.url.endswith('/staff/remind')) as batch:
            review.get_by_role('button',name='Send 2 emails').click()
        assert [r['status'] for r in batch.value.json()['results']].count('Submitted')==2
        print('Opened the priced estimate and sent both individualized schedule previews together locally.',flush=True)
        browser.close()

if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run',SETUP+SEED+'\nuvicorn.run'),check)
