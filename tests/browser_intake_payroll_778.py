"""Exercise provider intake, PDF drop, email paste, and payroll with local fixtures."""
import base64
import re
from report_pin_fixture import sample_pin
REPORT_PIN = sample_pin()

from playwright.sync_api import expect, sync_playwright
from browser_moses_office_662 import run_fixture
from browser_document_integrity_719 import SERVER, CENTER_PIN, TEST_PIN, TEST_PASSWORD
from test_dispatch_files_708 import pdf

SCOPE='Replace the existing door closer on the rear kitchen 4x9 foot hollow metal door at Example Cafe. Furnish and install one heavy-duty surface-mounted door closer. Remove old closer and install new unit.'
SEED = '''
from types import SimpleNamespace
import json, os, httpx
from app.routers import dispatch_ai, pds_moses_center as center
from app.services import pds_payroll
from datetime import date
s=app.state
s.users_store.create_user(username='browsertime',name='Weekend Tester',role='tech',active=True,email='weekend@example.test',password='localtest-only-778',pin='8342')
s.shared_settings_store.update_all({'rollup_profiles':{'Weekend Tester':{'wage':20}}})
s.timecards_store.create(dict(technician_name='Weekend Tester',date='2026-12-12',start_time='08:00',end_time='13:15'))
s.timeoff_store.record_sick('','Weekend Tester','2026-12-14','2026-12-14','qa',approved=True)
pds_payroll.office_today=lambda:date(2026,12,14)
req=SimpleNamespace(app=app,state=SimpleNamespace())
body="""Facilities Example dispatched a Work Order. Accept or decline the work order.
* Service location: Example Store
100 Example St
* Problem description: Repair the rear lock.
* NTE: 400 USD
* Priority: 24 hours
Accept<https://example.officetrax.com/work/accept>
Decline<https://example.officetrax.com/work/decline>"""
center.store(req,center.Input(sender='desk@example.test',subject='Dispatch from Facilities Example for 22 Example Store',body=body),'qa-work',auto_route=True)
center.store(req,center.Input(sender='reader@example.test',subject='Fixture question',body='Could someone call me?'),'qa-question',auto_route=True)
item=center.store(req,center.Input(sender='buyer@example.test',subject='Need an estimate for the rear door',body='Please install replacement hardware.'),'qa-estimate',auto_route=True)
with center.database(req) as db:
    record=json.loads(db.execute('SELECT data FROM cases WHERE id=?',(item,)).fetchone()[0])
    record.update(customer='Example buyer',kind='Estimate request',routing_pending=False,scope='Please install replacement hardware.')
    record.pop('prepared_estimate',None)
    db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(record),item))
from app.services import pds_estimate_intake
pds_estimate_intake._ai_document_description=lambda source:''
client=httpx.AsyncClient
def respond(req):
    inputs=json.loads(req.content)['input'][0]['content']
    if not any(part.get('type')=='input_file' and part['file_data'].startswith('data:application/pdf;base64,') for part in inputs):
        assert 'Pasted PO 615' in inputs[0]['text']
    parsed=dict(customer='Example Co',address='100 Example St',po_number='615',estimate_number='RE00615',job_notes=SCOPE)
    return httpx.Response(200,json={'output':[{'content':[{'type':'output_text','text':json.dumps(parsed)}]}]})
dispatch_ai.httpx=SimpleNamespace(AsyncClient=lambda **kw:client(transport=httpx.MockTransport(respond),**kw),HTTPError=httpx.HTTPError)
os.environ['OPENAI_API_KEY']='local-placeholder'
'''


def check(base, chrome, _):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        session=browser.new_context(viewport={'width':1280,'height':900})
        api=session.request
        for path,body in [('login',{'username':'documentqa','password':TEST_PASSWORD}),('login-pin',{'pin':TEST_PIN})]:
            assert api.post(base+'/auth/'+path,data=body).ok
        assert api.post(base+'/pds-moses-center/unlock',data={'pin':CENTER_PIN}).ok
        page=session.new_page();page.set_default_timeout(8000);errors=[]
        page.on('pageerror',lambda error:errors.append(str(error)))
        page.goto(base+'/ui')
        expect(page.locator('[data-workspace-page="Calendar"]')).to_be_visible()
        page.locator('#navReceptionist').click()
        expect(page.get_by_role('heading',name='Inbox',exact=True)).to_be_visible()
        expect(page.locator('.moses-case').filter(has_text='Facilities Example')).to_be_visible()
        quote=page.locator('.moses-inquiry-ticket').filter(has_text='Need an estimate for the rear door')
        quote.get_by_role('button',name='Draft estimate',exact=True).click()
        question=page.get_by_label('Which hardware and quantities should PDS include?')
        expect(question).to_be_visible()
        question.fill('Install two customer-supplied door closers.')
        page.get_by_role('button',name='Use scope in estimate').click()
        editor=page.locator('.billing-editor:visible')
        expect(editor.locator('#doc_work')).to_have_value(re.compile('customer-supplied door closers',re.I))
        expect(editor.locator('#doc_customer')).to_have_value('Example buyer')
        sidebar=page.locator('#pdsSidebar')
        assert sidebar.evaluate("node=>getComputedStyle(node).overflowY")== 'auto'
        page.goto(base+'/ui')
        expect(page.locator('[data-workspace-page="Calendar"]')).to_be_visible()
        page.locator('#navReceptionist').click()
        page.locator('.moses-case').filter(has_text='Facilities Example').click()
        drawer=page.locator('.moses-intake').last
        expect(drawer.get_by_label('Scope',exact=True)).to_have_value('Repair the rear lock.')
        drawer.get_by_role('button',name='I accepted with provider · review job').click()
        expect(drawer).to_contain_text('Office confirmed provider acceptance')
        drawer.get_by_role('button',name='Create dispatch job',exact=True).click()
        expect(drawer.get_by_role('button',name=re.compile(r'Open job \d'))).to_be_visible()
        page.locator('.drawer-close:visible').last.click()

        page.locator('.moses-case').filter(has_text='Fixture question').click()
        drawer=page.locator('.moses-intake').last
        drawer.locator('summary').filter(has_text='Edit intake details').click()
        drawer.get_by_role('button',name='Mark reviewed',exact=True).click()
        expect(drawer.get_by_role('button',name='Reopen')).to_be_visible()
        page.locator('.drawer-close:visible').last.click()
        page.locator('.moses-queue-tile[data-queue="Reviewed"]').click()
        expect(page.locator('.moses-case')).to_contain_text('Fixture question')
        for mode in ('drop','paste'):
            page.goto(base+'/ui')
            page.get_by_role('button',name='New Intake',exact=True).click()
            page.get_by_role('button',name='New Dispatch',exact=True).click()
            intake=page.locator('.pds-office-intake')
            intake.get_by_text('Moses · Email or document',exact=True).click()
            with page.expect_response(lambda r:'/dispatch-ai/extract' in r.url) as result:
                if mode=='drop':
                    data=base64.b64encode(pdf(['Purchase order 615','Estimate RE00615',SCOPE])).decode()
                    intake.evaluate("""(e,data)=>{const dt=new DataTransfer();dt.items.add(new File([Uint8Array.from(atob(data),c=>c.charCodeAt(0))],'fixture.pdf',{type:'application/pdf'}));e.dispatchEvent(new DragEvent('drop',{dataTransfer:dt,bubbles:true,cancelable:true}));}""",data)
                else:
                    intake.locator('#nj_ai_email').evaluate("""e=>{const d=new DataTransfer();d.setData('text/plain','From: Buyer <buyer@example.test>\\nSubject: Pasted PO 615\\nPlease replace rear closer.');e.dispatchEvent(new ClipboardEvent('paste',{clipboardData:d,bubbles:true,cancelable:true}));}""")
            assert result.value.ok,result.value.text()
            expect(intake.locator('#nj_job_notes')).to_have_value('Replace the door closer on the rear kitchen 4x9 foot hollow metal door at Example Cafe with one heavy-duty surface-mounted door closer.')
            expect(intake.locator('#nj_po')).to_have_value('615')
            expect(intake.locator('#nj_est')).to_have_value('RE00615')
            expect(intake.locator('#nj_date')).to_have_value('')
            intake.get_by_role('button',name='Cancel',exact=True).click()
        page.goto(base+'/ui')
        page.locator('#navDataCenter').evaluate('e=>e.click()')
        page.locator('[data-tab=payroll]').click()
        page.get_by_label('Office PIN').fill(REPORT_PIN)
        page.get_by_role('button',name='Unlock',exact=True).click()
        report=page.locator('.pay-report')
        report.get_by_label('Month',exact=True).fill('2026-12')
        report.get_by_label('Period',exact=True).select_option(label='1st–15th')
        report.get_by_role('button',name='Weekend Tester',exact=True).click()
        detail=page.locator('.pay-detail').last
        expect(detail).to_contain_text('Weekend rate review')
        detail.get_by_label('Shift pay basis').select_option('overtime')
        detail.get_by_role('button',name='Approve',exact=True).click()
        expect(detail.get_by_role('button',name='Reopen',exact=True)).to_be_visible()
        expect(detail).to_contain_text('Overtime 5.25 h')
        detail.get_by_text('Edit PTO for this absence',exact=True).click()
        detail.get_by_label('Total PTO hours for this absence').fill('4')
        detail.get_by_role('button',name='Save PTO',exact=True).click()
        expect(detail).to_contain_text('4 h PTO requested')
        assert not errors,errors
        browser.close()
        print('PASS provider acceptance and job creation, reviewed bin, PDF drop and email paste, weekend premium, absence PTO.')


if __name__=='__main__':
    run_fixture("import os\nos.environ['PDS_OFFICE_REPORT_PIN']="+repr(REPORT_PIN)+"\n"+SERVER.replace('uvicorn.run','SCOPE='+repr(SCOPE)+'\n'+SEED+'\nuvicorn.run'),check)
