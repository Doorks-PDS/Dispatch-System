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
        card=p.locator('.moses-inquiry-ticket').filter(has_text=bill['subject'])
        card.get_by_role('button',name='Review bill & PO',exact=True).click()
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
        service=dict(subject='Service request for door closer',sender='buyer@example.test',
                     body='Please send a technician to repair the rear door closer.')
        assert api.post(base+'/pds-moses-center/cases',data=service).ok
        p.set_viewport_size({'width':390,'height':850})
        p.goto(base+'/ui')
        p.locator('#navReceptionist').evaluate('e=>e.click()')
        service_card=p.locator('.moses-inquiry-ticket').filter(has_text=service['subject'])
        n=len(api.get(base+'/calendar/jobs').json()['jobs'])
        service_card.get_by_role('button',name='Schedule service',exact=True).click()
        panel=p.locator('.drawer').last
        date=panel.get_by_label('Calendar date',exact=True)
        expect(date).to_be_visible()
        assert len(api.get(base+'/calendar/jobs').json()['jobs'])==n
        date.fill('2027-01-04')
        panel.get_by_label('Customer or supplier',exact=True).fill('Demo Court')
        panel.get_by_label('Jobsite',exact=True).fill('111 Demo St')
        panel.get_by_label('Scope',exact=True).fill('Repair the rear door closer.')
        panel.get_by_role('button',name='Approve scheduled job').click()
        expect(panel.get_by_role('button',name='Open job ',exact=False)).to_be_visible()
        jobs=api.get(base+'/calendar/jobs').json()['jobs']
        assert len(jobs)==n+1 and any(j.get('customer')=='Demo Court' and j['status']=='Scheduled' and
                                     j['date']==j.get('scheduled_date')=='2027-01-04' for j in jobs)
        print('Service email to approved calendar visit on mobile passed.',flush=True)
        p.set_viewport_size({'width':1280,'height':900})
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
                control=ticket.get_by_role('combobox' if key.endswith('_assigned_to') else 'textbox',name=label,exact=True)
                value='Document QA' if key.endswith('_assigned_to') else 'QA-'+str(i+1)
                control.fill(value)
                with p.expect_response(lambda r:r.request.method in ('PUT','PATCH') and r.url.endswith('/calendar/jobs/'+ident)) as saved:
                    control.press('Enter')
                assert saved.value.ok,(key,saved.value.status,saved.value.text())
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
