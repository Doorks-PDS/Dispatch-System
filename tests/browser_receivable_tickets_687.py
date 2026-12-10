"""Open real PDS accounting drawers using a local company and saved documents."""
from browser_reminders_684 import ENV, FIXTURE_SERVER, SEED, EXTRA, run_fixture, sync_playwright, expect

RECORDS = """
from app.services import pds_desktop_numbers as numbers
for action in actions:
    snap=action['snapshot']
    snap.update(job_number='',reply_to='office@example.test',filename=snap['number']+'.pdf',**{'from':'office@example.test'})
(Path(s.data_dir)/'moses_pds_document_delivery_actions.json').write_text(json.dumps(actions))
doc=s.documents_store.get_document('JS00680.pdf')
s.documents_store.create_pdf('estimate',dict(number='RE00687',customer_id=customer['id'],customer=customer['company_name'],
    job_id=doc['job_id'],job_number=doc['job_number'],tax_rate=0,items=[dict(code='LAB',qty=2,rate=50,taxable=False)]))
refs=numbering._references(req)
ref=refs['invoice:JS00680']
pdf=(s.documents_store.dir/'JS00680.pdf').read_bytes()
digest=numbers.digest(pdf)
archive=Path(s.data_dir)/'pds_desktop_pdfs';archive.mkdir(exist_ok=True);(archive/(digest+'.pdf')).write_bytes(pdf)
ref.update(pdf_hash=digest,numbered_pdf_sha256=digest,quickbooks_record_id='txn687',source_hash=numbers.source_hash('invoice',doc))
refs['supplier_po:PO-00681']=dict(quickbooks_company_id=scope,quickbooks_number='PO687')
qb._save(numbering._links_path(req),dict(version=1,items=refs))
record['portal_invoices']={'row':dict(number='JS00680',scope=scope,customer=customer['id'],party='customer1',
    reference=ref['quickbooks_number'],txn='txn687',as_of=directory.now(),balance='75',payments=[dict(date='2026-12-05',amount='25')])}
connector._store(connector._path(req),record)
"""


def check(base,chrome,screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':390,'height':844})
        for path,data in [('login',dict(username='officeqa',password='localtest-only-662')),('login-pin',dict(pin='8341'))]:
            assert ctx.request.post(base+'/auth/'+path,data=data).ok
        p=ctx.new_page()
        p.set_default_timeout(7000)
        p.goto(base+'/ui')
        p.locator('#navAccounting').evaluate('e=>e.click()')
        p.get_by_label('Office PIN').fill('1234')
        p.get_by_role('button',name='Unlock',exact=True).click()
        expect(p.get_by_label('Office PIN')).to_be_hidden()
        p.get_by_role('button',name='Accounts Receivable',exact=False).last.click()
        p.get_by_role('button',name='All time',exact=True).click()
        drawer=p.locator('.drawer').last
        def close():
            drawer.locator('.drawer-close').click()
        for label,value in [('Outstanding balance','$75.00'),('All-time payments received','$25.00'),('All-time sales tax billed','$0.00')]:
            p.get_by_role('button',name=label+' · '+value,exact=True).click()
            ticket=drawer.locator('article').filter(has_text='JS00680')
            row=next(r for r in ctx.request.get(base+'/pds-quickbooks/desktop/tracker').json()['invoices'] if r['number']=='JS00680')
            days=row['due_in']
            expected='Due date unknown' if days is None else 'Due today' if days==0 else ('Past due by ' if days<0 else 'Due in ')+str(abs(days))+(' day' if abs(days)==1 else ' days')
            expect(ticket.locator('.pds-due-countdown')).to_have_text(expected)
            expect(ticket).to_contain_text('Fixture Properties')
            expect(ticket).to_contain_text(value)
            expect(ticket).to_contain_text('Invoice total$100.00')
            expect(ticket).to_contain_text('Job estimate RE00687')
            if label=='Outstanding balance':
                ticket.get_by_role('button',name='Change billing customer').click()
                expect(drawer.get_by_label('Billing customer',exact=True)).to_be_visible()
                expect(drawer.get_by_role('button',name='Match customer in QuickBooks')).to_be_visible()
                close()
                ticket.get_by_role('button',name='JS00680 · Fixture Properties').click()
                expect(drawer.locator('iframe')).to_have_attribute('src','/documents/download/JS00680.pdf?inline=1')
                assert ctx.request.get(base+drawer.locator('iframe').get_attribute('src')).body().startswith(b'%PDF')
                close()
                ticket.get_by_role('button',name='Job estimate RE00687',exact=False).click()
                expect(drawer.locator('iframe')).to_have_attribute('title','Job estimate RE00687 · $100.00')
                close()
                ticket.get_by_role('button',name='Job #',exact=False).click()
                expect(drawer.locator('.drawer-title')).to_have_text('Job Details')
                close()
                assert ticket.evaluate('e=>e.scrollWidth<=e.clientWidth+1')
            close()
        p.get_by_role('button',name='Overview & Tax',exact=False).last.click()
        p.get_by_text('Tax comparison for QuickBooks-linked invoices',exact=True).click()
        for label,value in [('Unpaid on linked QuickBooks invoices','$75.00'),('Payments received · QuickBooks','$25.00'),('PDS tax on QuickBooks-linked invoices','$0.00')]:
            tile=p.get_by_role('button',name=label,exact=False)
            expect(tile).to_contain_text(value)
            tile.click();expect(drawer).to_contain_text('JS00680');close()
        nav=p.get_by_role('navigation',name='Accounting sections')
        for label,title in [('Receipts & statements','Receipts & Statements'),('Payables','Accounts Payable'),('Bills & payments','Supplier Bills & Payments')]:
            nav.get_by_role('button',name=label,exact=True).click()
            expect(p.locator('.pds-accounting-header h2')).to_have_text(title)
            expect(nav.get_by_role('button',name=label,exact=True)).to_have_attribute('aria-current','page')
        nav.get_by_role('button',name='Inventory & receiving',exact=True).click()
        expect(p.get_by_role('button',name='Stock on hand')).to_have_attribute('aria-pressed','true')
        expect(p.get_by_text('QuickBooks Desktop · PO receipts',exact=True)).to_be_hidden()
        p.get_by_role('button',name='Receive purchase orders').click()
        p.get_by_text('QuickBooks Desktop · PO receipts',exact=True).click()
        expect(p.get_by_role('switch',name='Create QuickBooks item receipts for fully received POs')).to_be_visible()
        p.get_by_role('button',name='Awaiting parts · 1').click()
        drawer.get_by_role('button',name='PO-00681 · QA Door Supply').click()
        url=drawer.locator('iframe').get_attribute('src')
        assert ctx.request.get(base+url).body().startswith(b'%PDF')
        close();close()
        print('390px: invoice, estimate, job and PO drawers opened and returned. The AR and Overview payment, tax and balance amounts matched.')
        browser.close()


if __name__=='__main__':
    run_fixture(ENV+"os.environ['DOORKS_ACCOUNTING_PIN']='1234'\n"+FIXTURE_SERVER.replace('uvicorn.run',SEED+EXTRA+RECORDS+'\nuvicorn.run'),check)
