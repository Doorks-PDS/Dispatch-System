"""Open the restored SDC sales views and exercise the actual inbound phone API against local records."""
from browser_moses_office_662 import FIXTURE_SERVER, run_fixture
from browser_reception_matrix_711 import SEED
from playwright.sync_api import sync_playwright

CONFIG="""
import os
os.environ['PDS_PHONE_AGENT_ID']='practice711'
os.environ['PDS_PHONE_INTAKE_SECRET']='local-only-711-'*3
from app.routers import pds_parts_store as parts
parts._save(parts._orders_path(test_request),[dict(id='feed7110abc',customer_name='Juniper Studio',customer_phone='6195550166',state='shipped',lines=[],kind='part_inquiry')])
"""
def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':390,'height':844},has_touch=True)
        def post(path,data):return ctx.request.post(base+path,data=data)
        assert post('/auth/login',{'username':'officeqa','password':'localtest-only-662'}).ok
        assert post('/auth/login-pin',{'pin':'8341'}).ok
        assert post('/platforms/switch',{'platform':'sdc'}).ok
        page=ctx.new_page()
        page.goto(base+'/ui')
        page.locator('#sdcDevelopmentNav').wait_for(state='attached')
        assert page.locator('#sdcDevelopmentNav').get_by_text('Atlas Center').count()==0
        # The native mobile menu controls visibility; use a desktop width to inspect persistent navigation as well.
        page.set_viewport_size({'width':1260,'height':850})
        page.get_by_role('button',name='Business Hub',exact=True).first.click()
        page.locator('#businessHubActions').get_by_text('Atlas Center',exact=True).wait_for()
        # Software leads are opened through the assistant. The sidebar now shows the combined report.
        page.get_by_role('button',name='Open Atlas assistant').click()
        panel=page.locator('#workspaceMosesPanel')
        panel.locator('#mosesChatMessage').fill('Open software leads')
        with page.expect_response(lambda r:r.url.endswith('/doorks-assistant/chat')) as navigation:
            panel.get_by_role('button',name='Send message',exact=True).click()
        assert navigation.value.ok and any(n['target']=='sdc_software_inquiries' for n in navigation.value.json()['navigation'])
        panel.locator('[data-atlas-destination="sdc_software_inquiries"]').last.click()
        frame=page.frame_locator('iframe[title="Atlas software sales and inquiry management"]')
        frame.get_by_text('Juniper Studio',exact=False).first.wait_for()
        page.locator('#sdcDevelopmentNav').get_by_role('button',name='Sales & Inquiry Report',exact=True).click()
        report=page.frame_locator('iframe[title="Sales & Inquiry Report"]')
        page.set_viewport_size({'width':390,'height':844})
        for text in ['Atlas','SDC Doors','PDS Parts']:
            tab=report.get_by_role('button',name=text,exact=True)
            tab.click()
            assert 'active' in tab.get_attribute('class').split()
        report.get_by_text('Juniper Studio',exact=False).first.wait_for()
        assert report.locator('#partsTotal').inner_text()=='1'
        page.goto(base+'/ui')
        page.locator('#workspaceMosesBubble').click()
        page.locator('#mosesChatMessage').fill('Draft a reply to Juniper Studio about their parts order.')
        with page.expect_response(lambda r:r.url.endswith('/doorks-assistant/chat')) as reply:
            page.get_by_role('button',name='Send message',exact=True).click()
        assert 'shipped' in reply.value.json()['answer'] and 'Demo' not in reply.value.json()['answer']
        header={'Authorization':'Bearer '+'local-only-711-'*3}
        call={'call_id':'qa_call_711','agent_id':'practice711','from_number':'+16195550123'}
        def tool(path,fields):return ctx.request.post(base+'/pds-phone/'+path,data={'call':call,'args':fields},headers=header)
        assert 'company' in tool('caller-context',{}).json()['next_question']
        assert tool('caller-context',{'company':'Alexandria Properties','address':'100 Sample Road'}).json()['site']=='partial'
        answer=tool('caller-context',{'company':'Alexandria Properties','address':'100 Sample Road, Suite 14','issue':'Broken glass','crew_size':2,'requested_day':'today'}).json()
        assert answer['site']=='confirmed' and 'clear crew' in answer['availability'] and not answer['appointment_confirmed']
        fields=dict(kind='dispatch',customer='Alexandria Properties',address='100 Sample Road, Suite 14',contact='Dana Example',
                    phone='619-555-0123',job_notes='Caller reports broken glass at service entrance, two-person crew requested.',confirmed=True)
        assert tool('practice-intake',fields).json()['saved'] is False
        real=tool('intake',fields).json()
        assert real['saved'] and tool('intake',fields).json()['reference']==real['reference']
        assert post('/platforms/switch',{'platform':'pds'}).ok
        stored=ctx.request.get(base+'/pds-phone/status').json()
        assert stored['received']==1 and stored['recent'][0]['job_number']==real['reference']
        saved=ctx.request.get(base+'/calendar/jobs/'+stored['recent'][0]['id']).json()['job']
        assert saved['customer_id'] and saved['address_id'] and saved['contact_id'] and 'Suite 14' in saved['address']
        browser.close()
        print('PASS: SDC navigation, scoped parts reply, account and suite match, two-person capacity, phone practice and one confirmed linked dispatch after a retry.')
if __name__=='__main__':
    run_fixture(FIXTURE_SERVER.replace('uvicorn.run(','import os\n'+SEED+CONFIG+'\nuvicorn.run('),check)
