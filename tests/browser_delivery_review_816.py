"""Open bounced document history and use public follow-ups on an offline fixture."""
from playwright.sync_api import sync_playwright,expect
from browser_document_integrity_719 import SERVER,TEST_PASSWORD,TEST_PIN,run_fixture

SEED="""
import json, openai
from pathlib import Path
from types import SimpleNamespace as NS
from uuid import uuid4
from app.services import delivery_observations
ref=str(uuid4())
snap=dict(kind='invoice',number='JS81503',job_number='1225-31',to='check@example.test',
          subject='Synthetic invoice',filename='JS81503.pdf',reply_to='office@example.test')
snap['from']='out@example.test'
rows=[dict(id=uuid4().hex,state='sent',provider_message_id=ref,snapshot=snap)]
rows.append(dict(id=uuid4().hex,state='sent',provider_message_id=str(uuid4()),
                 snapshot=dict(snap,number='JS81504',filename='JS81504.pdf')))
root=Path(app.state.data_dir)
(root/'moses_pds_document_delivery_actions.json').write_text(json.dumps(rows))
delivery_observations.remember(root,ref,'bounced')
os.environ.update(OPENAI_API_KEY='fixture',DOORKS_PDS_PUBLIC_SEARCH_ENABLED='true',
                  SDC_ATLAS_WEB_SEARCH_ENABLED='true',DOORKS_ASSISTANT_OWNER_ID=s.users_store.get_by_username('documentqa')['id'])
lookups=[]
def search(**kw):
    lookups.append(kw['input'])
    cite=NS(type='url_citation',url='https://www.example.test/model',title='Hardware guide')
    block=NS(type='output_text',text='See [www.example.test](https://www.example.test/model?utm_source=chatgpt.com)',annotations=[cite])
    return NS(output=[NS(type='web_search_call',status='completed'),NS(type='message',content=[block])])
openai.OpenAI=lambda **kw:NS(responses=NS(create=search))
@app.get('/fixture-checks')
def progress():
    return dict(lookups=lookups,unchanged=json.loads((root/'moses_pds_document_delivery_actions.json').read_text())==rows)
"""


def check(base,chrome,shots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1260,'height':840})
        api=ctx.request
        for path,data in [('/auth/login',dict(username='documentqa',password=TEST_PASSWORD)),('/auth/login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+path,data=data).ok
        page=ctx.new_page()
        errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        ctx.route('**/*',lambda r:r.continue_() if r.request.url.startswith(base+'/') else r.abort())
        page.goto(base+'/ui',wait_until='networkidle')
        page.locator('#navReceptionist').click()
        page.get_by_role('button',name='Email status',exact=True).click()
        expect(page.get_by_role('button',name='Awaiting confirmation · JS81504 · History',exact=True)).to_be_visible()
        page.get_by_role('button',name='Bounced · JS81503 · History',exact=True).click()
        expect(page.get_by_text('Bounced',exact=True).last).to_be_visible()
        expect(page.get_by_text('To: check@example.test',exact=True).last).to_be_visible()
        for platform,label,key in [('pds','Installation guide','installation guide'),('sdc','Practical examples','practical use cases')]:
            if platform=='sdc':
                assert api.post(base+'/platforms/switch',data={'platform':'sdc'}).ok
                page.set_viewport_size(dict(width=390,height=844))
            page.reload(wait_until='networkidle')
            page.locator('#workspaceMosesBubble').click()
            panel=page.locator('#workspaceMosesPanel')
            panel.locator('#mosesChatMessage').fill('Search the web for closer ZX-22')
            panel.get_by_role('button',name='Send message',exact=True).click()
            expect(panel.get_by_role('link',name='Hardware guide').last).to_have_attribute('href','https://www.example.test/model')
            with page.expect_response(lambda r:r.url.endswith('/doorks-assistant/chat')) as sent:
                panel.get_by_role('button',name=label,exact=True).click()
            assert sent.value.ok
            data=api.get(base+'/fixture-checks').json()
            assert data['unchanged'] and data['lookups'][-1].startswith('closer ZX-22 ') and key in data['lookups'][-1],data
        assert len(data['lookups'])==4 and not errors,errors
        print('History opened without sending. Both workspace follow-ups used only the public subject.')
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run(',SEED+'\nuvicorn.run('),check)
