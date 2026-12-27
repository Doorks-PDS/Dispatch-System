"""Review two earlier ad receipts without posting, replying or changing a ticket."""
from playwright.sync_api import sync_playwright, expect
from browser_document_integrity_719 import SERVER,TEST_PASSWORD,TEST_PIN
from browser_moses_office_662 import run_fixture

SEED="""
from types import SimpleNamespace
from app.services import sdc_mail_intake as inbox
import json
req=SimpleNamespace(app=app)
with inbox.database(req) as db:
    # Existing auto-checked arrivals have already advanced to revision two.
    for i in range(2):
        sender='Meta <ads@support.facebookmail.com>'
        ident='example'+str(i)
        body='Meta ads receipt\\nPayment date: Dec 24, 2026\\nAmount paid: $25.00 USD\\n'
        if not i: body+='Transaction ID: 884421-001'
        db.execute('INSERT INTO tickets (id,source,received,subject,sender,original_sender,body,kind,fields,warnings,version) VALUES (?,?,?,?,?,?,?,?,?,?,2)',
             (ident,ident,'2026-12-24','Meta ads receipt '+str(i),sender,sender,body,'Inquiry',json.dumps({'auto_intake':'checked'}),'[]'))
"""


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        for width in (1280,390,320):
            ctx=browser.new_context(viewport={'width':width,'height':890})
            api=ctx.request
            for path,data in [('/auth/login',dict(username='documentqa',password=TEST_PASSWORD)),
                              ('/auth/login-pin',dict(pin=TEST_PIN)),('/platforms/switch',dict(platform='sdc'))]:
                assert api.post(base+path,data=data).ok
            page=ctx.new_page()
            errors=[]
            page.on('pageerror',lambda err:errors.append(str(err)))
            page.goto(base+'/ui',wait_until='networkidle')
            if width<500:
                page.get_by_role('button',name='Open navigation').click()
            page.locator('#sdcOfficeNav').get_by_role('button',name='Atlas Center',exact=True).click()
            queue=page.get_by_role('button',name='Meta receipts',exact=True)
            expect(queue).to_contain_text('2')
            queue.click()
            cards=page.locator('.atlas-mail-ticket')
            expect(cards).to_have_count(2)
            expect(cards.filter(has_text='receipt 1')).to_contain_text('Check transaction ID')
            assert queue.evaluate('e=>e.getBoundingClientRect().right<=innerWidth+1')
            cards.filter(has_text='receipt 0').click()
            dialog=page.get_by_role('dialog',name='Atlas ticket')
            expect(dialog.get_by_label('Invoice or receipt number')).to_have_value('884421-001')
            expect(dialog.get_by_label('I verified this expense was paid.')).not_to_be_checked()
            expect(dialog.get_by_role('button',name='File paid expense')).to_be_visible()
            rows=api.get(base+'/sdc/accounting/inbox').json()['items']
            assert all(r['state']=='Review' and not r.get('filed_in') and r['version']==2 for r in rows), [(r['state'],r['version']) for r in rows]
            assert not errors,errors
            print('Passed ad review at',width,flush=True)
            ctx.close()
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run(',SEED+'\nuvicorn.run('),check)
