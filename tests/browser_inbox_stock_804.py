"""Use a fresh isolated server for an office example and an item-link exception."""
from playwright.sync_api import expect, sync_playwright
from network_office_review_773 import server, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture
from secrets import randbelow

PIN=str(randbelow(9000)+1000)
SEED="""
from app.routers import pds_moses_center as center, pds_purchase_orders as po
from app.services import pds_desktop_stock
from types import SimpleNamespace
req=SimpleNamespace(app=app,state=SimpleNamespace())
item=center.Input(sender='Office <team@example.test>',subject='Fw: Sample customer correspondence',
    body='Hello, could you send us the measurements when you have a moment?')
center.store(req,item,'office-qa-804',auto_route=True,mail=dict(mail_trust='office'))
stock_path=pds_desktop_stock.path(req)
stock_path.parent.mkdir(parents=True,exist_ok=True)
po._write(stock_path,dict(scope='demo',checked='2026-12-12T12:00:00Z',added=7,
    review=[dict(number='123',reason='Link each Desktop item to one active physical part')]))
"""


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport=dict(width=1300,height=900))
        api=ctx.request
        for path,data in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+'/auth/'+path,data=data).ok
        api.post(base+'/pds-moses-center/morning-review')
        page=ctx.new_page()
        page.set_default_timeout(8500)
        errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.goto(base+'/ui')
        page.locator('#navReceptionist').click()
        page.get_by_role('button',name='Fw: Sample customer correspondence').click()
        page.once('dialog',lambda d:d.accept())
        page.get_by_role('button',name='Use my reply as an example').click()
        expect(page.get_by_role('button',name='Remove reply example')).to_be_visible()
        page.get_by_role('button',name='Close Review email').click()
        page.get_by_role('button',name='Reply examples',exact=True).click()
        expect(page.get_by_text('1 distinct office reply found')).to_be_visible()
        page.get_by_role('button',name='Close Office reply examples').click()
        page.locator('#navAccounting').click()
        page.get_by_label('Office PIN').fill(PIN)
        page.get_by_role('button',name='Unlock',exact=True).click()
        page.get_by_role('button',name='Inventory & Receiving',exact=False).first.click()
        page.get_by_role('button',name='Receive purchase orders',exact=True).click()
        page.get_by_text('7 units added last sync',exact=False).click()
        expect(page.get_by_text('Link each Desktop item',exact=False)).to_be_visible()
        assert not errors,errors
        browser.close()


if __name__=='__main__':
    run_fixture(server.replace('uvicorn.run(',SEED+'\nos.environ["DOORKS_ACCOUNTING_PIN"]='+repr(PIN)+'\nuvicorn.run('),check)
