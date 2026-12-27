"""Exercise corrected forms and the office document panels with real wheel scrolling."""
import re
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN, open_blank_document
from browser_moses_office_662 import run_fixture


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        context=browser.new_context(viewport={'width':1360,'height':780})
        api=context.request
        assert api.post(base+'/auth/login',data={'username':'documentqa','password':TEST_PASSWORD}).ok
        assert api.post(base+'/auth/login-pin',data={'pin':TEST_PIN}).ok
        page=context.new_page()
        page.set_default_timeout(20000)
        page.set_default_navigation_timeout(60000)
        expect.set_options(timeout=20000)
        def panel_scroll(selector):
            target=page.locator(selector).last
            expect(target).to_be_visible()
            y=page.evaluate('scrollY')
            page.mouse.move(25,380)
            page.mouse.wheel(0,2040)
            page.wait_for_timeout(180)
            assert abs(page.evaluate('scrollY')-y)<2
            assert abs(page.locator('.topbar').bounding_box()['y'])<2
            target.hover()
            page.mouse.wheel(0,2100)
            page.wait_for_timeout(180)
            assert abs(page.evaluate('scrollY')-y)<2
            assert abs(page.locator('.topbar').bounding_box()['y'])<2

        for kind in ('dispatch','sales_lead'):
            label='QA '+kind
            form={'id':'paperwork','technician_name':'Document QA','date':'2026-12-31','door_type':'Roll Up',
                  'door_location':'Rear entry','time_in':'08:00','time_out':'09:00',
                  'form_kind':'completion' if kind=='dispatch' else 'recommendation','status_update':'Dispatch'}
            if kind=='dispatch':form['tech_notes']='Adjusted the roller.'
            else:form['recommendations']='Replace the damaged guide rollers at the rear entry.'
            resp=api.post(base+'/calendar/jobs',data={'customer':label,'contact':'Site Contact','phone':'555-0100','date':'2026-12-12','kind':kind,'address':'123 Sample St','job_notes':'Inspect rear entry'})
            assert resp.ok,resp.text()
            job=resp.json()['job']
            url=base+'/calendar/jobs/'+job['id']
            assert api.put(url,data={'completion_forms':[form],'status':'Quote'}).ok
            page.goto(base+'/ui')
            page.locator('#navAllJobs').click()
            page.locator('.jobrow').filter(has_text=label).first.click()
            page.get_by_role('button',name='Edit Form',exact=True).click()
            expect(page.locator('#ef_date')).to_have_value('2026-12-31')
            page.locator('#ef_date').fill('2027-01-02')
            for key in ('review','signoff','checkin'):
                page.locator('#ef_confirm_'+key).check()
            with page.expect_response(lambda r:r.request.method=='PUT' and '/completion/paperwork' in r.url) as result:
                page.get_by_role('button',name='Save Changes',exact=True).click()
            assert result.value.ok,result.value.text()
            updated=api.get(url).json()['job']
            assert updated['completion_forms'][0]['date']=='2027-01-02' and updated['status']=='Quote'
            page.get_by_role('button',name='Edit Form',exact=True).click()
            expect(page.locator('#ef_date')).to_have_value('2027-01-02')
            page.locator('.drawer-close:visible').last.click()
            if kind=='sales_lead':
                page.get_by_role('button',name='Estimate',exact=True).last.click()
                expect(page.locator('#doc_work')).to_have_value(re.compile('guide rollers',re.I))
                panel_scroll('.billing-drawer .drawer-bd')
        for kind,selector in [('invoice','.billing-drawer .drawer-bd'),('purchase_order','#upoEditor')]:
            page.goto(base+'/ui')
            page.locator('#navEstimateInvoice').click()
            if kind=='purchase_order':
                orders=page.locator('#pdsBusinessCards').get_by_text('Purchase Orders',exact=True)
                expect(orders).to_be_visible()
                # Hold the job lookup so we can verify that an early click cannot be lost.
                pending=[]
                page.route('**/calendar/jobs?limit=5000',lambda route:pending.append(route),times=1)
                orders.click()
                new=page.locator('#upoNew')
                receiving=page.locator('#upoReceiving')
                expect(new).to_be_disabled()
                expect(receiving).to_be_disabled()
                assert len(pending)==1
                pending.pop().continue_()
                expect(new).to_be_enabled()
                expect(receiving).to_be_enabled()
                new.click()
            else:
                open_blank_document(page,kind)
            panel_scroll(selector)
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER,check)
