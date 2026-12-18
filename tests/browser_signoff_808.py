"""Run real ticket signature capture and inspect the saved PDF in a disposable workspace."""
import io
from pypdf import PdfReader
from playwright.sync_api import sync_playwright,expect
from browser_document_integrity_719 import SERVER,TEST_PASSWORD,TEST_PIN
from browser_moses_office_662 import run_fixture


def check(base,chrome,screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1280,'height':900})
        api=ctx.request
        for path,data in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+'/auth/'+path,data=data).ok
        name='Example Signoff Site'
        job=api.post(base+'/calendar/jobs',data=dict(kind='dispatch',customer=name,date='2026-12-18',address='12 Example Lane')).json()['job']
        for bad in ('broken','data:image/png;base64,AABB','data:text/html;base64,AA=='):
            assert api.post(base+'/documents/signoff',data={'job_id':job['id'],'signature_data':bad}).status==422
        p=ctx.new_page()
        p.set_default_timeout(16000)
        events=[]
        p.on('dialog',lambda d:(events.append(d.message),d.accept()))
        p.on('pageerror',lambda e:events.append(str(e)))
        p.goto(base+'/ui')
        p.locator('#navAllJobs').click()
        p.locator('.jobrow').filter(has_text=name).first.click()
        p.set_viewport_size(dict(width=390,height=844))
        p.get_by_role('button',name='New sign-off',exact=True).click()
        p.locator('#so_contact').fill('Example Signer')
        p.locator('#so_techs').fill('Example Crew')
        p.locator('#so_times').fill('8:15 AM - 10:30 AM')
        p.locator('#so_additional').check()
        save=p.get_by_role('button',name='Generate Sign Off',exact=True)
        save.click()
        assert len(events)==1 and 'Please sign' in events[0],events
        canvas=p.locator('#so_sig')
        canvas.scroll_into_view_if_needed()
        b=canvas.bounding_box()
        p.mouse.move(b['x']+12,b['y']+32)
        p.mouse.down()
        for i in range(6):
            p.mouse.move(b['x']+30+24*i,b['y']+14+22*(i%2),steps=5)
        p.mouse.up()
        with p.expect_response(lambda r:r.request.method=='POST' and r.url.endswith('/documents/signoff')) as saved:
            save.click()
        assert saved.value.ok,saved.value.text()
        doc=saved.value.json()['doc']
        assert doc['job_id']==job['id']
        report=api.get(base+doc['open_url'])
        assert report.ok
        page=PdfReader(io.BytesIO(report.body())).pages[0]
        text=page.extract_text()
        assert all(value in text for value in ['Arrival: 8:15 AM','Departure: 10:30 AM','Additional Techs Onsite: Yes','Example Signer',job['job_number']]),text
        assert len(page.images)==1
        assert len(events)==2 and 'saved to job' in events[-1],events
        print('Verified signer, job, ink, additional technician flag and hours on the saved PDF')
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER,check)
