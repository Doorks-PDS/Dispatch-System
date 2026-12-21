"""Exercise recording, transcription, filling the form and reopening its saved data."""
import re
from playwright.sync_api import sync_playwright,expect
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture

WORDS="Arrived on site and went to the rear fire exit. The door would not open fully because the brush sweep was obstructing it."
FINDING="Inspected the rear fire exit. The brush sweep obstructed the door and prevented it from opening fully."


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox','--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream'])
        ctx=browser.new_context(permissions=['microphone'],is_mobile=True,has_touch=True,device_scale_factor=3,viewport={'width':390,'height':840})
        api=ctx.request
        assert api.post(base+'/auth/login',data=dict(username='documentqa',password=TEST_PASSWORD)).ok
        assert api.post(base+'/auth/login-pin',data=dict(pin=TEST_PIN)).ok
        p=ctx.new_page()
        p.set_default_timeout(8000)
        p.on('dialog',lambda d:d.accept())
        p.route('**/moses/transcribe',lambda route:route.fulfill(json={'text':WORDS+(' Allow an hour for the return visit.' if rec else '')}))
        for kind in ['sales_lead','dispatch']:
            rec=kind=='sales_lead'
            title='Recommendation Form' if rec else 'Completion Form'
            response=api.post(base+'/calendar/jobs',data=dict(customer='Dictation '+kind,contact='Test Contact',address='55 Example Way',kind=kind,date='2026-12-11'))
            assert response.ok,response.text()
            job=response.json()['job']
            p.route('**/moses/form-assist',lambda route:route.fulfill(json={'fields':{'work_performed':FINDING,'recommendations':''}}) if rec else route.fulfill(status=503,json={'detail':'Unavailable'}))
            p.goto(base+'/ui')
            p.locator('#pdsMenuToggle').click()
            p.locator('#navAllJobs').click()
            p.locator('.jobrow').filter(has_text=job['customer']).first.click()
            p.get_by_role('button',name=title,exact=True).click()
            if not rec:p.locator('.drawer').last.get_by_role('button',name='Complete',exact=True).click()
            form=p.locator('.drawer').last
            form.locator('summary.pds-moses-tool').first.click()
            source=form.get_by_label('Voice transcript')
            source.focus()
            assert source.evaluate('e=>parseFloat(getComputedStyle(e).fontSize)>=16')
            assert p.evaluate('document.documentElement.scrollWidth<=innerWidth+1 && visualViewport.scale===1')
            form.get_by_role('button',name='Start recording',exact=True).click()
            stop=form.get_by_role('button',name=re.compile('^Stop recording',re.I))
            expect(stop).to_be_visible()
            p.wait_for_timeout(1200)
            with p.expect_response(lambda r:r.url.endswith('/moses/form-assist')):
                stop.click()
            target=form.locator('#cf_lead_recs' if rec else '#cf_tech_notes')
            expect(target).to_have_value(FINDING if rec else WORDS)
            form.locator('#cf_tech').select_option(index=1)
            form.locator('#cf_door_type').select_option('Man Door')
            for label,value in [('Time in','815'),('Time out','930')]:
                form.get_by_label(label,exact=True).fill(value)
                form.get_by_role('button',name=label+' AM',exact=True).click()
            if rec:expect(form.locator('#cf_lead_time')).to_have_value('1 hour')
            for tick in form.locator('input[id^="cf_confirm_"]').all():tick.check()
            if rec:expect(form.locator('#cf_ready')).to_have_value('yes')
            form.get_by_role('button',name='Save Form',exact=True).click()
            expect(form.locator('#cf_form_date')).to_have_count(0)
            saved=api.get(base+'/calendar/jobs/'+job['id']).json()['job']['completion_forms'][-1]
            assert saved['recommendations' if rec else 'tech_notes']==(FINDING if rec else WORDS)
            if rec:
                assert saved['time_required']=='1 hour' and saved['ready_to_quote'] is True
                brief=api.post(base+'/calendar/jobs/'+job['id']+'/document-brief',data={'selection':None})
                assert brief.ok,brief.text()
                assert any(f['estimated_time']=='1 hour' for f in brief.json()['forms'])
            p.unroute('**/moses/form-assist')
            print(title+' persisted the recorded finding.',flush=True)
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER,check)
