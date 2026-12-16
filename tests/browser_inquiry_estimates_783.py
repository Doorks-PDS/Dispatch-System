"""Open the two customer requests in the actual document editor with editable office rates."""
import json
import re
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture

CASES = [
    ('Commercial fence and gate inquiry',
     'Please inspect, service, or repair an automatic caution door at one of our locations.',
     'Automatic door service', 'check activation and door travel'),
    ('9171 fifth floor patio door closet',
     'I need to replace an overhead concealed closet on one of our exterior patio doors. Let me know when you can have someone look at this.',
     'Exterior patio door closer replacement', 'furnish and install (1x) new overhead concealed closer')
]

SEED = """
from types import SimpleNamespace
import json
from app.routers import pds_moses_center as center
req=SimpleNamespace(app=app,state=SimpleNamespace())
s.pricing_store.save({'trip':190,'fuel':20,'labor':190},actor='fixture')
for subject,scope,*_ in CASES:
    key=center.store(req,center.Input(sender='Site Office <site@example.test>',subject=subject,body=scope),subject,auto_route=True)
    with center.database(req) as db:
        row=json.loads(db.execute('SELECT data FROM cases WHERE id=?',(key,)).fetchone()[0])
        row.update(kind='Estimate request',routing_pending=False,customer='Test Properties',scope=scope)
        row.pop('prepared_estimate',None)
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),key))
"""


def check(base, chrome, _):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1440,'height':900})
        for path, payload in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
            assert ctx.request.post(base+'/auth/'+path,data=payload).ok
        page=ctx.new_page()
        page.set_default_timeout(8000)
        for index,(subject,_,title,wording) in enumerate(CASES):
            page.goto(base+'/ui')
            page.locator('#navReceptionist').click()
            row=page.locator('.moses-inquiry-ticket').filter(has_text=subject)
            row.get_by_role('button',name='Draft estimate',exact=True).click()
            editor=page.locator('#doc_work')
            expect(editor).to_have_value(re.compile(re.escape(wording),re.I))
            value=editor.input_value()
            assert value.startswith('Proposal Includes - '+title) and 'Let me know' not in value
            assert 'closet' not in value and '1-3 weeks' in value
            original=ctx.request.get(base+'/pds-moses-center/cases').json()['items']
            inquiry=next(item for item in original if item['subject']==subject)
            assert inquiry['prepared_estimate']['proposal']==value
            if index==0:
                expect(page.locator('#doc_total')).to_have_text(re.compile(r'\$?400\.00'))
                descriptions=page.locator('#doc_items input').evaluate_all('(inputs)=>inputs.map(e=>e.value)')
                assert all(label in descriptions for label in ('Single Tech Labor','Trip Charge','Fuel Surcharge')),descriptions
                print('Automatic door troubleshooting: one single-tech hour, trip and fuel total $400.',flush=True)
        print('Customer scope, customer-facing heading and editor preview agree for both inquiries.')
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run','CASES='+repr(CASES)+'\n'+SEED+'\nuvicorn.run'),check)
