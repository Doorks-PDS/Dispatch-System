"""Mobile voice corrections and an estimate brief against a local, disposable server."""
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture
from playwright.sync_api import expect, sync_playwright


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':390,'height':844},is_mobile=True,has_touch=True)
        api=ctx.request
        assert api.post(base+'/auth/login',data=dict(username='documentqa',password=TEST_PASSWORD)).ok
        assert api.post(base+'/auth/login-pin',data=dict(pin=TEST_PIN)).ok
        response=api.post(base+'/calendar/jobs',data=dict(customer='Fixture Hand-Off',contact='Site Contact',
                         address='5 Test Way',kind='sales_lead',date='2026-12-14'))
        assert response.ok
        job=response.json()['job']
        p=ctx.new_page()
        errors=[]
        p.on('pageerror', lambda e:errors.append(str(e)))
        p.on('dialog',lambda d:d.accept())
        p.set_default_timeout(10000)
        p.route('**/moses/form-assist',lambda route:route.fulfill(json={'fields':{
            'work_performed':'Found excessive play in the rear hinge.', 'time_required':'2.5 hours · two techs',
            'parts_required':'Stainless hinge','door_location':'Rear'}}))
        p.goto(base+'/ui')
        p.locator('#pdsMenuToggle').click()
        p.locator('#navAllJobs').click()
        p.locator('.jobrow').filter(has_text=job['customer']).first.click()
        p.get_by_role('button',name='Recommendation Form',exact=True).click()
        form=p.locator('.drawer').last
        form.locator('summary.pds-moses-tool').first.click()
        words=form.get_by_label('Voice transcript')
        labor=form.locator('#cf_lead_time')
        parts=form.locator('#cf_lead_parts')
        def organize(text):
            words.fill(text)
            button=form.get_by_role('button',name='Complete form with Moses',exact=True)
            with p.expect_response(lambda r:r.url.endswith('/moses/form-assist')):
                button.click()
            expect(button).to_be_enabled()
        notes='Check the rear hinge. Need 15-20 inch plates. Allow two techs for two and a half hours.'
        start,end=form.locator('#cf_time_in'),form.locator('#cf_time_out')
        organize(notes)
        expect(start).to_have_value('')
        expect(end).to_have_value('')
        expect(labor).to_have_value('2.5 hours · two techs')
        organize('Time in eight fifteen am, time out nine thirty am. '+notes)
        expect(start).to_have_value('08:15')
        expect(end).to_have_value('09:30')
        organize('Worked 8:30am to 9:45am. '+notes)
        expect(start).to_have_value('08:30')
        expect(end).to_have_value('09:45')
        form.get_by_label('Time out',exact=True).fill('1015')
        form.get_by_label('Time out AM',exact=True).click()
        parts.fill('')
        labor.fill('')
        organize('Worked 9am to noon. '+notes)
        expect(start).to_have_value('08:30')
        expect(end).to_have_value('10:15')
        expect(labor).to_have_value('')
        expect(parts).to_have_value('')
        labor.fill('2.5 hours · two techs')
        form.locator('#cf_tech').select_option(index=1)
        form.locator('#cf_door_type').select_option('Man Door')
        for tick in form.locator('input[id^="cf_confirm_"]').all():tick.check()
        form.get_by_role('button',name='Save Form',exact=True).click()
        expect(form.locator('#cf_form_date')).to_have_count(0)
        url=base+'/calendar/jobs/'+job['id']
        saved,=api.get(url).json()['job']['completion_forms']
        assert (saved['time_in'],saved['time_out'],saved['time_required'])==('08:30','10:15','2.5 hours · two techs')
        assert not saved.get('parts_required')
        brief=api.post(url+'/document-brief',data={'selection':None})
        assert brief.ok and any(row['estimated_time']==saved['time_required'] for row in brief.json()['forms'])
        assert not errors,errors
        browser.close()
        print('Corrected clocks, editable parts and mixed return allowance persisted to recommendation and office brief.')


if __name__=='__main__':
    run_fixture(SERVER,check)
