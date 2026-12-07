"""Run against a disposable PDS/SDC workspace and a Chromium audio test device."""
from urllib.parse import urlparse, parse_qs
from playwright.sync_api import sync_playwright
from browser_moses_office_662 import FIXTURE_SERVER, run_fixture

SEED = """
j=s.calendar_store.create_job({'kind':'dispatch','customer':'Mobile Fixture','address':'32 Example Way',
    'job_number':'1226-95','status':'Complete','date':'2026-12-07'})
from pathlib import Path
import json
for kind,ref in [('estimate','RE00709'),('invoice','JS00709')]:
 s.documents_store.create_pdf(kind,dict(number=ref,customer='Mobile Fixture',job_id=j['id'],
     job_number=j['job_number'],items=[dict(code='TEST',qty=1,rate=20,taxable=False)]))
folder=Path(s.data_dir)/'pds_purchase_orders'
folder.mkdir(exist_ok=True)
(folder/'records.json').write_text(json.dumps([dict(id='qa-709',po_number='PO709',vendor='Test vendor',date='2026-12-07',total=20)]))
from base64 import b64decode
pic=b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+k8RsAAAAASUVORK5CYII=')
s.calendar_store.add_job_attachments(j['id'], [('photo.jpg',pic),('photo.jpg',pic)])
"""
SERVER=FIXTURE_SERVER.replace('uvicorn.run(',SEED+'\nuvicorn.run(')


def check(base, chrome, shots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox','--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream'])
        ctx=browser.new_context(permissions=['microphone'],viewport={'width':390,'height':844},is_mobile=True,has_touch=True)
        assert ctx.request.post(base+'/auth/login',data={'username':'officeqa','password':'localtest-only-662'}).ok
        assert ctx.request.post(base+'/auth/login-pin',data={'pin':'8341'}).ok
        p=ctx.new_page()
        p.set_default_timeout(6500)
        errors=[]
        p.on('pageerror',lambda e:errors.append(str(e)))
        def goto_chat():
            p.goto(base+'/ui')
            p.locator('#workspaceMosesBubble').click()
        def turn(words):
            p.locator('#mosesChatMessage').fill(words)
            with p.expect_response(lambda r:r.url.endswith('/doorks-assistant/chat')) as result:
                p.get_by_role('button',name='Send message',exact=True).click()
            assert result.value.ok,result.value.text()
            return result.value.json()
        goto_chat()
        assert turn("How are you doing?")['read_only']
        assert 'Which visit' in turn('I need to do my completion form.')['answer']
        assert 'Which visit' not in turn('12 26-95.')['answer']
        assert 'Canceled' in turn('Cancel this task')['answer']
        assert 'customer' in turn('Create an invoice.')['answer']
        assert 'Mobile Fixture' in str(turn('Which jobs are complete? Let me choose.').get('ticket_view'))
        ticket=p.get_by_role('link',name='Open job ticket in new tab').last
        with p.expect_popup() as popup:ticket.click()
        job=popup.value
        gallery=job.locator('.job-file-gallery').first
        gallery.wait_for()
        assert gallery.locator('strong').inner_text()=='1 / 2'
        box=gallery.bounding_box()
        assert abs(box['x']+box['width']/2-gallery.locator('..').bounding_box()['x']-gallery.locator('..').bounding_box()['width']/2)<3
        assert 'photo.jpg' not in gallery.inner_text()
        job.once('dialog',lambda dialog:dialog.dismiss())
        gallery.get_by_role('button',name='Delete attachment 1').click()
        assert gallery.locator('strong').inner_text()=='1 / 2'
        gallery.get_by_role('button',name='Next attachment').click()
        job.once('dialog',lambda dialog:dialog.accept())
        with job.expect_response(lambda r:r.request.method=='DELETE') as deleted:
            gallery.get_by_role('button',name='Delete attachment 2').click()
        assert deleted.value.ok,deleted.value.text()
        job.reload();job.wait_for_selector('.job-file-controls strong')
        assert gallery.locator('strong').inner_text()=='1 / 1'
        job.close()
        turn('Cancel this task')
        plan=turn("Let's set the schedule for Tuesday this week.")
        assert 'rephrase' not in plan['answer'].lower() and 'Which job' in plan['answer'],plan
        turn('Cancel this task')
        response=turn("What's the schedule look like for Monday?")
        assert response.get('schedule_card')
        for el in (p.get_by_role('link',name='Open full schedule in new tab').last,p.get_by_role('link',name='Read full schedule').last):
            with p.expect_popup() as popup:el.click()
            full=popup.value;full.wait_for_selector('#workspaceBody .moses-inline-schedule')
            assert response['schedule_card']['day']==parse_qs(urlparse(full.url).query)['day'][0]
            assert full.locator('.moses-inline-schedule strong').first.inner_text()==response['schedule_card']['title']
            full.close()
        for kind,ref in [('estimate','RE00709'),('invoice','JS00709'),('PO','PO709')]:
            result=turn('Open '+kind+' '+ref)
            assert result.get('document_cards'),result
            link=p.get_by_role('link',name='Open '+ref+' in new tab').last
            assert link.get_attribute('target')=='_blank'
            path=link.get_attribute('href')
            document=ctx.request.get(path)
            assert document.ok and document.body().startswith(b'%PDF'),(kind,document.status)
            with p.expect_popup() as popup:link.click()
            popup.value.close()
        for platform in ['pds','sdc']:
            if platform=='sdc':
                assert ctx.request.post(base+'/platforms/switch',data={'platform':'sdc'}).ok
                goto_chat()
            assert turn('Good morning!')['read_only']
            assert 'unavailable' in turn('Search the web for public clock standards')['answer']
            # Actual MediaRecorder, fixture speech-to-text. Double taps must submit once.
            sends=[]
            p.on('request',lambda r,sends=sends:sends.append(r.post_data_json['message']) if r.url.endswith('/doorks-assistant/chat') and r.method=='POST' else None)
            p.route('**/moses/transcribe',lambda route:route.fulfill(json={'text':'how are you doing?'}))
            field=p.locator('#mosesChatMessage');field.fill('Hey,')
            mic=p.locator('[data-capture-state]').filter(visible=True).first
            mic.click()
            p.wait_for_selector('[data-capture-state="recording"]')
            p.wait_for_timeout(1200)  # Record one MediaRecorder timeslice on the test microphone.
            with p.expect_response(lambda r:r.url.endswith('/doorks-assistant/chat')) as received:
                p.get_by_role('button',name='Send message',exact=True).evaluate('(b)=>{b.click();b.click()}')
            assert received.value.ok and sends.count('Hey, how are you doing?')==1,sends
            mic.click()
            p.wait_for_selector('[data-capture-state="recording"]')
            p.wait_for_timeout(1200)  # Record one MediaRecorder timeslice on the test microphone.
            with p.expect_response(lambda r:r.url.endswith('/moses/transcribe')):mic.click()
            p.wait_for_function("document.querySelector('#mosesChatMessage').value.includes('how are you doing?')")
            assert sends==['Hey, how are you doing?'],sends
            p.unroute('**/moses/transcribe')
        assert not errors,errors
        browser.close()
        print('PASS: mobile gallery delete/cancel/persistence, job tab, schedule expand/footer, invoice selection, planning, and Moses/Atlas dictation send/stop.')

if __name__=='__main__':run_fixture(SERVER,check)
