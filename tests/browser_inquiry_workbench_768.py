"""Use real local inbox buttons to prepare work, with distinct financial and job approvals."""
import re
from playwright.sync_api import expect, sync_playwright
from browser_office_review_765 import SERVER, ACCOUNT_PIN, CENTER_PIN, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1240,'height':840})
        api=ctx.request
        for path,body in [('/auth/login',dict(username='documentqa',password=TEST_PASSWORD)),('/auth/login-pin',dict(pin=TEST_PIN)),
                         ('/pds-moses-center/unlock',dict(pin=CENTER_PIN)),('/accounting/unlock',dict(pin=ACCOUNT_PIN))]:
            assert api.post(base+path,data=body).ok
        samples=[
            ('Quote request','Customer: Example Site\nRequested work: Replace the rear exit sweep.'),
            ('Supplier invoice','Supplier invoice # A-123\nPO # PO-00321\nInvoice total: $124.50'),
            ('Order ready for pickup','PO # PO-00321 is now ready in will call.'),
            ('Customer purchase order','Please find our purchase order # UNKNOWN-90100 attached.'),
        ]
        for subject,body in samples:
            assert api.post(base+'/pds-moses-center/cases',data=dict(sender='vendor@example.test',subject=subject,body=body)).ok
        page=ctx.new_page()
        page.set_default_timeout(9000)
        def inbox():
            page.goto(base+'/ui')
            page.locator('#navReceptionist').click()
        inbox()
        page.get_by_role('button',name='Route & review estimate',exact=True).click()
        expect(page.locator('#doc_work')).to_have_value(re.compile('Proposal Includes -.*rear exit sweep',re.S|re.I))
        assert page.locator('#doc_work').is_editable()
        inbox()
        page.get_by_role('button',name='Route & review supplier bill',exact=True).click()
        bill=page.locator('.drawer').filter(has=page.get_by_role('button',name='Approve and record bill'))
        expect(bill.get_by_label('Supplier invoice #',exact=True)).to_have_value('A-123')
        expect(bill.get_by_label('Bill total',exact=True)).to_have_value('124.50')
        inbox()
        page.get_by_role('button',name='Route & review pickup & PO').click()
        expect(page.locator('.drawer-title').filter(has_text='Review will-call pickup')).to_be_visible()
        expect(page.get_by_role('button',name='Approve PO link',exact=True)).to_be_visible()
        inbox()
        page.get_by_role('button',name='Route & review customer PO').click()
        expect(page.get_by_text(re.compile('No matching jobs'))).to_be_visible()
        expect(page.get_by_role('button',name='Approve PO link',exact=True)).to_be_disabled()
        rows=api.get(base+'/pds-moses-center/cases').json()['items']
        assert len(rows)==4 and all(not r['routing_pending'] and not r.get('bill_id') and not r.get('job_id') and not r.get('reply_id') for r in rows)
        # Provider decisions never fire when Moses reads or displays the email.
        external=[]
        ctx.route('https://*.officetrax.com/**',lambda route:(external.append(route.request.url),route.abort()))
        body=('Click below to accept or decline the work order.\nManagement company: Sample Management\n'
              'Site name: Rear Entrance Store\nSite Address: 15 Example Road\nNot to Exceed Amount: $425.00\n'
              'Description of work: Rear entrance will not latch.\nAccept<https://dispatch.officetrax.com/test/accept>\n'
              'Decline<https://dispatch.officetrax.com/test/decline>')
        assert api.post(base+'/pds-moses-center/cases',data=dict(sender='operator@example.test',subject='Pending acceptance Work Order WO-4450',body=body)).ok
        inbox()
        ticket=page.locator('.moses-inquiry-ticket').filter(has_text='WO-4450')
        expect(ticket).to_contain_text('Check work order acceptance')
        ticket.locator('.moses-case').click()
        packet=page.locator('.moses-order-review')
        for fact in ['Sample Management','Rear Entrance Store','15 Example Road','$425.00','Rear entrance will not latch.']:
            expect(packet).to_contain_text(fact)
        accept=packet.get_by_role('link',name='Open provider’s Accept link')
        expect(accept).to_have_attribute('href','https://dispatch.officetrax.com/test/accept')
        page.once('dialog',lambda dialog:dialog.dismiss())
        accept.click()
        assert not external and api.get(base+'/pds-moses-center/cases').json()['items'][0]['state']=='Review'
        print('Acceptance flag, issuer, service address, NTE, scope and canceling the portal decision verified.',flush=True)
        print('One-click estimate, supplier bill, pickup and unmatched customer PO verified. Each left a reviewable record.',flush=True)
        browser.close()


if __name__=='__main__':run_fixture(SERVER,check)
