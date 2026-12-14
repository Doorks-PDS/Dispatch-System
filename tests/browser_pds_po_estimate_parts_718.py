"""Purchase from an approved estimate and build lines in-place on a disposable PDS job."""
from browser_document_integrity_719 import open_blank_document
import json
from playwright.sync_api import expect, sync_playwright
from browser_moses_office_662 import FIXTURE_SERVER, run_fixture


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        ctx = browser.new_context(viewport={'width':1440,'height':940})
        api = ctx.request
        p = ctx.new_page()
        p.set_default_timeout(7500)
        errors = []
        p.on('pageerror',lambda err: errors.append(str(err)))
        def post(path, data):
            result = api.post(base+path, data=data)
            assert result.ok, (path, result.text())
            return result.json()
        post('/auth/login', {'username':'officeqa','password':'localtest-only-662'})
        post('/auth/login-pin', {'pin':'8341'})
        job = next(j for j in api.get(base+'/calendar/jobs').json()['jobs'] if j['customer']=='Futuristics Machine')
        supplier = post('/pds-purchase-orders/suppliers',{'data':{'name':'Test Hardware','email':'orders@example.test'}})['item']
        part = post('/data/parts',{'part_number':'LOCK-QA','description':'Catalog lock','price':180,'supplier_rate':37,
                                  'supplier':'Test Hardware','supplier_id':supplier['id']})['item']
        materials = [dict(code='LOCK-QA',catalog_part_id=part['id'],description='Lock in specified finish',qty=3,rate=180,kind='part'),
                     dict(code='SPL-QA',description='Custom panel',qty=2,rate=999,kind='part'),
                     dict(code='LABOR',description='Install',qty=8,rate=175,kind='labor')]
        doc = post('/documents/estimate',dict(job_id=job['id'],customer=job['customer'],job_number=job['job_number'],items=materials))
        doc = doc.get('doc',doc)
        approval = api.put(base+'/document-approvals/estimate:'+doc['number'],data={'approved':True,'filename':doc['filename'],'estimate_number':doc['number']})
        assert approval.ok, approval.text()
        endpoint = '/pds-purchase-orders/jobs/'+job['id']+'/estimate-parts'
        preview = api.get(base+endpoint)
        assert preview.ok and len(preview.json()['estimates'][0]['lines'])==2, preview.text()
        assert pw.request.new_context().get(base+endpoint).status in (401,403)
        p.goto(base+'/ui',wait_until='domcontentloaded')
        p.locator('#workspaceMosesBubble').wait_for()
        nav=lambda id:p.locator(id).evaluate('(e)=>e.click()')
        nav('#navAllJobs')
        p.locator('.jobrow').filter(has_text=job['customer']).first.click()
        p.get_by_title('Quick order for this job').click()
        choice=p.get_by_role('dialog',name='Order parts from an estimate?')
        expect(choice).to_contain_text(doc['number'])
        choice.get_by_role('button',name='Cancel').click()
        rows = p.locator('#upoLines tr')
        use = p.locator('#upoUseEstimate')
        expect(p.locator('#upoEstimateSelected')).to_contain_text(doc['number'])
        expect(use).to_be_enabled()
        rows.first.locator('[data-key=item]').fill('Manual line')
        rows.first.locator('[data-key=rate]').fill('4')
        use.click()
        expect(rows).to_have_count(3)
        expect(use).to_be_disabled()
        expect(rows.nth(1).locator('[data-key=description]')).to_have_value('Lock in specified finish')
        expect(rows.nth(1).locator('[data-key=quantity]')).to_have_value('3')
        expect(rows.nth(1).locator('[data-key=rate]')).to_have_value('37')
        missing=rows.nth(2).locator('[data-key=rate]')
        expect(missing).to_have_value('')
        assert not missing.evaluate('e=>e.checkValidity()')
        missing.fill('15')
        assert not api.get(base+'/pds-purchase-orders').json()['items']
        find = p.locator('#upoPartLookup')
        find.fill('LOCK-QA')
        p.locator('#upoCatalogTools').get_by_role('button',name='LOCK-QA — Catalog lock').click()
        expect(rows).to_have_count(4)
        expect(rows.last.locator('[data-key=rate]')).to_have_value('37')
        for kind, code in [('part','HINGE-NEW'),('service','CUT-NEW')]:
            p.locator('#upoPartNew').click()
            new = p.get_by_role('dialog',name='✨ New Part or Service')
            new.locator('[name=item_type]').select_option(kind)
            new.locator('[name=part_number]').fill(code)
            new.locator('[name=description]').fill('Special order')
            new.locator('[name=price]').fill('99')
            new.locator('[name=supplier_rate]').fill('20')
            new.get_by_role('button',name='Save & Use').click()
            new.wait_for(state='detached')
            expect(rows.last.locator('[data-key=item]')).to_have_value(code)
            expect(rows.last.locator('[data-key=rate]')).to_have_value('20')
        p.locator('#upoPartNew').click()
        p.get_by_role('dialog',name='✨ New Part or Service').locator('[name=item_type]').select_option('supplier_quote')
        rfq=p.get_by_role('dialog',name='＋ Supplier Quote Request')
        expect(rfq.locator('[name=job_number]')).to_have_value(job['job_number'])
        rfq.locator('[name=supplier_id]').select_option(supplier['id'])
        rfq.locator('[name=description]').fill('Quote a replacement strike')
        rfq.get_by_role('button',name='Save Draft').click()
        expect(p.locator('#upoMessage')).to_contain_text('saved as draft')
        expect(rows).to_have_count(6)
        for width in (1440,390,320):
            p.set_viewport_size({'width':width,'height':910})
            rect=p.locator('#upoCatalogTools').evaluate('(e)=>[e.clientWidth,e.scrollWidth,e.getBoundingClientRect().right,innerWidth]')
            assert rect[1]<=rect[0]+1 and rect[2]<=rect[3]+1,rect
        p.set_viewport_size({'width':1440,'height':940})
        with p.expect_response(lambda r:r.url==base+'/pds-purchase-orders' and r.request.method=='POST') as save:
            p.locator('#upoSave').click()
        response=save.value
        assert response.ok,response.text()
        body=response.json()
        order=body.get('item',body)
        assert float(order['total'])==222 and len(json.loads(order['line_items']))==6, order['total']
        handoff=p.locator('.drawer').last
        expect(handoff).to_contain_text('Connect QuickBooks Desktop to continue')
        handoff.locator('.drawer-close').click()
        p.locator('#upoEdit').click()
        expect(p.locator('#upoUseEstimate')).to_be_disabled()
        expect(rows).to_have_count(6)
        assert api.get(base+'/pds-supplier-quotes').json()['items'][0]['status']=='draft'
        p.reload(wait_until='domcontentloaded')
        p.locator('#workspaceMosesBubble').wait_for()
        nav('#navEstimateInvoice')
        p.get_by_text('Purchase Orders',exact=True).last.click()
        p.locator('#upoNew').click()
        expect(p.locator('#upoPartLookup')).to_be_visible()
        expect(p.locator('#upoUseEstimate')).to_be_hidden()
        p.locator('#upoLines [data-key=item]').fill('Stock only')
        p.locator('#upoLines [data-key=rate]').fill('8')
        with p.expect_response(lambda r:r.url==base+'/pds-purchase-orders' and r.request.method=='POST') as stock:
            p.locator('#upoSave').click()
        assert stock.value.ok,stock.value.text()
        for kind in ('estimate','invoice'):
            p.reload(wait_until='domcontentloaded')
            p.locator('#workspaceMosesBubble').wait_for()
            nav('#navEstimateInvoice')
            open_blank_document(p, kind)
            expect(p.locator('#part_lookup')).to_be_visible()
            p.locator('#part_lookup_new').click()
            new=p.get_by_role('dialog',name='✨ New Part or Service')
            expect(new.locator('[name=item_type] option')).to_have_count(3)
            new.get_by_role('button',name='Cancel').click()
        assert not errors, errors
        print('Verified job-ticket PO, approved materials, missing cost, manual line, catalog search, new part, service and RFQ, mobile widths and edit after save.')
        browser.close()


if __name__ == '__main__':
    run_fixture(FIXTURE_SERVER, check)
