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
        p=ctx.new_page()
        p.set_default_timeout(6500)
        p.goto(base+'/ui')
        rail=p.locator('.pds-calendar-rail').first
        expect(rail.get_by_role('button',name='Moses Inquiries (1)')).to_be_visible()
        expect(rail.get_by_role('button',name='Test supplier bill 1001',exact=True)).to_have_count(0)
        rail.get_by_role('button',name='Moses Inquiries (1)').click()
        expect(p.locator('#workspaceTitle')).to_have_text('Moses Center')
        expect(p.get_by_role('button',name='Inquiries (1)',exact=True)).to_have_attribute('aria-pressed','true')
        p.get_by_role('button',name='Office (2)',exact=True).click()
        p.get_by_role('button',name='Invoices (2)',exact=True).click()
        p.get_by_role('button',name='Receipt confirmations (2)',exact=True).click()
        expect(p.locator('.moses-inquiry-ticket')).to_have_count(2)
        for width in (390,1280):
            p.set_viewport_size({'width':width,'height':850})
            layout=p.locator('.moses-queue-tiles').evaluate('(n)=>({content:n.scrollWidth,width:n.clientWidth,columns:getComputedStyle(n).gridTemplateColumns,viewport:innerWidth})')
            assert layout['content']<=layout['width']+1,layout
        p.set_viewport_size({'width':390,'height':844})
        p.get_by_role('button',name='File in history').first.click()
        expect(p.get_by_role('button',name='Receipt confirmations (1)',exact=True)).to_be_visible()
        p.get_by_role('button',name='Inquiries (1)',exact=True).click()
        p.locator('.moses-case').filter(has_text='Test supplier bill 1001').click()
        expect(p.get_by_text('Bill 1001 · PO 00006')).to_be_visible()
        expect(p.get_by_role('button',name='Review bill & PO')).to_have_count(0)
        p.locator('.drawer-close:visible').last.click()
        reminder=p.locator('#pdsMorningReview').get_by_role('button',name='Dismiss')
        if reminder.is_visible():reminder.click()
        p.locator('.moses-inquiry-ticket summary').filter(has_text='More actions').click()
        p.get_by_role('button',name='Assign to me',exact=True).click()
        expect(p.locator('.moses-case')).to_contain_text('Assigned to Intake Tester')
        p.once('dialog',lambda dialog: dialog.accept())
        p.locator('.moses-inquiry-ticket summary').filter(has_text='More actions').click()
        p.get_by_role('button',name='Trash',exact=True).click()
        p.get_by_role('button',name='Trash (1)',exact=True).click()
        p.get_by_role('button',name='Restore',exact=True).click()
        p.get_by_role('button',name='Inquiries (1)',exact=True).click()
        p.locator('.moses-inquiry-ticket summary').filter(has_text='More actions').click()
        p.get_by_role('button',name='Edit / assign',exact=True).click()
        drawer=p.locator('.drawer').last
        drawer.get_by_placeholder('Type to find destination').fill('Reception')
        drawer.get_by_role('button',name='Reception',exact=True).click()
        drawer.get_by_placeholder('Type to find message type').fill('Question')
        drawer.get_by_role('button',name='Question',exact=True).click()
        drawer.get_by_role('button',name='Approve to Reception').click()
        expect(p.get_by_role('button',name='Reception (1)',exact=True)).to_have_attribute('aria-pressed','true')
        p.get_by_role('button',name='Routing and owner',exact=True).click()
        drawer=p.locator('.drawer').last
        drawer.get_by_placeholder('Type to find destination').fill('Accounting')
        drawer.get_by_role('button',name='Accounting',exact=True).click()
        drawer.get_by_placeholder('Type to find message type').fill('Supplier bill')
        drawer.get_by_role('button',name='Supplier bill',exact=True).click()
        drawer.get_by_role('button',name='Approve to Accounting').click()
        p.get_by_role('button',name='Accounting (1)',exact=True).click()
        p.get_by_role('button',name='Test supplier bill 1001',exact=False).last.click()
        expect(p.get_by_role('button',name='Review bill & PO')).to_be_visible()
        p.locator('.drawer-close:visible').last.click()
        expect(p.get_by_role('button',name='Accounting (1)',exact=True)).to_have_attribute('aria-pressed','true')
        p.locator('#headerCalendarBtn').click()
        expect(rail.get_by_role('button',name='Moses Inquiries (0)')).to_be_visible()
        p.set_viewport_size({'width': 1280, 'height': 860})
        rail.get_by_role('button',name='Expand Open work into Ready to schedule').click()
        p.locator('.pds-expanded-work').get_by_role('button',name='Moses Inquiries (0)').click()
        expect(p.locator('.pds-expanded-work')).to_have_count(0)
        expect(p.get_by_role('button',name='Inquiries (0)',exact=True)).to_have_attribute('aria-pressed','true')
        p.get_by_role('button',name='Reception (0)',exact=True).click()
        p.get_by_role('button',name='Enter email manually',exact=True).click()
        p.get_by_label('From',exact=True).fill('Fixture Customer <office@example.test>')
        p.get_by_label('Subject',exact=True).fill('Work order for review')
        p.get_by_label('Original email').fill('Please accept the work order. Need help at 100 Example Way.')
        p.get_by_role('button',name='Add for review').click()
        p.get_by_role('button',name='Approve routing to Reception',exact=True).click()
        expect(p.get_by_label('Jobsite')).to_have_value('100 Example Way')
        expect(p.get_by_label('Office note')).to_be_visible()
        p.on('dialog',lambda dialog:dialog.accept())
        p.get_by_label('Office note').fill('Internal only')
        p.get_by_role('button',name='Approve dispatch',exact=True).click()
        expect(p.get_by_role('button',name='Reopen',exact=True)).to_be_visible()
        row=api.get(base+'/pds-moses-center/cases').json()['items'][0]
        assert row['state']=='Approved' and row['job_id'] and row['acceptance']
        print('Verified manual intake, source review, acceptance flag and approved job in browser.')
        browser.close()


if __name__=='__main__':
    run_fixture(server,check)
