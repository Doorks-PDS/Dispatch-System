"""Exercise office intake using the real browser and an isolated PDS data directory."""
import secrets
from browser_quickbooks_batch_680 import ENV, run_fixture, sync_playwright, expect

password=secrets.token_urlsafe(24)
pin=str(secrets.randbelow(9000)+1000)
center_pin=str(secrets.randbelow(9000)+1000)
server=ENV+f'''import os
os.environ['PDS_MOSES_CENTER_PIN']={center_pin!r}
from main import app
import uvicorn, sys
from types import SimpleNamespace
from app.routers import pds_moses_center as center
center.store(SimpleNamespace(app=app),center.Input(sender='vendor@example.test',subject='Test supplier bill 1001',
             body='PO 00006'), 'fixture-delivery', auto_route=True)
app.state.users_store.create_user(username='intakeqa',name='Intake Tester',email='tester@example.test',role='office_admin',password={password!r},pin={pin!r},active=True)
uvicorn.run(app,host='127.0.0.1',port=int(sys.argv[1]),log_level='warning')
'''


def check(base, chrome, _):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        ctx = browser.new_context(viewport={'width': 390, 'height': 844}, has_touch=True)
        api = ctx.request
        assert not api.get(base+'/pds-moses-center/cases').ok
        for url,data in [('login',dict(username='intakeqa',password=password)),('login-pin',dict(pin=pin))]:
            assert api.post(base+'/auth/'+url,data=data).ok
        assert api.post(base+'/pds-moses-center/unlock',data={'pin':center_pin}).ok
        for subject,body in [('AP102 - A new ticket has been opened','Thank you for contacting the Accounts Payable Service Ticket Center. Your request has been received and logged successfully.\nEmail Reference: Invoice #JS00101'),
                             ('Re: Invoice #JS00102','This email acknowledging the receipt of your batch of invoices was automatically generated.')]:
            assert api.post(base+'/pds-moses-center/cases',data=dict(subject=subject,body=body,sender='ap@example.test')).ok
        for item in api.get(base+'/pds-moses-center/cases').json()['items']:
            if item['kind']=='Invoice receipt confirmation':
                assert item['routing_pending']
                assert api.post(base+'/pds-moses-center/cases/'+item['id'],data={**item,'action':'Approve routing'}).ok
        assert api.post(base+'/pds-moses-center/morning-review').ok
        p=ctx.new_page()
        p.set_default_timeout(30000)
        p.set_default_navigation_timeout(60000)
        expect.set_options(timeout=20000)
        errors=[]
        p.on('pageerror',lambda exc: errors.append(str(exc)))
        p.goto(base+'/ui',wait_until='domcontentloaded')
        rail=p.locator('.pds-office-month>.pds-calendar-rail')
        center=p.locator('.moses-intake[data-moses-inbox]')
        drawer=p.locator('.drawer').last
        vendor=center.locator('.moses-inquiry-ticket').filter(has_text='Test supplier bill 1001')

        def button(parent,name):
            return parent.get_by_role('button',name=name,exact=True)

        def select_queue(name,count):
            tile=center.locator('button[data-queue="'+name+'"]')
            expect(tile).to_have_attribute('aria-label',f'{name} ({count})')
            filters=center.locator('.moses-inbox-filters')
            if not tile.is_visible():
                filters.locator('summary').click()
            tile.click()
            expect(tile).to_have_attribute('aria-pressed','true')

        def case(subject):
            result=api.get(base+'/pds-moses-center/cases')
            assert result.ok
            return next(row for row in result.json()['items'] if row['subject']==subject)

        def more(label):
            vendor.locator('summary').filter(has_text='More actions').click()
            button(vendor,label).click()

        def route(lane,kind):
            drawer.get_by_placeholder('Type to find destination').fill(lane)
            button(drawer,lane).click()
            drawer.get_by_placeholder('Type to find message type').fill(kind)
            button(drawer,kind).click()
            button(drawer,'Approve to '+lane).click()
            expect(p.get_by_text('Edit inquiry routing',exact=True)).to_have_count(0)

        # The calendar opens on scheduling. Full messages stay behind the inbox tab.
        expect(button(rail,'Open work')).to_have_attribute('aria-pressed','true')
        expect(rail.locator('.day-mail')).to_be_hidden()
        expect(rail.get_by_text('Test supplier bill 1001',exact=False)).not_to_be_visible()
        button(rail,'Moses Center').click()
        expect(rail.locator('.pds-rail-body')).to_be_hidden()
        button(rail,'Open full Moses Center').click()
        expect(p.locator('#workspaceTitle')).to_have_text('Moses Center')
        expect(button(center,'Inbox (3)')).to_have_attribute('aria-pressed','true')
        expect(button(center,'Flagged (1)')).to_be_visible()
        select_queue('Inquiries',1)
        expect(vendor).to_contain_text('Verify the sender and original document')
        select_queue('Office',2)
        button(center,'Invoices (2)').click()
        button(center,'Receipt confirmations (2)').click()
        expect(center.locator('.moses-inquiry-ticket')).to_have_count(2)
        for width in (390,1280):
            p.set_viewport_size({'width':width,'height':850})
            assert center.evaluate("e=>[e,e.querySelector('.moses-queue-tiles')].every(n=>n.scrollWidth<=n.clientWidth+2)"),width
        p.set_viewport_size({'width':390,'height':844})
        receipt='Re: Invoice #JS00102'
        button(center.locator('article').filter(has_text=receipt),'Mark reviewed').click()
        expect(button(center,'Receipt confirmations (1)')).to_be_visible()
        assert case(receipt)['inbox_folder']=='Reviewed'

        select_queue('Inquiries',1)
        vendor.locator('.moses-case').click()
        expect(drawer.get_by_role('heading',name='Bill details')).to_be_visible()
        for text in ('00006','1001'):
            expect(drawer.get_by_text(text,exact=True)).to_be_visible()
        expect(drawer).to_contain_text('Confirm the invoice and total before recording the bill.')
        supplier='Test supplier bill 1001'
        pending=case(supplier)
        assert pending['routing_pending'] and pending['review_flag'] and not pending.get('bill_id')
        assert not api.get(base+'/accounting/access').json()['unlocked']
        drawer.locator('.drawer-close').click()
        more('Assign to me')
        expect(vendor).to_contain_text('Assigned to Intake Tester')
        p.once('dialog',lambda dialog: dialog.accept())
        more('Trash')
        select_queue('Trash',1)
        assert case(supplier)['inbox_folder']=='Trash'
        button(vendor,'Restore').click()
        select_queue('Inbox',2)
        assert case(supplier)['inbox_folder']=='Inbox'
        more('Edit / assign')
        route('Reception','Question')
        select_queue('Reception',1)
        assert case(supplier)['kind']=='Question'
        more('Routing and owner')
        route('Accounting','Supplier bill')
        select_queue('Accounting',1)
        vendor.locator('.moses-case').click()
        button(drawer,'Review bill & PO').click()
        unlock=p.locator('form').filter(has=p.get_by_role('heading',name='Accounting Hub',exact=True))
        expect(unlock.get_by_label('Office PIN')).to_have_attribute('type','password')
        button(unlock,'Cancel').click()
        assert not api.get(base+'/accounting/access').json()['unlocked']
        routed=case(supplier)
        assert routed['lane']=='Accounting' and not routed['routing_pending'] and not routed.get('bill_id')
        drawer.locator('.drawer-close').click()
        expect(button(center,'Accounting (1)')).to_have_attribute('aria-pressed','true')
        p.set_viewport_size({'width':1280,'height':860})
        p.locator('#headerCalendarBtn').click()
        button(rail,'Expand Open work into Ready to schedule').click()
        button(p.locator('.pds-expanded-work'),'Moses Inquiries (0)').click()
        expect(p.locator('.pds-expanded-work')).to_have_count(0)
        expect(button(center,'Inbox (2)')).to_have_attribute('aria-pressed','true')
        select_queue('Inquiries',0)
        select_queue('Reception',0)
        button(center,'Enter email manually').click()
        drawer.get_by_label('From',exact=True).fill('Fixture Customer <office@example.test>')
        drawer.get_by_label('Subject',exact=True).fill('Work order for review')
        drawer.get_by_label('Original email').fill('Please accept the work order. Need help at 100 Example Way.')
        button(drawer,'Add for review').click()
        expect(drawer.get_by_role('heading',name='Work order for review',exact=True)).to_be_visible()
        drawer.locator('summary').filter(has_text='Edit intake details').click()
        button(drawer,'Approve routing to Reception').click()
        expect(button(drawer,'Create dispatch job')).to_be_visible()
        expect(drawer.get_by_label('Jobsite',exact=True)).to_have_value('100 Example Way')
        expect(drawer.get_by_label('Office note')).to_be_visible()
        p.on('dialog',lambda dialog:dialog.accept())
        drawer.get_by_label('Office note').fill('Internal only')
        button(drawer,'Create dispatch job').click()
        expect(button(drawer,'Reopen')).to_be_visible()
        row=case('Work order for review')
        assert row['state']=='Approved' and row['job_id'] and row['acceptance'] and row['note']=='Internal only'
        assert not errors,errors
        print('Verified inbox review, supplier safeguards, assignment, routing, restore and approved dispatch in an isolated company.')
        browser.close()


if __name__=='__main__':
    run_fixture(server,check)
