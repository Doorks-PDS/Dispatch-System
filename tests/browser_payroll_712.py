"""Exercise the PDS payroll and Job Log entry points with synthetic employees."""
import csv
import io
import re
from report_pin_fixture import sample_pin
REPORT_PIN = sample_pin()

from browser_moses_office_662 import FIXTURE_SERVER, run_fixture, sync_playwright
from playwright.sync_api import expect

SERVER = FIXTURE_SERVER.replace("uvicorn.run(app,", """
from app.services import pds_payroll
from datetime import date
pds_payroll.office_today=lambda:date(2026,12,7)
for username, name, role, active in [('taylor','Taylor Field','lead',True),('jamie','Jamie Field','tech',True),
                                     ('casey','Casey Field','hybrid',True),('former','Former Field','lead',False),
                                     ('backoffice','Office Staff','office',True)]:
 s.users_store.create_user(username=username,name=name,role=role,active=active,email=username+'@example.test',password='localtest-only-662',pin='8342')
s.employees_store.create(dict(name='Taylor Field',role='lead'))
s.employees_store.create(dict(name='Directory Only',role='tech'))
s.shared_settings_store.update_all(dict(rollup_profiles={'Taylor Field':{'wage':30},'Jamie Field':{'wage':25},'Former Field':{'wage':20}},pto_bank={'Taylor Field':12,'Office Staff':80}))
s.timecards_store.create(dict(technician_name='Former Field',date='2026-12-07',start_time='07:00',end_time='15:00',supervisor_approved=True))
s.timecards_store.create(dict(technician_name='Casey Field',date='2026-11-30',use_pto=True,pto_hours=4,supervisor_approved=True))
s.timecards_store.create(dict(technician_name='Taylor Field',date='2026-12-07',start_time='08:00',end_time='21:00',double_time_mode='ca_daily',supervisor_approved=True))
s.timecards_store.create(dict(technician_name='Jamie Field',date='2026-12-07',start_time='07:00',end_time='15:00',supervisor_approved=True))
for day in range(1,8):
 s.timecards_store.create(dict(technician_name='Casey Field',date='2026-12-'+str(day).zfill(2),start_time='08:00',end_time='' if day==1 else '08:00',supervisor_approved=False))
job=s.calendar_store.create_job(dict(customer='Sample Warehouse',date='2026-12-07',status='Complete'))
s.calendar_store.add_completion_form(job['id'],dict(date='2026-12-07',technician_name='Taylor Field',door_type='Roll Up',door_location='Loading dock',time_in='07:00',time_out='09:00',tech_notes='Adjusted guides'))
uvicorn.run(app,""")


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=["--no-sandbox"])
        ctx=browser.new_context(viewport={"width":1360,"height":940},accept_downloads=True)
        api=ctx.request
        for path,body in [("login",dict(username="officeqa",password="localtest-only-662")),("login-pin",dict(pin="8341"))]:
            assert api.post(base+"/auth/"+path,data=body).ok
        assert api.get(base+"/pds-office-reports/payroll?start=2026-12-01&end=2026-12-15").status==403
        assert not api.get(base+"/shared-settings").json()["settings"]
        page=ctx.new_page(); errors=[]
        page.on("pageerror",lambda e:errors.append(str(e)))
        page.set_default_timeout(8500);page.goto(base+"/ui")
        def nav(selector):page.locator(selector).evaluate("b=>b.click()")
        def unlock():
            page.get_by_label("Office PIN").fill(REPORT_PIN)
            page.get_by_role("button",name="Unlock",exact=True).click()
        def close():page.locator(".overlay .drawer-close:visible").last.click()
        nav("#navDataCenter");page.locator("[data-tab=payroll]").click();unlock()
        report=page.locator(".pay-report")
        report.get_by_label("Month",exact=True).fill("2026-12")
        report.get_by_label("Period",exact=True).select_option(label="1st–15th")
        t=report.locator(".pay-person").filter(has_text="Taylor Field")
        expect(t.locator('[data-metric=gross]')).to_contain_text("$480.00")
        expect(report.locator('.pay-summary [data-metric=gross]')).to_contain_text("$680.00")
        assert sorted(report.locator('.pay-name').all_text_contents())==['Casey Field','Jamie Field','Jason QA','Office Staff','Taylor Field']
        t.get_by_role('button',name='Taylor Field').click()
        cards=page.locator('.pay-detail').last
        expect(cards).to_contain_text('8:00 AM - 9:00 PM')
        expect(cards).to_contain_text('Sample Warehouse')
        expect(cards).not_to_contain_text('$')
        close()
        office=report.locator('.pay-person').filter(has_text='Office Staff')
        expect(office).to_contain_text('Salary · $0.00/half-month')
        expect(office.locator('[data-metric=rollup]')).to_have_count(0)
        office.get_by_role('button',name=re.compile('Salary ·')).click()
        form=page.locator('.pay-setting')
        form.get_by_label('Effective date').fill('2027-01-01')
        form.get_by_label('Salary per half-month ($)').fill('1800')
        form.get_by_label('Reason').fill('New payroll effective January')
        form.get_by_role('button',name='Save',exact=True).click()
        expect(form).to_have_count(0)
        expect(office).to_contain_text('Salary · $0.00/half-month')
        pending=report.locator('.pay-summary [data-metric=pending]')
        expect(pending).to_have_accessible_name('Awaiting approval · 7')
        pending.click();page.locator('.pay-detail').last.get_by_role('button',name=re.compile('Casey Field')).click()
        expect(page.locator('.pay-detail').last.get_by_role('button',name='Approve',exact=True)).to_have_count(7)
        expect(page.locator('.pay-detail').last).not_to_contain_text('$')
        close();close()
        report.get_by_role('button',name='Timecard hours to check · 1').click()
        page.locator('.pay-detail').last.get_by_role('button',name=re.compile('Casey Field')).click()
        flagged=page.locator('.pay-detail').last
        expect(flagged.get_by_role('button',name='Open timecard')).to_have_count(1)
        expect(flagged).to_contain_text('Check shift and meal times.');close();close()
        summary=report.locator('.pay-summary [data-metric=balance]')
        expect(summary).to_contain_text('92 h')
        summary.click();bank=page.locator('.pay-detail').last
        expect(bank).not_to_contain_text('Used above individual balances');bank.get_by_role('button',name=re.compile('Casey Field')).click()
        detail=page.locator('.pay-detail').last
        expect(detail).to_contain_text('Opening · date needed')
        expect(detail).to_contain_text('0 h · no opening balance entered')
        expect(detail).to_contain_text('Approved PTO used− 0 h')
        close();close()
        with page.expect_download() as dl:report.get_by_role('button',name='Export payroll CSV').click()
        rows=list(csv.DictReader(io.StringIO(dl.value.path().read_text(encoding="utf-8-sig"))))
        assert rows[-1]['Line']=='Company total' and float(rows[-1]['Gross pay'])==680
        assert sum(float(r['Gross pay']) for r in rows[:-1])==680
        assert [r['Employee'] for r in rows]==['Casey Field','Jamie Field','Jason QA','Office Staff','Taylor Field','PDS']
        assert float(rows[-1]['PTO balance hours'])==92 and float(rows[-1]['PTO shortfall hours'])==0
        t.locator('[data-metric=gross]').click()
        detail=page.locator('.pay-detail').last
        expect(detail).to_contain_text("1 h × $30.00 × 2 = $60.00")
        expect(detail).to_contain_text("Second meal unrecorded")
        if screenshots:page.screenshot(path=str(screenshots/'gross-detail.png'))
        expect(detail).to_contain_text('8:00 AM - 9:00 PM')
        detail.get_by_role('button',name='Open timecard').click()
        edit=page.locator('.overlay').last
        expect(edit.get_by_label('Double time calculation')).to_have_count(0)
        dt=edit.get_by_label('Double time hours',exact=True)
        expect(dt).to_have_value('1')
        dt.fill('1.5')
        edit.get_by_role('button',name='Use calculated hours').click()
        expect(dt).to_have_value('1')
        edit.locator('#et_lunch_taken').select_option('yes')
        edit.locator('#et_lunch_start').fill('12:00');edit.locator('#et_lunch_end').fill('12:30')
        expect(edit.get_by_label('Double time hours',exact=True)).to_have_value('0.5')
        edit.get_by_label('Meal status').select_option('taken')
        edit.get_by_label('Second meal start').fill('17:00');edit.get_by_label('Second meal end').fill('17:30')
        expect(edit.get_by_label('Double time hours',exact=True)).to_have_value('')
        expect(edit.locator('.timecard-second-meal small')).to_contain_text('Second meal recorded')
        edit.get_by_role('button',name='Save Changes',exact=True).click()
        expect(page.locator('#et_start')).to_have_count(0)
        expect(detail).to_contain_text('Lunch 12:00 PM - 12:30 PM')
        expect(detail).to_contain_text('Second meal 5:00 PM - 5:30 PM')
        expect(detail).to_contain_text('$420.00');close()
        expect(t.locator('[data-metric=approved]')).to_contain_text('1')
        t.locator('[data-metric=balance]').click();detail=page.locator('.pay-detail').last
        detail.get_by_role('button',name='Set opening balance').click()
        form=page.locator('.pay-setting')
        form.get_by_label('Effective date').fill('2026-11-30')
        form.get_by_label('Balance at end of day (hours)').fill('12')
        form.get_by_label('Reason').fill('Verified starting hours')
        form.get_by_role('button',name='Save',exact=True).click()
        expect(detail).to_contain_text('Opening · Nov 30, 2026')
        detail.get_by_role('button',name='Edit accrual').click()
        form=page.locator('.pay-setting');form.get_by_label("Effective date").fill("2026-12-01")
        form.get_by_label("Hours per credit").fill("2.50");form.get_by_role('button',name='Save',exact=True).click()
        expect(detail).to_contain_text('14.5 h')
        close();t.get_by_role('button',name='$30.00/h',exact=True).click()
        form=page.locator('.pay-setting');form.get_by_label("Effective month").fill("2027-01")
        form.get_by_label("Hourly wage",exact=True).fill("35")
        form.get_by_label("Reason").fill("Annual raise");form.get_by_role('button',name='Save wage',exact=True).click()
        expect(t.get_by_role('button',name='$30.00/h',exact=True)).to_be_visible()
        for width in (1440,1360,1280,1024,390,320):
            page.set_viewport_size({"width":width,"height":940})
            assert report.evaluate("e=>e.scrollWidth<=e.clientWidth+2"),width
            if width>=1000:
                assert report.locator('.pay-tiles [data-metric=approved] span').first.evaluate("e=>e.clientHeight<=parseFloat(getComputedStyle(e).lineHeight)+1")
                assert report.locator('.pay-tiles').first.evaluate("e=>new Set([...e.children].map(b=>b.offsetTop)).size===1")
                if width>=1280:assert report.locator('.pay-tiles').first.evaluate("e=>e.scrollWidth<=e.clientWidth+1")
            if screenshots and width in (1360,390):
                report.locator('.pay-summary').evaluate("e=>e.scrollIntoView({block:'start'})")
                page.screenshot(path=str(screenshots/f'payroll-{width}.png'))
        page.set_viewport_size({"width":1360,"height":940})
        page.locator('.pds-data-center-tabs').get_by_role('button',name=re.compile('Roll Up')).click();unlock()
        roll=page.locator('[data-report-tab=rollup]')
        expect(roll.locator('.rollup-stat').last).to_contain_text('$60.00')
        for label in ['Roll Up jobs','Entries','Total hours','Technicians','Total cost']:
            roll.get_by_role('button',name=re.compile('^'+label)).click()
            drawer=page.locator('.rollup-detail').last
            if label=='Roll Up jobs':
                ticket=drawer.get_by_role('button',name=re.compile('Sample Warehouse'))
                expect(ticket).to_be_visible()
                assert ticket.evaluate("e=>parseFloat(getComputedStyle(e).borderLeftWidth)>=3 && getComputedStyle(e).borderTopStyle==='solid'")
                drawer.get_by_role('button',name=re.compile('Sample Warehouse')).click()
                expect(page.locator('.rollup-detail').last.get_by_role('button',name=re.compile('Open dispatch ticket'))).to_be_visible()
                close()
            if label=='Total cost':
                drawer.get_by_role('button',name=re.compile('Taylor Field')).click()
                tech=page.locator('.rollup-detail').last
                expect(tech).to_contain_text('$60.00')
                tech.get_by_role('button',name=re.compile('Sample Warehouse')).click()
                expect(page.locator('.rollup-detail').last).to_contain_text('7:00 AM - 9:00 AM')
                expect(page.locator('.rollup-detail').last).to_contain_text('2 h × $30.00/h = $60.00')
                close();close()
            close()
        roll.locator('.rollup-entry').first.click()
        expect(page.locator('.rollup-detail').last).to_contain_text('Loading dock');close()
        roll.locator('.rollup-tech').first.click()
        expect(page.locator('.rollup-detail').last).to_contain_text('Total hours');close()
        roll.get_by_role('button',name='Edit Wage').click()
        panel=page.locator('.overlay').last;panel.locator('summary').filter(has_text='Wage history').click()
        expect(panel).to_contain_text('Annual raise');expect(panel).to_contain_text('Jason QA')
        panel.get_by_label('Effective month').fill('2027-02');panel.get_by_label('Hourly wage').fill('37')
        panel.get_by_label('Reason').fill('Lead promotion');panel.get_by_role('button',name='Save wage').click()
        expect(panel.get_by_role('button',name='Save wage')).to_have_count(0)
        jan=api.get(base+'/pds-office-reports/payroll?start=2027-01-01&end=2027-01-15').json()
        feb=api.get(base+'/pds-office-reports/payroll?start=2027-02-01&end=2027-02-15').json()
        assert next(p for p in jan['people'] if p['name']=='Taylor Field')['rate']==35
        person=next(p for p in feb['people'] if p['name']=='Taylor Field')
        assert person['rate']==37 and person['settings']['wage_changes'][-1]['source']=='rollup'
        if screenshots:page.screenshot(path=str(screenshots/'rollup-desktop.png'))
        page.set_viewport_size({"width":390,"height":844})
        assert roll.evaluate("e=>e.scrollWidth<=e.clientWidth+2")
        page.set_viewport_size({"width":1360,"height":940})
        nav('#navEstimateInvoice');page.locator('#pdsBusinessCards').get_by_text('Job Log',exact=True).click()
        log=page.locator('.jl-page');log.get_by_role('button',name='+ New Job').click()
        intake=page.locator('.pds-office-intake')
        intake.locator('#nj_customer').fill('Earlier Fixture');intake.locator('#nj_contact').fill('Original Contact')
        number=intake.locator('#nj_job_number');expect(number).to_have_value(re.compile(r'\d{4}-\d+'))
        ref=number.input_value()
        intake.get_by_role('button',name='Save',exact=True).click();intake.get_by_role('button',name='Save to Open Work').click()
        target=log.get_by_role('button',name=ref,exact=True);target.click()
        page.locator('.overlay').last.get_by_role('button',name='Edit',exact=True).click()
        editor=page.locator('.overlay').last
        editor.locator('#ej_customer').fill('Replacement Fixture');editor.locator('#ej_customer').press('Tab')
        editor.locator('#ej_contact').fill('Replacement Contact')
        expect(editor.get_by_role('button',name='Delete',exact=True)).to_have_count(0)
        editor.get_by_role('button',name='Save',exact=True).click()
        expect(log).to_contain_text('Replacement Fixture');expect(log).to_contain_text('Replacement Contact')
        leave=api.post(base+'/timeoff',data={"employee_name":"Jamie Field","start_date":"2026-12-04","end_date":"2026-12-04",
                                             "use_pto":True,"pto_hours":3,"status":"pending"})
        assert leave.ok and leave.json()["item"]["pto_hours"]==3
        assert api.put(base+'/timeoff/'+leave.json()['item']['id'],data={"status":"approved"}).ok
        verified=api.get(base+'/pds-office-reports/payroll?start=2026-12-01&end=2026-12-15').json()
        jamie=next(p for p in verified["people"] if p["name"]=="Jamie Field")
        assert jamie["totals"]["gross"]==275 and jamie["totals"]["used"]==3
        assert not errors,errors
        print('PASS payroll gross, source ticket, two meals, double time, approval, PTO credit, historical raise, CSV, Roll Up and Job Log create/edit on desktop and phone.')
        browser.close()


if __name__=="__main__":run_fixture("import os\nos.environ['PDS_OFFICE_REPORT_PIN']="+repr(REPORT_PIN)+"\n"+SERVER,check)
