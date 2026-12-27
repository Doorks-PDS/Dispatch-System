"""Exercise the real PDS UI on a disposable local server. Run with the project
dependencies and Playwright installed. An existing Chromium binary is optional.
"""
import argparse
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from urllib.request import ProxyHandler, build_opener

from playwright.sync_api import sync_playwright

FIXTURE_SERVER = """from main import app
import uvicorn
s=app.state
if not s.users_store.get_by_username('officeqa'):
 s.users_store.create_user(username='officeqa',name='Jason QA',email='qa@example.test',role='office_admin',password='localtest-only-662',pin='8341',active=True)
 c=s.crm_store.create_customer({'company_name':'Alexandria Properties'})
 s.crm_store.create_contact({'customer_id':c['id'],'name':'Dana Example','email':'dana@example.test','cell_phone':'619-555-0123'})
 s.address_store.create({'customer_id':c['id'],'company_name':c['company_name'],'address':'9191 Town Center Drive, San Diego, CA'})
 other=s.crm_store.create_customer({'company_name':'Other QA Company'})
 s.crm_store.create_contact({'customer_id':other['id'],'name':'Other Caller','email':'other@example.test'})
 for address,opening in [('10 Test St, Suite 1','Door 10'),('10 Test Street, Suite 1','Door 2'),('10 Test Street, Suite 2','Rear entrance')]:
  s.door_logs_store.create({'customer':'Test Property Group','address':address,'door_location':opening,'door_type':'Storefront','model':'Fixture model'})
 for name in ['Futuristics Machine','Lloyd Pest Control']:
  s.calendar_store.create_job({'customer':name,'date':'2026-12-07','status':'Scheduled','address':'24 Test Drive'})
uvicorn.run(app,host='127.0.0.1',port=int(__import__("sys").argv[1]),log_level='warning')
"""


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        context=browser.new_context(viewport={'width':1280,'height':850})
        context.add_init_script("""window.__spoken=[];Object.defineProperty(window,'speechSynthesis',{value:{getVoices:()=>[],resume(){},cancel(){},speak(u){window.__spoken.push(u.text);u.onstart?.();setTimeout(()=>u.onend?.(),0)}}});""")
        page=context.new_page()
        errs=[];page.on('pageerror',lambda e:errs.append(str(e)))
        request=context.request
        assert request.post(base+'/auth/login',data=dict(username='officeqa',password='localtest-only-662')).status==200
        assert request.post(base+'/auth/login-pin',data=dict(pin='8341')).status==200
        page.goto(base+'/ui',wait_until='domcontentloaded')
        page.locator('#workspaceMosesBubble').click(timeout=15000)
        panel=page.locator('#workspaceMosesPanel');field=page.locator('#mosesChatMessage')
        def turn(text):
            field.fill(text)
            with page.expect_response(lambda r:'/doorks-assistant/chat' in r.url) as recv:
                panel.get_by_role('button',name='Send message',exact=True).click()
            result=recv.value.json();print(text,'→',result['answer'][:250],flush=True);return result
        out=turn('Create a new job for the customer Alexandria Properties at the address 9191 Town Center Drive. Their main entrance door will not lock.')
        form=panel.locator('.moses-draft-card').last
        if form.get_attribute('open') is None:form.locator('summary').click()
        assert form.locator('[name=contact]').input_value()=='Dana Example'
        company=form.locator('[name=customer]')
        company.fill('Other QA Company')
        with page.expect_response(lambda r:'/pds/intake-directory' in r.url):company.press('Tab')
        page.wait_for_function("document.querySelector('.moses-draft-card input[name=contact]').value==='Other Caller'")
        company.fill('Alexandria Properties')
        with page.expect_response(lambda r:'/pds/intake-directory' in r.url):company.press('Tab')
        page.wait_for_function("document.querySelector('.moses-draft-card input[name=contact]').value==='Dana Example'")
        print('Switching customers refreshed the site and scoped contact in the draft.',flush=True)
        form.get_by_role('button',name='Expand form').click();assert form.locator('dialog').is_visible()
        form.locator('dialog [name=job_notes]').fill('The main entrance binds at closing.')
        form.locator('dialog').get_by_role('button',name='Back to chat').click()
        with page.expect_response(lambda r:'/doorks-assistant/chat' in r.url):form.get_by_role('button',name='Review changes').click()
        out=turn('yes confirm');target=out['navigation'][0]['job_id']
        panel.get_by_role('button',name='Open ticket',exact=True).last.click()
        page.get_by_text('Job Details',exact=True).last.wait_for()
        assert 'Dana Example' in page.locator('.overlay').last.inner_text()
        print('Opened native job ticket for confirmed chat intake',flush=True)
        page.reload(wait_until='domcontentloaded');page.locator('#workspaceMosesBubble').click()
        page.locator('select[aria-label="Voice replies"]').evaluate("(e)=>{e.value='on';e.dispatchEvent(new Event('change'))}")
        out=turn('Show me the daily schedule for Monday, December 7')
        card=panel.locator('.moses-inline-schedule').last;card.wait_for()
        assert '2 visits' in ' '.join(page.evaluate('window.__spoken')) and '24 Test Drive' not in ' '.join(page.evaluate('window.__spoken'))
        card.locator('summary').filter(has_text='Futuristics Machine').click()
        assert card.get_by_role('button',name='Edit visit').is_visible()
        card.get_by_role('button',name='Edit visit').click()
        card.locator('input[type=date]').fill('2026-12-08')
        with page.expect_response(lambda r:'/visits/' in r.url and r.request.method=='PUT') as resp:card.get_by_role('button',name='Save visit').click()
        assert resp.value.ok
        card.get_by_text('Futuristics Machine',exact=False).wait_for(state='detached')
        with page.expect_response(lambda r:'chat-schedule' in r.url):card.get_by_role('button',name='Next day').click()
        assert card.get_by_text('Futuristics Machine',exact=False).is_visible()
        card.locator('summary').filter(has_text='Futuristics Machine').click()
        # The full schedule link opens a separate tab. Read aloud uses the latest visit card.
        assert panel.get_by_role('link',name='Read full schedule').last.is_visible()
        panel.get_by_role('button',name='Read aloud',exact=True).last.click()
        page.wait_for_function("window.__spoken.some(v=>v.includes('Futuristics Machine'))")
        assert 'Lloyd Pest' not in ' '.join(page.evaluate('window.__spoken'))
        page.evaluate('window.__spoken.length=0')
        requests=[]
        page.on('request',lambda request: requests.append(request.url))
        field.fill('yes, read it')
        panel.get_by_role('button',name='Send message',exact=True).click()
        page.wait_for_function("window.__spoken.some(v=>v.includes('Futuristics Machine'))")
        assert not any(url.endswith('/doorks-assistant/chat') for url in requests)
        if screenshots:page.screenshot(path=str(screenshots/'desktop-chat.png'))
        page.set_viewport_size({'width':390,'height':844})
        if screenshots:page.screenshot(path=str(screenshots/'mobile-chat.png'))
        assert card.evaluate('(e)=>e.scrollWidth<=e.clientWidth+2')
        print('Edited saved visit, followed it to Tuesday, checked 390px chat card.',flush=True)
        page.set_viewport_size({'width':1280,'height':850})
        page.reload(wait_until='domcontentloaded')
        page.get_by_role('button',name='QuickBooks Hub',exact=False).first.click()
        nav=page.locator('nav.qbh-tabs');nav.wait_for()
        assert nav.get_by_role('button',name='Activity',exact=True).is_visible()
        assert not nav.get_by_role('button',name='Payments & fees').is_visible()
        nav.locator('summary').click();nav.get_by_role('button',name='Payments & fees').click()
        assert page.get_by_text('Connect QuickBooks Desktop Payments',exact=True).is_visible()
        print('QuickBooks grouped tabs and Desktop payment settings opened.',flush=True)
        def phone_intake():
            page.locator('#navReceptionist').click()
            center=page.locator('.moses-intake[data-moses-inbox]')
            reception=center.locator('button[data-queue="Reception"]')
            reception.wait_for(state='attached')
            if not reception.is_visible():
                center.locator('.moses-inbox-filters summary').click()
            reception.click()
            center.get_by_role('button',name='Phone intake',exact=True).click()
        phone_intake()
        page.get_by_text('Phone setup required',exact=True).wait_for()
        print('Office receptionist page shows the actual disconnected state.',flush=True)
        desk=page.locator('.pds-phone-desk')
        desk.get_by_role('button',name='Phone setup').click()
        page.get_by_text('Download starter kit',exact=True).wait_for()
        page.locator('.drawer-close').last.click()
        starter=request.get(base+'/pds-phone/starter.zip')
        assert starter.ok and starter.body().startswith(b'PK')
        test_call={'name':'submit_intake','call':{'call_id':'fixture-browser','agent_id':'agent_local'},'args':{
            'customer':'QA Caller','kind':'dispatch','address':'123 Fixture Rd','phone':'619-555-0190',
            'contact':'QA Contact','job_notes':'Main entry sticks.','confirmed':True}}
        # The full server exposes the carrier endpoint independently of a staff login.
        anonymous=browser.new_context()
        unauth=anonymous.request
        assert unauth.get(base+'/pds-phone/starter.zip').status==401
        assert unauth.get(base+'/pds-phone/status').status==401
        assert unauth.post(base+'/pds-phone/practice-intake',data=test_call).status==503
        anonymous.close()
        if screenshots:page.screenshot(path=str(screenshots/'receptionist-desktop.png'))
        page.get_by_role('button',name='Door Records',exact=False).first.click()
        directory=page.locator('#dl_list')
        account=directory.get_by_role('button',name='Test Property Group 3 openings')
        account.click()
        drawer=page.locator('.drawer').last
        site=drawer.locator('section').filter(has=page.get_by_role('heading',name='10 Test St, Suite 1',exact=True)).last
        site.locator('.jobrow-name').first.wait_for()
        assert site.locator('.jobrow-name').all_text_contents()==['Door 2','Door 10'],site.inner_text()
        site.get_by_role('button',name='Edit',exact=True).first.click()
        assert page.locator('#dl_location').input_value()=='Door 2'
        page.locator('#dl_add').click()
        page.locator('#dl_search').fill('Rear entrance')
        directory.get_by_role('button',name='Test Property Group 1 opening').click()
        page.locator('.drawer').last.get_by_text('Rear entrance',exact=True).wait_for()
        page.locator('.drawer').last.locator('.drawer-close').click()
        if screenshots:page.screenshot(path=str(screenshots/'door-records-desktop.png'))
        page.get_by_role('button',name='All Jobs',exact=False).first.click()
        quick=page.locator('.pds-all-job-read').first
        quick.wait_for()
        assert quick.evaluate("(e)=>getComputedStyle(e).backgroundColor")== 'rgba(119, 155, 131, 0.14)'
        assert page.locator('.pds-job-docrefs').first.locator('span').count()==3
        quick.click()
        page.get_by_text('Moses quick read',exact=True).last.wait_for()
        page.reload(wait_until='domcontentloaded')
        page.locator('#navDataCenter').click()
        page.get_by_role('button',name='Employee Activity',exact=True).click()
        tools=page.locator('.pds-activity-tools');tools.wait_for()
        unlock=tools.get_by_role('button',name='Unlock admin activity')
        unlock.wait_for()
        support=tools.get_by_role('button',name='Supporting activity',exact=False)
        assert abs(unlock.bounding_box()['y']-support.bounding_box()['y'])<12
        support.click()
        page.locator('.drawer').last.get_by_text('Supporting activity',exact=True).wait_for()
        page.locator('.drawer-close').last.click()
        assert 'lack saved metadata' not in page.locator('.pds-document-activity').inner_text()
        if screenshots:page.screenshot(path=str(screenshots/'employee-activity-desktop.png'))
        phone_intake()
        desk.get_by_role('button',name='Phone setup').click()
        page.get_by_text('Download starter kit',exact=True).wait_for()
        page.locator('.drawer-close').last.click()
        page.set_viewport_size({'width':390,'height':844})
        assert desk.evaluate('(e)=>e.scrollWidth<=e.clientWidth+2')
        if screenshots:page.screenshot(path=str(screenshots/'receptionist-mobile.png'))
        print('Verified protected receptionist kit, grouped openings, edit and search, sage Quick Read, and employee summary controls.',flush=True)
        print('JS errors:',errs)
        assert not errs
        browser.close()

def run_fixture(server_source, check_browser):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome",help="Path to Chromium. Defaults to the Playwright installation.")
    parser.add_argument("--screenshots",type=Path)
    args=parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(exist_ok=True,parents=True)
    repo=Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="moses-office-qa-") as folder:
        run=Path(folder)
        shutil.copy2(repo/"main.py",run/"main.py")
        for name in ("app","templates","static"):
            (run/name).symlink_to(repo/name,target_is_directory=True)
        (run/"fixture.py").write_text(server_source)
        with socket.socket() as available:
            available.bind(("127.0.0.1",0))
            port=available.getsockname()[1]
        base="http://127.0.0.1:"+str(port)
        env={k:os.environ[k] for k in ("PATH","HOME","LANG","LD_LIBRARY_PATH","VIRTUAL_ENV") if k in os.environ}
        env.update(DOORKS_DATA_DIR=str(run/"data"),NO_PROXY="127.0.0.1,localhost")
        opener=build_opener(ProxyHandler({}))
        process=subprocess.Popen([sys.executable,"fixture.py",str(port)],cwd=run,env=env)
        try:
            for _ in range(100):
                if process.poll() is not None:
                    raise RuntimeError("Local fixture server exited")
                try:
                    with opener.open(base+"/health",timeout=1):break
                except OSError:
                    time.sleep(.15)
            else:
                raise RuntimeError("Local fixture did not start")
            check_browser(base,args.chrome,args.screenshots)
        finally:
            process.terminate()
            process.wait(timeout=10)


if __name__ == "__main__":
    run_fixture(FIXTURE_SERVER, check)
