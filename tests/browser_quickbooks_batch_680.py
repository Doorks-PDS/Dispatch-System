"""Exercise the real office hub against a disposable Desktop catalog and ledger."""
from playwright.sync_api import sync_playwright, expect
from browser_moses_office_662 import FIXTURE_SERVER, run_fixture

ENV = """import os
os.environ.update(PDS_QUICKBOOKS_EDITION='desktop',RENDER_EXTERNAL_URL='https://office.example.test',
                  DOORKS_SESSION_SECRET='isolated-browser-fixture-session-secret-680')
"""
SEED = """
from types import SimpleNamespace
from xml.etree import ElementTree as ET
import json
from app.services import pds_desktop_directory as directory, pds_desktop_items as items, pds_qbwc as connector, pds_quickbooks_bridge as qb,pds_desktop_posting as posting
req=SimpleNamespace(app=app,state=SimpleNamespace(auth_role='office_admin',auth_user={'id':'fixture'}),session={'active_platform':'pds'})
record=dict(username='fixture',file='fixture.qbw',company='Local example company',origin=connector._origin(),verified_at=directory.now())
scope=directory.company_scope(record)
record['directory']=dict(run='names', company=scope,counts={'Customer':1,'Vendor':0})
items.save_page(req,record,{'run':'items'},[ET.fromstring('<ItemServiceRet><ListID>fee</ListID><FullName>Trip Charge</FullName></ItemServiceRet>')],0)
connector._store(connector._path(req),record)
customer=s.crm_store.create_customer({'company_name':'Fixture Properties'})
with directory.connection(req) as db:
    db.execute('INSERT INTO names VALUES (?,?,?,?,?)',('names','Customer','customer1','fixture properties',json.dumps(dict(id='customer1',name='Fixture Properties'))))
    db.execute('INSERT INTO links VALUES (?,?,?,?,?,?)',(scope,'customers',customer['id'],'customer1','fixture',directory.now()))
qb._save(posting.journal(req),dict(version=1,items={'invoice:JS00038':dict(kind='invoice',state='created',txn='prior',reference='500',scope=scope,
    check={'party':'customer1'},ids={'item:Trip Charge':'fee'},values={'terms':'Net 30','exempt_code':'Non','lines':[{'code':'TRIP','item':'Trip Charge','taxable':False}]})}))
for n,account in [('JS00680',customer),('JS00681',other)]:
    job=s.calendar_store.create_job(dict(kind='dispatch',customer=account['company_name'],customer_id=account['id'],date='2026-12-04'))
    s.documents_store.create_pdf('invoice',dict(number=n,customer_id=account['id'],customer=account['company_name'],job_id=job['id'],job_number=job['job_number'],
        date='2026-12-04',work='Invoice Includes - Service',terms='Net 30',tax_rate=0,items=[dict(code='TRIP',description='Trip Charge',qty=1,rate=100,taxable=False)]))
from pathlib import Path
for folder,rows in [('pds_suppliers',[dict(id='s1',name='QA Door Supply')]),
    ('pds_purchase_orders',[dict(id='po681',po_number='PO-00681',status='Ordered',date='2026-12-04',
     job_id=job['id'],work_order=job['job_number'],customer=other['company_name'],supplier_id='s1',vendor='QA Door Supply',
     line_items=[dict(item='Trip Charge',rate=50,quantity=1)],total=50,tax=0,shipping=0)])]:
    folder=Path(s.data_dir)/folder;folder.mkdir(exist_ok=True)
    (folder/'records.json').write_text(json.dumps(rows))
with directory.connection(req) as db:
    for entity,ident,title in [('Customer','otherqb','Other Holdings'),('Vendor','supplierqb','Coastal Door Distribution')]:
        db.execute('INSERT INTO names VALUES (?,?,?,?,?)',('names',entity,ident,title.lower(),json.dumps(dict(id=ident,name=title))))
"""


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1150,'height':850})
        assert ctx.request.post(base+'/auth/login',data={'username':'officeqa','password':'localtest-only-662'}).ok
        assert ctx.request.post(base+'/auth/login-pin',data={'pin':'8341'}).ok
        page=ctx.new_page()
        page.set_default_timeout(7500)
        page.goto(base+'/ui')
        page.get_by_role('button',name='QuickBooks Hub',exact=False).first.click()
        page.get_by_role('button',name='Tracker',exact=True).click()
        tracker=page.locator('#qbhTracker')
        expect(tracker.get_by_role('button',name='Enable reminders')).to_be_enabled()
        page.once('dialog',lambda dialog:dialog.accept())
        tracker.get_by_role('button',name='Enable reminders').click()
        expect(tracker.get_by_role('button',name='Turn reminders off')).to_be_visible()
        tracker.get_by_role('button',name='Turn reminders off').click()
        expect(tracker.get_by_role('button',name='Enable reminders')).to_be_visible()
        page.locator('[data-qbh-setup]').click()
        setup=page.locator('[data-qbh-panel=setup]')
        expect(setup.get_by_role('button',name='Account matches')).to_have_attribute('aria-pressed','true')
        for mode in ('New records','Billing contacts','Web Connector','Account matches'):
            setup.get_by_role('button',name=mode,exact=True).click()
            expect(setup.get_by_role('button',name=mode,exact=True)).to_have_attribute('aria-pressed','true')
        expect(setup).not_to_contain_text('Invalid Date')
        if screenshots:page.screenshot(path=str(screenshots/'QuickBooks-setup.png'))
        page.locator('[data-qbh-tab=invoices]').click()
        prepare=page.get_by_role('button',name='Prepare all ready (3)')
        prepare.click()
        panel=page.locator('[data-workbench]')
        expect(panel.get_by_role('button',name='Prepare selected (1)')).to_be_enabled()
        assert panel.get_by_role('checkbox',name='PO-00681',exact=False).is_checked()
        assert not panel.get_by_role('checkbox',name='JS00681',exact=False).is_checked()
        for number in ('JS00680','JS00681'):
            panel.get_by_role('checkbox',name=number,exact=False).check()
        panel.get_by_role('button',name='Prepare selected (3)').click()
        page.get_by_role('button',name='Queue saved matches (3)').click()
        panel.get_by_role('button',name='Check and queue (3)').click()
        result=panel
        expect(result).to_contain_text('QuickBooks handoff results')
        expect(result.locator('article').filter(has_text='JS00680')).to_contain_text('Queued for the next Web Connector')
        for number,remote,label in [('JS00681','Other Holdings','customer'),('PO-00681','Coastal Door Distribution','supplier')]:
            blocked=result.locator('article.qbh-batch-card').filter(has_text=number)
            expect(blocked).to_contain_text('Match the '+label)
            blocked.get_by_role('button',name='Review document').click()
            match=blocked.locator('.qbh-inline-match').first
            query=match.get_by_role('searchbox',name='Find a QuickBooks name')
            query.fill(remote)
            option=match.locator('.qbh-invoice').filter(has_text=remote)
            if screenshots and label=='supplier':
                page.set_viewport_size(dict(width=800,height=1000))
                option.scroll_into_view_if_needed()
                page.screenshot(path=str(screenshots/'QuickBooks-inline-match.png'))
                assert panel.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
            if label=='supplier':
                page.set_viewport_size(dict(width=390,height=844))
                expect(option).to_be_visible()
                assert panel.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
            option.get_by_role('button',name='Link this account',exact=True).click()
            expect(blocked).to_contain_text('Linked to '+remote)
            blocked.get_by_role('button',name='Queue with saved matches').click()
            expect(blocked).to_contain_text('Queued for the next Web Connector update.')
            assert page.locator('.drawer:visible').count()==0
            assert page.locator('[data-qbh-tab=invoices]').get_attribute('aria-selected')=='true'
        expect(page.locator('#qbhBatch [role=status]').first).to_contain_text('3 queued for Web Connector · 0 to review')
        booked=ctx.request.get(base+'/pds-quickbooks/status').json()['desktop']['postings']
        assert all(booked[key]['state']=='queued' for key in ['invoice:JS00680','invoice:JS00681','supplier_po:PO-00681'])
        page.set_viewport_size(dict(width=1150,height=850))
        page.reload();page.get_by_role('button',name='QuickBooks Hub',exact=False).first.click()
        expect(page.locator('#qbhInvoiceRows')).to_contain_text('Other Holdings')
        page.locator('[data-qbh-tab=purchase-orders]').click()
        expect(page.locator('#qbhPORows')).to_contain_text('Coastal Door Distribution')
        print('Matched customer and supplier inline, queued the two invoices and PO, and verified both saved links after reload.',flush=True)
        browser.close()


if __name__=='__main__':
    run_fixture(ENV+FIXTURE_SERVER.replace('uvicorn.run',SEED+'\nuvicorn.run'), check)
