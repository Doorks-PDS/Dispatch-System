"""Check a read-only exception in the daily reminder, inbox and calendar on an isolated app."""
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


SEED="""
import json
from types import SimpleNamespace
from app.routers import pds_moses_center as center
req=SimpleNamespace(app=app,state=SimpleNamespace())
item=center.Input(sender='Accounts <accounts@example.test>',subject='Deposit confirmation',body='This receipt needs a second look.')
ident=center.store(req,item,'receipt-example',mail=dict(mail_to=['office@example.test']))
with center.database(req) as db:
    row=json.loads(db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()[0])
    row.update(lane='Accounting',kind='Payment inquiry',auto_reason='Compare this notice with the payment ledger.',
        payment_confirmation=dict(kind='Customer payment',amount='128.17',date='2026-12-14',reference='ABC111',party='Example payer'))
    db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),ident))
"""


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport=dict(width=1320,height=900))
        api=ctx.request
        for path,data in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+'/auth/'+path,data=data).ok
        page=ctx.new_page()
        page.set_default_timeout(7000)
        errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(base+'/ui?morning=1')
        box=page.locator('#pdsMorningReview')
        flag=box.locator('.morning-flagged')
        expect(flag).to_contain_text('Flagged message')
        flag.locator('summary').click()
        for width in (1320,390,320):
            page.set_viewport_size(dict(width=width,height=840))
            expect(flag.get_by_text('Compare this notice with the payment ledger.')).to_be_visible()
            assert box.evaluate('e=>e.scrollWidth<=e.clientWidth+1')
        flag.locator('button.morning-item').click()
        expect(page.locator('.moses-review-summary')).to_contain_text('ABC111')
        expect(page.locator('.moses-review-summary')).to_contain_text('$128.17')
        page.locator('.drawer').last.locator('.drawer-close').click()
        expect(page.locator('.moses-flag-tag')).to_be_visible()
        expect(page.locator('.moses-queue-title')).to_have_text('Flagged')
        api.post(base+'/pds-moses-center/morning-review')
        page.goto(base+'/ui')
        rail=page.locator('.pds-office-month>.pds-calendar-rail')
        rail.get_by_role('button',name='Moses Center',exact=True).click()
        queue=rail.get_by_label('Message queue')
        queue.select_option('Flagged')
        flagged=rail.locator('.day-flagged')
        expect(flagged).to_contain_text('Compare this notice')
        assert flagged.evaluate('e=>e.scrollWidth<=e.clientWidth+1')
        rail.get_by_role('button',name='Mark reviewed',exact=True).click()
        expect(flagged).to_have_count(0)
        assert not api.get(base+'/pds-moses-center/morning-update').json().get('ready_work')
        assert not errors,errors
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run',SEED+'\nuvicorn.run'),check)
