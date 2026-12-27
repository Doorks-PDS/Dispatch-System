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
            ('Another order ready for pickup','PO # PO-00216 is now ready in will call.'),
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
        page.get_by_role('button',name='Draft estimate',exact=True).click()
        expect(page.locator('#doc_work')).to_have_value(re.compile('Proposal Includes -.*rear exit sweep',re.S|re.I))
        assert page.locator('#doc_work').is_editable()
        inbox()
        page.get_by_role('button',name='Review bill & PO',exact=True).click()
        bill=page.locator('.drawer').filter(has=page.get_by_role('button',name='Approve and record bill'))
        expect(bill.get_by_label('Supplier invoice #',exact=True)).to_have_value('A-123')
        expect(bill.get_by_label('Bill total',exact=True)).to_have_value('124.50')
        inbox()
        page.get_by_role('button',name='Review pickup & PO').click()
        expect(page.locator('.drawer-title').filter(has_text='Review will-call pickup')).to_be_visible()
        expect(page.get_by_role('button',name='Approve PO link',exact=True)).to_be_disabled()
        expect(page.locator('.drawer').last).to_contain_text('PO-00216')
        expect(page.locator('.drawer').last.locator('.moses-order-choice')).to_contain_text('QA Supply')
        inbox()
        page.get_by_role('button',name='Review customer PO').click()
        expect(page.get_by_text(re.compile('No matching jobs'))).to_be_visible()
        expect(page.get_by_role('button',name='Approve PO link',exact=True)).to_be_disabled()
        rows=api.get(base+'/pds-moses-center/cases').json()['items']
        linked=next(r for r in rows if r['subject']=='Order ready for pickup')
        assert linked['state']=='Approved' and linked['order_id']=='qa-po'
        missing=next(r for r in rows if r['subject']=='Another order ready for pickup')
        assert missing['state']=='Review' and not missing.get('order_id')
        assert len(rows)==5 and all(not r['routing_pending'] and not r.get('bill_id') and not r.get('job_id') and not r.get('reply_id') for r in rows)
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
        accept=packet.get_by_role('button',name='Accept',exact=True)
        expect(packet).to_contain_text('PDS single-tech minimum · $400')
        expect(accept).to_be_visible()
        page.once('dialog',lambda dialog:dialog.dismiss())
        accept.click()
        assert not external and api.get(base+'/pds-moses-center/cases').json()['items'][0]['state']=='Review'
        shared=body.replace('/test/accept','/test/survey').replace('/test/decline','/test/survey')
        assert api.post(base+'/pds-moses-center/cases',data=dict(sender='operator@example.test',subject='Pending acceptance Work Order WO-4451',body=shared)).ok
        inbox()
        page.locator('.moses-case').filter(has_text='WO-4451').click()
        expect(packet.get_by_role('button',name='Review and respond')).to_be_visible()
        expect(packet.get_by_role('button',name='Accept',exact=True)).to_have_count(0)
        assert not external
        for width in (320,390,768,1280):
            page.set_viewport_size({'width':width,'height':840})
            button=packet.get_by_role('button',name='Review and respond')
            button.scroll_into_view_if_needed()
            bounds=button.bounding_box()
            assert 0<=bounds['x'] and bounds['x']+bounds['width']<=width+1 and bounds['height']>=44

        assert api.post(base+'/pds-moses-center/cases',data=dict(sender='site@example.test',subject='Annual paperwork request',body='Please provide your COI and updated W-9.')).ok
        inbox()
        ticket=page.locator('.moses-inquiry-ticket').filter(has_text='Annual paperwork request')
        expect(ticket).to_contain_text('Document request')
        ticket.get_by_role('button',name='Quick reply').click()
        expect(page.get_by_label('Reply',exact=True)).to_have_value(re.compile('certificate of insurance and W-9'))
        file_input=page.get_by_label('Choose current office PDFs')
        file_input.set_input_files(dict(name='example-certificate.pdf',mimeType='application/pdf',buffer=b'%PDF-1.4\nsynthetic QA\n%%EOF'))
        save=page.get_by_role('button',name='Save for approval',exact=True)
        save.click()
        remove=page.get_by_role('button',name='Remove example-certificate.pdf')
        expect(remove).to_be_visible()
        expect(page.get_by_role('button',name='Approve and send')).to_be_enabled()
        remove.click()
        expect(page.get_by_role('button',name='Approve and send')).to_be_disabled()
        save.click()
        expect(page.get_by_text('No attachment',exact=True)).to_be_visible()
        # Record a synthetic bill through the approval API, then check how a second
        # delivery of the same bill appears to the next reviewer.
        saved=next(row for row in api.get(base+'/pds-moses-center/cases').json()['items'] if row['subject']=='Supplier invoice')
        record=api.post(base+'/pds-moses-center/cases/'+saved['id']+'/supplier-bill',data={
            'version':saved['version'],'order_id':'qa-po','bill_number':'A-123','amount':'124.50','bill_date':'2026-12-11'})
        assert record.ok,record.text()
        assert api.post(base+'/pds-moses-center/cases',data=dict(sender='vendor@example.test',subject='Supplier invoice copy',
            body='Supplier invoice # A-123\nPO # PO-00321\nInvoice total: $124.50')).ok
        inbox()
        expect(page.locator('[data-moses-inbox]')).to_be_visible()
        expect(page.locator('[data-moses-inbox]')).to_contain_text('Supplier invoice copy')
        page.get_by_role('button',name='Review bill & PO',exact=True).click()
        expect(page.get_by_text('An existing bill matches',exact=False)).to_be_visible()
        expect(page.get_by_role('button',name='Link selected bill')).to_be_enabled()
        assert len(api.get(base+'/accounting-ledger/pds/bills').json()['items'])==1
        print('Shared survey, document Quick reply, PDF selection, removal and reapproval verified.',flush=True)
        print('Acceptance flag, issuer, service address, NTE, scope and canceling the portal decision verified.',flush=True)
        print('Estimate, supplier bill, automatic pickup link, missing pickup and unmatched customer PO verified.',flush=True)
        browser.close()


if __name__=='__main__':run_fixture(SERVER,check)
