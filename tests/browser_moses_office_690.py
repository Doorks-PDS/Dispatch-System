"""Phone controls and QuickBooks priority across invoice, PO and Activity lists."""
from playwright.sync_api import expect, sync_playwright
from browser_moses_office_662 import FIXTURE_SERVER, run_fixture
from browser_moses_receipts_688 import login


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':390,'height':844})
        login(ctx,base,'officeqa')
        page=ctx.new_page()
        errors=[]
        page.on('pageerror',lambda error:errors.append(str(error)))
        page.set_default_timeout(8000)
        page.goto(base+'/ui')
        page.wait_for_function("document.body.dataset.platform==='pds' && !document.body.classList.contains('doorks-logged-out')")
        def nav(selector):
            page.locator(selector).evaluate('button=>button.click()')
        nav('#navFormsTimeCard')
        tools=page.locator('.pds-timecard-actions .holiday-actions')
        voice=tools.get_by_title('Fill time card')
        for width in (320,390,430,768):
            page.set_viewport_size(dict(width=width,height=844))
            buttons=tools.get_by_role('button').all()
            assert len(buttons)==3
            rects=[b.bounding_box() for b in buttons]
            assert max(r['y'] for r in rects)-min(r['y'] for r in rects)<2,rects
            assert max(r['height'] for r in rects)-min(r['height'] for r in rects)<2,rects
            assert rects[2]['x']+rects[2]['width']<=width and rects[1]['x']>=rects[0]['x']+rects[0]['width']+4
            brand=page.locator('.topbar .brand')
            assert brand.evaluate("""e=>{const icon=getComputedStyle(e,'::before');return icon.display!=='none' && icon.maskImage.includes('pds-entry-mark') && e.scrollWidth<=e.clientWidth+1}"""),(width,brand.inner_text())
        assert voice.evaluate("""e=>getComputedStyle(e,'::before').maskImage.includes('moses-summit') && getComputedStyle(e).backgroundColor==='rgb(249, 115, 22)'""")
        voice.click()
        voicebox=page.locator('#'+voice.get_attribute('aria-controls'))
        expect(voicebox.get_by_role('button',name='Fill times')).to_be_visible()
        voicebox.get_by_label('Spoken time card').fill('I started at 7 AM and finished at 3 PM')
        voicebox.get_by_role('button',name='Fill times').click()
        expect(page.locator('#tc_start')).to_have_value('07:00')
        voice.click()
        expect(voicebox).to_be_hidden()
        page.set_viewport_size(dict(width=390,height=844))
        nav('#navFormsReceipts')
        reader=page.get_by_title('Read a receipt or packing slip')
        category=page.locator('#pds_doc_type')
        page.wait_for_function("document.querySelector('#receipt_submit_form').firstElementChild.tagName==='DETAILS'")
        box,below=reader.bounding_box(),category.bounding_box()
        assert below['y']-box['y']-box['height']>=12,(box,below)
        assert '255, 207, 158' in page.locator('#workspaceMosesBubble').evaluate("e=>getComputedStyle(e).backgroundColor")
        assert '255, 156, 77' in page.locator('.moses-quick-orb .moses-orb').evaluate("e=>getComputedStyle(e).backgroundImage")
        page.get_by_role('button',name='Open Moses assistant').click()
        expect(page.locator('#mosesChatMessage')).to_be_visible()
        nav('#navJobFlow')
        jobflow=page.get_by_role('button',name='Moses — Job Flow assistant')
        expect(jobflow).to_have_text('Moses')
        jobflow.evaluate('e=>e.click()')
        page.reload()
        def documents(kind):
            # Deliberately return completed and waiting records before work for the office.
            return [dict(number=f'{kind}{n}',customer='QA customer',vendor='QA supplier',date='2026-12-04',
                         total=25,ready=True,handoff_status='not_prepared',**extra)
                    for n,extra in [(1,{'quickbooks_number':'88'}),(2,{}),(3,{}),(4,{})]]
        page.route('**/pds-quickbooks/invoices',lambda route:route.fulfill(json={'invoices':documents('I')}))
        page.route('**/pds-quickbooks/purchase-orders',lambda route:route.fulfill(json={'purchase_orders':documents('P')}))
        def states(route):
            body=route.fetch().json()
            body['desktop']={**(body.get('desktop') or {}),'postings':{
                kind+':'+prefix+str(index):{'state':state,'reference':''}
                for kind,prefix in [('invoice','I'),('supplier_po','P')] for index,state in [(2,'queued'),(4,'blocked')]}}
            route.fulfill(json=body)
        page.route('**/pds-quickbooks/status',states)
        nav('#navQuickBooks')
        for tab,host,prefix in [('invoices','#qbhInvoiceRows','I'),('purchase-orders','#qbhPORows','P'),
                                ('activity','#qbhActivityRows','I'),('activity','#qbhActivityRows','P')]:
            page.locator('[data-qbh-tab="'+tab+'"]').click()
            if tab=='activity':page.locator('[data-activity-kind="'+('invoice' if prefix=='I' else 'po')+'"]').click()
            expect(page.locator(host+' .qbh-number')).to_have_text([prefix+str(n) for n in [4,3,2,1]])
        page.locator('[data-qbh-tab=invoices]').click()
        page.locator('#qbhFilter').select_option('needs_review')
        expect(page.locator('#qbhInvoiceRows .qbh-number')).to_have_text(['I4'])
        page.locator('#qbhFilter').select_option('waiting')
        expect(page.locator('#qbhInvoiceRows .qbh-number')).to_have_text(['I2'])
        assert not errors,errors
        print('Time-card controls, phone door mark, receipt spacing, warm Moses controls and all four QuickBooks views verified.')
        browser.close()

if __name__=='__main__':
    run_fixture(FIXTURE_SERVER,check)
