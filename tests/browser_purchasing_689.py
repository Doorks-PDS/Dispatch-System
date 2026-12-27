"""Exercise the mobile purchasing and reception flows using disposable local records."""
from playwright.sync_api import sync_playwright
from browser_moses_office_662 import FIXTURE_SERVER, run_fixture

SEED = """
from PIL import Image, ImageDraw
from io import BytesIO
from pathlib import Path
import json
job=s.calendar_store.create_job({'customer':'Sample entrance inspection','date':'2026-12-07','address':'12 Sample Road'})
photos=[]
for filename, color in [('entry-front.png','#b4cbc8'),('closer-detail.png','#d6c7b5')]:
 image=Image.new('RGB',(400,360),color)
 draw=ImageDraw.Draw(image)
 draw.rectangle((125,40,270,330),fill='#476467',outline='#293e42',width=8)
 draw.rectangle((140,56,255,220),fill='#a8cccf')
 draw.line((236,246,254,246),fill='#e4dec9',width=5)
 stream=BytesIO();image.save(stream,format='PNG');photos.append((filename,stream.getvalue()))
s.calendar_store.add_job_attachments(job['id'],photos)
folder=Path(s.data_dir)/'pds_receptionist';folder.mkdir(exist_ok=True)
(folder/'messages.json').write_text(json.dumps({'sample':{'id':'sample','kind':'voicemail','contact':'Alex Sample','phone':'619-555-0100','message':'Please call back about our entrance closer.','created_at':'2026-12-04T18:15:00+00:00','handled':False}}))
"""

def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':390,'height':844},timezone_id='America/Los_Angeles')
        p=ctx.new_page()
        p.set_default_timeout(6000)
        errors=[]
        p.on('pageerror',lambda err:errors.append(str(err)))
        req=ctx.request
        assert req.post(base+'/auth/login',data={'username':'officeqa','password':'localtest-only-662'}).ok
        assert req.post(base+'/auth/login-pin',data={'pin':'8341'}).ok
        assert req.post(base+'/pds-purchase-orders/suppliers',data={'data':{'name':'Example Supply'}}).ok
        p.goto(base+'/ui',wait_until='domcontentloaded')
        p.locator('#workspaceMosesBubble').wait_for()
        nav=lambda ident:p.locator(ident).evaluate('(b)=>b.click()')
        def shot(name,target):
            if screenshots:target.screenshot(path=str(screenshots/(name+'.png')))
        nav('#navPartsList')
        toggle=p.locator('[aria-controls=pdsQuoteQueue]')
        toggle.click()
        assert p.locator('#pdsQuoteQueue').is_visible()
        toggle.click()
        p.locator('#parts_add').click()
        p.locator('#part_item').fill('HNG-42')
        p.locator('#part_desc').fill('Heavy-duty storefront hinge')
        field=p.locator('#part_supplier');field.click()
        p.get_by_role('option',name='Example Supply').wait_for()
        field.fill('New Hardware')
        p.get_by_role('button',name='Add supplier',exact=True).click()
        supplier=p.get_by_role('dialog',name='New Supplier')
        assert supplier.locator('[name=name]').input_value()=='New Hardware'
        supplier.locator('[name=email]').fill('orders@example.test')
        supplier.get_by_role('button',name='Save Supplier').click()
        supplier.wait_for(state='detached')
        assert field.input_value()=='New Hardware' and p.locator('#part_item').input_value()=='HNG-42'
        p.locator('#part_price').fill('80')
        p.locator('#part_supplier_rate').fill('32')
        assert p.locator('.pds-url-tool #part_url_read').is_visible()
        shot('part-intake',p.locator('.drawer').last)
        p.locator('.drawer').last.get_by_role('button',name='Save',exact=True).click()
        p.locator('#part_item').wait_for(state='detached')
        directory=req.get(base+'/pds-purchase-orders/suppliers').json()['items']
        sid=next(s['id'] for s in directory if s['name']=='New Hardware')
        parts=req.get(base+'/pds-purchase-orders/suppliers/'+sid+'/parts').json()['items']
        assert len(parts)==1 and parts[0]['part_number']=='HNG-42'
        nav('#navEstimateInvoice')
        p.get_by_text('Purchase Orders',exact=True).last.click()
        p.locator('#upoNew').click()
        line=p.locator('#upoLines tr').first
        line.locator('[data-key=item]').fill('HNG-42')
        line.get_by_role('button',name='HNG-42 — Heavy-duty storefront hinge').click()
        price=line.locator('[data-key=rate]')
        assert price.input_value()=='32'
        vendor=p.get_by_placeholder('Find or enter supplier')
        assert vendor.input_value()=='New Hardware'
        for width in (320,390):
            p.set_viewport_size({'width':width,'height':844})
            bounds=p.locator('.upo-line-scroll').evaluate('(e)=>[e.scrollWidth,e.clientWidth,e.getBoundingClientRect().right,window.innerWidth]')
            assert bounds[0]<=bounds[1]+1 and bounds[2]<=bounds[3]+1,bounds
        shot('purchase-order-line',p.locator('.upo-line-scroll'))
        vendor.fill('Example Supply')
        assert price.input_value()=='' and not price.evaluate('e=>e.checkValidity()')
        vendor.fill('New Hardware')
        price.fill('32')
        with p.expect_response(lambda r:r.url.endswith('/pds-purchase-orders') and r.request.method=='POST') as submit:
            p.locator('#upoSave').click()
        result=submit.value.json()
        assert submit.value.ok,result
        order=result.get('item',result)
        import json
        items=json.loads(order['line_items'])
        assert order['supplier_id']==sid and items[0]['part_id']==parts[0]['id'] and items[0]['rate']==32
        p.locator('.drawer-close').last.click()
        nav('#navEstimateInvoice')
        p.get_by_text('Suppliers',exact=True).last.click()
        p.locator('#pdsSuppliersCards').get_by_text('Supplier Directory',exact=True).click()
        p.get_by_text('New Hardware',exact=True).locator('..').get_by_role('button',name='View Details').click()
        p.get_by_text('Catalog parts (1)',exact=True).wait_for()
        assert p.get_by_role('button',name=order['po_number'],exact=True).is_visible()
        p.locator('.drawer-close').last.click()
        nav('#navReceptionist')
        center=p.locator('.moses-intake[data-moses-inbox]')
        reception=center.locator('button[data-queue="Reception"]')
        reception.wait_for(state='attached')
        if not reception.is_visible():
            center.locator('.moses-inbox-filters summary').click()
        reception.click()
        center.get_by_role('button', name='Phone intake', exact=True).click()
        desk=p.locator('.pds-phone-desk')
        desk.locator('[data-kind=voicemail]').click()
        msg=desk.locator('.phone-message');msg.wait_for()
        shot('receptionist',desk)
        msg.get_by_role('button',name='Mark handled').click()
        desk.get_by_text('No open messages.').wait_for()
        desk.get_by_role('button',name='Phone setup').click()
        assert p.get_by_text('Download starter kit',exact=True).is_visible()
        p.locator('.drawer-close').last.click()
        jobs=req.get(base+'/calendar/jobs').json()['jobs']
        job=next(j for j in jobs if j['customer']=='Sample entrance inspection')
        p.evaluate("(id)=>document.dispatchEvent(new CustomEvent('moses-open-pds-job',{detail:{job_id:id}}))",job['id'])
        gallery=p.locator('.job-file-gallery')
        gallery.locator('img').wait_for()
        assert gallery.locator('img').count()==1 and '1 / 2' in gallery.inner_text()
        gallery.get_by_role('button',name='Next attachment').click()
        assert '2 / 2' in gallery.inner_text() and gallery.locator('img').count()==1
        gallery.get_by_role('button',name='Previous attachment').click()
        shot('job-attachments',gallery)
        assert not errors,errors
        print('Passed mobile part and supplier creation, quote toggle, PO linkage and price change, 320/390px layout, supplier history, reception queues and job carousel.')
        browser.close()

if __name__=='__main__':
    run_fixture(FIXTURE_SERVER.replace('uvicorn.run(app,',SEED+'\nuvicorn.run(app,'),check)
