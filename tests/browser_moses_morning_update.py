"""Reopen a consumed daily review and inspect a real mailbox fixture via the calendar and inbox."""
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


MAIL = """
from datetime import datetime, timezone
from app.routers import pds_moses_center as center, pds_purchase_orders as orders
from app.services import moses_mail_actions
from types import SimpleNamespace
class Clock(datetime):
    @classmethod
    def now(cls,tz=None):
        return datetime(2026,12,17,17,tzinfo=timezone.utc).astimezone(tz)
center.datetime=Clock
request=SimpleNamespace(app=app,state=SimpleNamespace())
path,_=orders._paths(request)
orders._write(path,[dict(id='a',po_number='PO-201',status='Ordered',supplier='Test Co')])
for i,(subject,body) in enumerate([
    ('Order confirmation PO-201','Order confirmed.'),
    ('Dock door service','Please repair our broken closer.')
]):
    item=center.Input(sender='Buyer <office@example.test>',subject=subject,body=body)
    center.store(request,item,str(i),auto_route=True,mail=dict(mail_to=['office@example.test'],mail_trust='office'))
    moses_mail_actions.process(request,str(i))
"""


def check(base,chrome,screenshots):
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        context=browser.new_context(timezone_id='America/Los_Angeles')
        api=context.request
        assert api.post(base+'/auth/login',data={'username':'documentqa','password':TEST_PASSWORD}).ok
        assert api.post(base+'/auth/login-pin',data={'pin':TEST_PIN}).ok
        assert api.post(base+'/pds-moses-center/morning-review').json()['show']
        page=context.new_page()
        errors=[]
        page.on('pageerror',lambda error:errors.append(str(error)))
        page.set_default_timeout(6500)
        page.goto(base+'/ui?morning=1')
        box=page.locator('#pdsMorningReview')
        expect(box.get_by_text('Emails received')).to_be_visible()
        expect(box.get_by_text('Order confirmation',exact=True)).to_be_visible()
        expect(box.get_by_text('Potential dispatch',exact=True)).to_be_visible()
        for width in (1280,390,320):
            page.set_viewport_size({'width':width,'height':840})
            assert box.evaluate('e=>e.scrollWidth<=e.clientWidth+1')
        box.get_by_text('Last 7 days').click()
        expect(box.get_by_text('Last 7 days')).to_have_attribute('aria-pressed','true')
        box.get_by_text('Emails received').click()
        expect(box.get_by_text('Dock door service',exact=False)).to_be_visible()
        box.get_by_text('Dock door service',exact=False).click()
        expect(page.get_by_text('Review email',exact=True)).to_be_visible()
        page.locator('.drawer').last.locator('.drawer-close').click()
        page.get_by_role('button',name='Morning update',exact=True).first.click()
        box.get_by_text('Refresh',exact=True).click()
        box.get_by_text('Order confirmation',exact=True).click()
        box.get_by_text('PO-201 · Order confirmation PO-201',exact=True).click()
        expect(page.get_by_text('Linked by Moses · PO-201 · Order confirmation',exact=True)).to_be_visible()
        assert not errors,errors
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run',MAIL+'\nuvicorn.run'),check)
