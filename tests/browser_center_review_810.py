"""Local two-company workflow. Interrupt a refresh and simulate uncertain mail delivery."""
from playwright.sync_api import sync_playwright, expect
from browser_center_filing_790 import SERVER, SEED, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture

MORE = """
import os
from app.services import sdc_atlas_delivery as delivery
from fastapi import HTTPException
os.environ.update(SDC_ATLAS_FROM='assistant@example.test',SDC_INBOUND_ATLAS='inbox@example.test')
def delivery_simulation(payload,key):
    raise HTTPException(502, 'Delivery unconfirmed. Check Resend before retrying.')
delivery.submit=delivery_simulation
with center.database(req) as db:
    row=json.loads(db.execute('SELECT data FROM cases WHERE id=?',(order,)).fetchone()[0])
    row.update(customer='Café Test',po_number='TX-8899',subject='Back door replacement')
    db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),order))
atlas.ingest(req,'atlas-question',center.Input(sender='desk@example.test',subject='Café follow-up OR-2991',body='Do you have an update?'),[],[])
"""


def check(base,chrome,shots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1280,'height':900})
        for path,values in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
            assert ctx.request.post(base+'/auth/'+path,data=values).ok
        p=ctx.new_page()
        p.set_default_timeout(9000)
        errors=[];writes=[]
        p.on('pageerror',lambda error:errors.append(str(error)))
        p.on('request',lambda req:writes.append(req.url.split('/')[-1]) if req.method=='POST' else None)
        def interrupt(url):
            p.route(base+url,lambda route:route.fulfill(status=503,json={'detail':'Fixture disconnected.'}),times=1)
        def layouts(area,prefix):
            for width in (1280,390,320):
                p.set_viewport_size({'width':width,'height':840})
                assert area.evaluate('e=>e.scrollWidth<=e.clientWidth+1'),(prefix,width)
                if shots and width!=390:p.screenshot(path=str(shots/(prefix+str(width)+'.png')))
            p.set_viewport_size({'width':1280,'height':900})
        def click(area,title):
            area.get_by_role('button',name=title,exact=True).click()
        p.goto(base+'/ui',wait_until="networkidle")
        interrupt('/pds-moses-center/cases')
        p.locator('#navReceptionist').evaluate('e=>e.click()')
        inbox=p.locator('[data-moses-inbox]').filter(has=p.locator('input[aria-label="Search this queue"]')).last
        click(inbox,'Retry loading')
        desktop=inbox.locator('.moses-inquiry-ticket').filter(has_text='Desktop accepted work')
        expect(desktop).to_be_visible()
        layouts(inbox,'moses')
        interrupt('/pds-moses-center/cases')
        click(desktop,'Mark reviewed')
        expect(inbox).to_contain_text('Moved to Reviewed')
        expect(desktop).to_have_count(0)
        click(inbox,'Retry loading')
        expect(inbox.get_by_role('button',name='Retry loading')).to_have_count(0)
        assert writes.count('filing')==1
        query=inbox.get_by_role('searchbox')
        query.fill('tx8899 cafe')
        click(inbox,'All except Trash (1)')
        expect(inbox.locator('.moses-case')).to_contain_text('Back door replacement')
        click(inbox,'Clear filters')
        expect(query).to_have_value('')
        expect(inbox.locator('.moses-inquiry-ticket')).to_have_count(1)
        assert ctx.request.post(base+'/platforms/switch',data={'platform':'sdc'}).ok
        p.reload(wait_until="networkidle")
        interrupt('/sdc/accounting/inbox')
        click(p.locator('#sdcOfficeNav'),'Atlas Center')
        hub=p.get_by_role('dialog',name='Atlas Center')
        click(hub,'Retry loading')
        ticket=hub.locator('.atlas-inbox-card').filter(has_text='Atlas filing example')
        expect(ticket).to_be_visible()
        layouts(hub,'atlas')
        interrupt('/sdc/accounting/inbox')
        click(ticket,'Mark reviewed')
        expect(hub).to_contain_text('Moved to Reviewed')
        click(hub,'Retry loading')
        expect(hub.get_by_role('button',name='Retry loading')).to_have_count(0)
        assert writes.count('filing')==2
        query=hub.get_by_role('searchbox')
        query.fill('buyer example')
        click(hub,'All except Trash (1)')
        expect(ticket).to_be_visible()
        click(hub,'Clear filters')
        query.fill('or2991 cafe')
        hub.locator('.atlas-mail-ticket').click()
        detail=p.get_by_role('dialog',name='Atlas ticket')
        detail.get_by_text('Reply by email',exact=True).click()
        draft=detail.get_by_label('Reply',exact=True)
        draft.fill('We will check and follow up.')
        p.once('dialog',lambda dialog:dialog.dismiss())
        click(detail,'Move to Reviewed')
        expect(draft).to_have_value('We will check and follow up.')
        click(detail,'Save reply draft')
        expect(detail).to_contain_text('Reply saved.')
        click(detail,'Approve and send')
        expect(detail).to_contain_text('Delivery unconfirmed')
        expect(detail.get_by_role('button',name='Approve and send')).to_have_count(0)
        click(detail,'Close')
        click(hub,'Check delivery')
        expect(hub.get_by_role('button',name='Draft reply',exact=True)).to_have_count(0)
        click(hub,'View delivery status')
        expect(draft).to_have_value('We will check and follow up.')
        assert writes.count('reply')==2 and writes.count('filing')==2
        assert not errors,errors
        browser.close()
        print('Passed two center recoveries, scoped searches, one filing each, protected edits and ambiguous delivery without a resend.')


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run',SEED+MORE+'\nuvicorn.run'),check)
