"""Exercise the reply-only card through the admin inbox on desktop and mobile."""
from playwright.sync_api import expect, sync_playwright

from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture

SEED = """
from types import SimpleNamespace
from app.routers import pds_moses_center as center
from app.services import sdc_mail_intake as atlas
import json
req=SimpleNamespace(app=app,state=SimpleNamespace())
atlas.ingest(req,'atlas-manual-example',center.Input(sender='buyer@example.test',subject='Atlas filing example',
                                                   body='Could we schedule a discussion?'),[],[])
order=center.store(req,center.Input(sender='buyer@example.test',subject='Example sent a new Purchase Order PO16500',
                                    body='A new order is ready. UPS shipping terms.'),'legacy-order',auto_route=True)
with center.database(req) as db:
    old=json.loads(db.execute('SELECT data FROM cases WHERE id=?',(order,)).fetchone()[0])
    old.update(kind='Shipment',lane='Parts & shipping',carrier='UPS',state='Resolved',routing_pending=True,
               history=[{'action':'Resolve','at':'2026-01-01','actor':'Office'}])
    db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(old),order))
for label in ('Desktop','Phone'):
    ident=center.store(req,center.Input(sender='office@example.test',subject=label+' accepted work',
                                        body='Please send a technician.'),label,auto_route=True)
    with center.database(req) as db:
        r=json.loads(db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()[0])
        r.update(state='Approved',kind='Service request',routing_pending=False)
        db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(r),ident))
"""


def check(base, chrome, _):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context()
        for path,data in [('login',{'username':'documentqa','password':TEST_PASSWORD}),('login-pin',{'pin':TEST_PIN})]:
            assert ctx.request.post(base+'/auth/'+path,data=data).ok
        page=ctx.new_page()
        errors=[]
        page.on('pageerror',lambda exc:errors.append(str(exc)))
        for width,label in [(1360,'Desktop'),(390,'Phone')]:
            page.set_viewport_size({'width':width,'height':820})
            page.goto(base+'/ui')
            page.locator('#navReceptionist').evaluate('e=>e.click()')
            card=page.locator('.moses-inquiry-ticket').filter(has_text=label+' accepted work')
            expect(card.get_by_role('button',name='Draft reply')).to_be_visible()
            card.get_by_role('button',name='Mark reviewed').click()
            expect(card).to_have_count(0)
            page.get_by_role('button',name='Open Reviewed',exact=True).click()
            expect(card).to_be_visible()
            resolved=page.locator('.moses-inquiry-ticket').filter(has_text='Example sent a new Purchase Order')
            expect(resolved).to_contain_text('Customer purchase order')
            expect(resolved).to_contain_text('Resolved')
            expect(resolved).not_to_contain_text('Needs review')
            page.once('dialog',lambda dialog:dialog.accept())
            card.get_by_role('button',name='Trash',exact=True).click()
            page.get_by_role('button',name='Open Trash',exact=True).click()
            card.get_by_role('button',name='Restore',exact=True).click()
            page.get_by_role('button',name='Open Inbox',exact=True).click()
            expect(card.get_by_role('button',name='Draft reply')).to_be_visible()
        assert ctx.request.post(base+'/platforms/switch',data={'platform':'sdc'}).ok
        page.set_viewport_size({'width':1360,'height':820})
        page.reload()
        page.get_by_role('button',name='Atlas Center',exact=True).click()
        listing=page.get_by_role('dialog',name='Atlas Center',exact=True)
        ticket=listing.get_by_role('button',name='Atlas filing example',exact=False)
        for source, action, dest in [('Needs review','Move to Reviewed','Reviewed'),
                                     ('Reviewed','Move to Trash','Trash'),
                                     ('Trash','Return to inbox','Needs review')]:
            listing.get_by_role('button',name=source,exact=True).click()
            if dest=='Reviewed':
                listing.locator('article').filter(has_text='Atlas filing example').get_by_role('button',name='Mark reviewed').click()
            else:
                ticket.click()
                if dest=='Trash':
                    page.once('dialog',lambda dialog:dialog.accept())
                page.get_by_role('dialog',name='Atlas ticket').get_by_role('button',name=action,exact=True).click()
            expect(ticket).to_have_count(0)
            if dest=='Trash':
                listing.get_by_text('Filter by type or history',exact=True).click()
            listing.get_by_role('button',name=dest,exact=True).click()
            expect(ticket).to_be_visible()
        assert not errors,errors
        browser.close()
        print('PASS filing, trash, restore, and approved work on desktop and mobile, plus Atlas reviewed mail.')


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run',SEED+'\nuvicorn.run'),check)
