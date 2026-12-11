"""Check the populated supplier bill and permitted field edits on both ticket types."""
import secrets
from browser_document_integrity_719 import SERVER as DOCUMENT_SERVER, TEST_PASSWORD, TEST_PIN, CENTER_PIN
from browser_moses_office_662 import run_fixture
from playwright.sync_api import sync_playwright, expect

ACCOUNT_PIN=str(secrets.randbelow(9000)+1000)
SEED="""
from pathlib import Path
import json
orders=Path(s.data_dir)/'pds_purchase_orders'
orders.mkdir(exist_ok=True)
(orders/'records.json').write_text(json.dumps([dict(id='qa-po',po_number='PO-00321',vendor='QA Supply',status='Ordered',total=124.50)]))
"""
SERVER="import os\nos.environ['DOORKS_ACCOUNTING_PIN']="+repr(ACCOUNT_PIN)+"\n"+DOCUMENT_SERVER.replace('uvicorn.run(',SEED+'\nuvicorn.run(')


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1280,'height':900})
        api=ctx.request
        for url,data in [('/auth/login',dict(username='documentqa',password=TEST_PASSWORD)),('/auth/login-pin',dict(pin=TEST_PIN)),
                         ('/pds-moses-center/unlock',dict(pin=CENTER_PIN)),('/accounting/unlock',dict(pin=ACCOUNT_PIN))]:
            assert api.post(base+url,data=data).ok
        bill=dict(subject='Supplier invoice B-774',sender='vendor@example.test',body='Purchase order: PO-00321\nSales order: S-11\nInvoice #B-774\nInvoice date: 12/08/2026\nDue date: 01/07/2027\nAmount due: $124.50')
        assert api.post(base+'/pds-moses-center/cases',data=bill).ok
        p=ctx.new_page()
        p.set_default_timeout(7000)
        p.goto(base+'/ui')
        p.locator('#navReceptionist').click()
        p.get_by_role('button',name='Approve to Accounting').click()
        p.locator('.moses-queue-tile[data-queue="Accounting"]').click()
        p.locator('.moses-case').filter(has_text=bill['subject']).click()
        p.get_by_role('button',name='Review bill & PO').click()
        form=p.locator('.drawer').last
        for label,value in [('Purchase order','qa-po'),('Vendor order #','S-11'),('Supplier invoice #','B-774'),
                            ('Bill total','124.50'),('Bill date','2026-12-08'),('Due date','2027-01-07')]:
            expect(form.get_by_label(label,exact=True)).to_have_value(value)
        for width in [390,768,1280]:
            p.set_viewport_size({'width':width,'height':850})
            assert form.locator('fieldset').evaluate('e=>e.scrollWidth<=e.clientWidth+1')
            if width==390:
                field=form.get_by_label('Vendor order #',exact=True)
                field.focus()
                assert field.evaluate('e=>parseFloat(getComputedStyle(e).fontSize)>=16')
                assert p.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
        form.get_by_role('button',name='Approve and record bill').click()
        expect(p.locator('.drawer-title').filter(has_text='Review supplier bill')).to_have_count(0)
        filed=api.get(base+'/pds-moses-center/cases').json()['items'][0]
        assert filed['bill_id'] and filed['vendor_order_number']=='S-11'
        print('Supplier bill prefill, exact PO match, responsive form and approved filing passed.',flush=True)
        for kind in ['dispatch','sales_lead']:
            customer='Ticket QA '+kind
            response=api.post(base+'/calendar/jobs',data=dict(customer=customer,contact='Test Contact',address='21 Example Way',phone='555-0100',kind=kind,date='2026-12-12'))
            assert response.ok,response.text()
            ident=response.json()['job']['id']
            p.goto(base+'/ui')
            p.locator('#navAllJobs').click()
            p.locator('.jobrow').filter(has_text=customer).first.click()
            ticket=p.locator('.drawer').last
            for label in ['Address','Contact','Phone','Email']:
                expect(ticket.get_by_role('textbox',name=label,exact=True)).to_have_count(0)
            for i,(label,key) in enumerate([('Customer PO #','po_number'),('Estimate #','estimate_number'),('Sent Estimate #','sent_quote_number'),
                                           ('Quote Assigned To','quote_assigned_to'),('Invoice Assigned To','invoice_assigned_to'),('Invoice #','invoice_number')]):
                control=ticket.get_by_role('textbox',name=label,exact=True)
                value='QA-'+str(i+1)
                control.fill(value)
                with p.expect_response(lambda r:r.request.method in ('PUT','PATCH') and r.url.endswith('/calendar/jobs/'+ident)) as saved:
                    control.press('Enter')
                assert saved.value.ok,saved.value.status
                assert api.get(base+'/calendar/jobs/'+ident).json()['job'][key]==value
            ticket.get_by_role('button',name='Edit',exact=True).click()
            expect(p.locator('#ej_address')).to_have_value('21 Example Way')
            expect(p.locator('#ej_contact')).to_have_value('Test Contact')
            expect(p.locator('#ej_address')).to_be_editable()
            expect(p.locator('#ej_contact')).to_be_editable()
            p.locator('#ej_address').fill('23 Example Way')
            p.locator('#ej_contact').fill('Corrected Contact')
            with p.expect_response(lambda r:r.url.endswith('/calendar/jobs/'+ident) and r.request.method in ('PUT','PATCH')):
                p.locator('.drawer').last.get_by_role('button',name='Save',exact=True).click()
            updated=api.get(base+'/calendar/jobs/'+ident).json()['job']
            assert (updated['address'],updated['contact'])==('23 Example Way','Corrected Contact')
            print(kind+' read-only contacts and six saved quick edits passed.',flush=True)
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER,check)
