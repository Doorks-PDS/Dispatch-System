"""Exercise Outlook clipboard representations in the real PDS composer and intake."""
import base64
import secrets
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import expect
from browser_moses_office_662 import run_fixture, sync_playwright
from test_outlook_dispatch import sample_msg

login = "paste-" + secrets.token_hex(5)
password = secrets.token_urlsafe(24)
pin = str(secrets.randbelow(9000) + 1000)
SERVER = f"""from main import app
import uvicorn
app.state.users_store.create_user(username={login!r},name='Paste Tester',email='qa@example.test',role='office_admin',password={password!r},pin={pin!r},active=True)
""" + '''
from app.routers import dispatch_ai
from types import SimpleNamespace
import json,os,httpx
client=httpx.AsyncClient
def respond(request):
 payload=json.loads(request.content)
 text=payload['input'][0]['content'][0]['text']
 assert 'West lobby' in text
 answer=({'answer':'West lobby needs service.'} if payload.get('instructions') else
         {'customer':'Fixture Customer','job_notes':'West lobby','date':'2026-12-04'})
 return httpx.Response(200,json={'output':[{'content':[{'type':'output_text','text':json.dumps(answer)}]}]})
dispatch_ai.httpx=SimpleNamespace(AsyncClient=lambda **kw:client(transport=httpx.MockTransport(respond),**kw),HTTPError=httpx.HTTPError)
os.environ['OPENAI_API_KEY']='local-placeholder'
uvicorn.run(app,host='127.0.0.1',port=int(__import__('sys').argv[1]),log_level='warning')
'''

def check(base,chrome,screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1440,'height':920});http=ctx.request
        for path,body in [('login',dict(username=login,password=password)),('login-pin',dict(pin=pin))]:
            assert http.post(base+'/auth/'+path,data=body).ok
        page=ctx.new_page();page.set_default_timeout(7000);page.goto(base+'/ui')
        page.locator('#workspaceMosesBubble').click()
        composer=page.locator('#mosesChatMessage');panel=page.locator('#workspaceMosesPanel')
        def paste(target,files=None,plain='',html=''):
            target.evaluate("""(e,{files,plain,html})=>{const dt=new DataTransfer();
              if(files)for(const f of files)dt.items.add(new File([Uint8Array.from(atob(f.data), c=>c.charCodeAt(0))],f.name,{type:f.type}));
              if(plain)dt.setData('text/plain',plain);if(html)dt.setData('text/html',html);
              e.dispatchEvent(new ClipboardEvent('paste',{clipboardData:dt,bubbles:true,cancelable:true}));}""",
              dict(files=files,plain=plain,html=html))
        messages=[dict(plain='From: Customer\nSubject: Repair\nWest lobby'),
                  dict(html='<p>From: Customer</p><p>Subject: Door</p><p>West lobby</p>'),
                  dict(files=[dict(name='service.eml',type='message/rfc822',data=base64.b64encode(b'Subject: Repair\r\n\r\nWest lobby').decode())]),
                  dict(files=[dict(name='service.msg',type='application/vnd.ms-outlook',data=base64.b64encode(sample_msg('West lobby')).decode())])]
        for payload in messages:
            paste(composer,**payload)
            with page.expect_response(lambda r:'/dispatch-ai/extract' in r.url) as resp:
                panel.get_by_role('button',name='Send message').click()
            assert resp.value.ok,resp.value.text()
            expect(panel.get_by_text('West lobby needs service.',exact=True).last).to_be_visible()
        page.locator('#workspaceMosesBubble').click()
        page.get_by_role('button',name='New Intake',exact=True).click()
        page.get_by_role('button',name='New Dispatch',exact=True).click()
        intake=page.locator('.pds-office-intake')
        expect(intake.locator('.pds-intake-top #nj_job_number')).to_be_visible()
        intake.get_by_text('Moses · Email or document',exact=True).click()
        notes=intake.locator('#nj_ai_email')
        with page.expect_response(lambda r:'/dispatch-ai/extract' in r.url):
            paste(notes,plain='West lobby needs service.',files=[dict(name='signature.png',type='image/png',data='AA==')]*2)
        expect(notes).to_have_value('West lobby needs service.')
        notes.fill('')
        with page.expect_response(lambda r:'/dispatch-ai/extract' in r.url) as resp:
            paste(intake.locator('#nj_ai_email'),html='<div>From: Customer</div><div>Sent: December 4, 2026</div><div>Subject: Repair</div><div>West lobby. Schedule this job for December 4, 2026.</div>')
        assert resp.value.ok and resp.value.json()['fields']['date']==''
        expect(intake.locator('#nj_date')).to_have_value('')
        expect(intake.locator('#nj_job_notes')).to_have_value('West lobby')
        intake.get_by_label('Scheduling instruction (optional)').fill('Schedule this job for December 10, 2026.')
        intake.locator('#nj_ai_read').click()
        expect(intake.locator('#nj_date')).to_have_value('2026-12-10')
        intake.locator('#nj_date').fill('2026-12-11')
        with page.expect_response(lambda r:'/dispatch-ai/extract' in r.url):
            intake.locator('#nj_ai_read').click()
        expect(intake.locator('#nj_date')).to_have_value('2026-12-11')
        intake.get_by_role('button',name='Cancel',exact=True).click()
        print('Passed Outlook plain text, formatted HTML, EML and MSG in chat, and intake extraction with a blank visit date.')
        browser.close()

if __name__=='__main__':run_fixture(SERVER,check)
