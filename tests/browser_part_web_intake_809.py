"""Exercise Add Part in Chromium against an in-memory supplier, never a live website."""
from playwright.sync_api import expect, sync_playwright
from browser_part_chat_743 import password, pin, server, run_fixture
from browser_document_integrity_719 import open_blank_document


SEED = """
import os, socket, httpx, json, asyncio
os.environ.pop('OPENAI_API_KEY',None)
os.environ['DOORKS_MOSES_PRODUCT_AI_ENABLED']='false'
original_dns=socket.getaddrinfo
def dns(host,*args,**kw):
    if host=='catalog.example.test':
        return [(0,0,0,'',('8.8.8.8',443))]
    return original_dns(host,*args,**kw)
socket.getaddrinfo=dns
async def respond(request):
    assert request.url.host=='catalog.example.test'
    path=request.url.path
    if path=='/login':
        return httpx.Response(403)
    if path=='/slow':
        await asyncio.sleep(.55)
    product={'@context':'https://schema.org','@type':'Product','name':'Door closer','productID':'7',
             'description':'Surface mounted door closer with arm', 'brand':{'@type':'Brand','name':'Test Hardware'},
             'offers':{'@type':'Offer','price':'29.95','priceCurrency':'USD'}}
    if path!='/partial':product['sku']='OLD-999' if path=='/slow' else 'EX-809'
    html='<html><head><script type="application/ld+json">'+json.dumps(product)+'</script></head></html>'
    return httpx.Response(200,headers={'content-type':'text/html'},text=html)
original_client=httpx.AsyncClient
httpx.AsyncClient=lambda **kw:original_client(transport=httpx.MockTransport(respond),**kw)
"""


def check(base,chrome,screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':390,'height':844})
        api=ctx.request
        assert api.post(base+'/auth/login',data=dict(username='officeqa',password=password)).ok
        assert api.post(base+'/auth/login-pin',data=dict(pin=pin)).ok
        page=ctx.new_page()
        errors=[]
        calls=[]
        page.on('pageerror',lambda exc:errors.append(str(exc)))
        page.on('request',lambda request:calls.append(request.post_data_json['url']) if request.url.endswith('/part-from-url') else None)
        page.set_default_timeout(9000)
        page.goto(base+'/ui')
        page.locator('#workspaceMosesBubble').wait_for()
        page.locator('#navPartsList').evaluate('b=>b.click()')
        page.locator('#parts_add').click()
        url=page.locator('#part_product_url')
        expect(url).to_be_visible()
        status=page.locator('#part_url_status')
        part=page.locator('#part_item')
        desc=page.locator('#part_desc')
        apply=page.get_by_role('button',name='Apply Checked Fields',exact=True)
        root='https://catalog.example.test'
        def transfer(value,drop=False):
            url.evaluate("""(node, [value,drop])=>{
                const data=new DataTransfer();data.setData(drop?'text/uri-list':'text/plain',value);
                node.dispatchEvent(drop?new DragEvent('drop',{dataTransfer:data,bubbles:true,cancelable:true}):
                    new ClipboardEvent('paste',{clipboardData:data,bubbles:true,cancelable:true}));
            }""",[value,drop])
        transfer(root+'/first '+root+'/second')
        expect(status).to_contain_text('one HTTPS')
        assert not calls
        transfer(root+'/login',True)
        expect(status).to_contain_text('enter details here')
        expect(apply).not_to_be_visible()
        transfer(root+'/partial')
        expect(status).to_contain_text('full part number')
        expect(part).to_have_value('')
        desc.fill('Office description')
        page.locator('#part_price').fill('106')
        page.locator('#part_supplier_rate').fill('52')
        with page.expect_request('**/moses/part-from-url'):
            transfer(root+'/slow')
        final=root+'/closer?variant=7&finish=dark'
        transfer('Selected model\n'+final+'#specs',True)
        expect(apply).to_be_visible()
        expect(page.get_by_text('Part # · EX-809',exact=True)).to_be_visible()
        assert calls[-1]==final and len(calls)==4,calls
        expect(url).to_have_value(final)
        expect(page.get_by_text('Public price $29.95',exact=False)).to_be_visible()
        expect(page.get_by_role('checkbox',name='Description ·')).not_to_be_checked()
        for width in (1280,320,390):
            page.set_viewport_size(dict(width=width,height=844))
            url.evaluate('el=>el.scrollIntoView({block:"start"})')
            assert url.evaluate('el=>el.parentElement.scrollWidth<=el.parentElement.clientWidth+2')
            if screenshots:page.screenshot(path=screenshots/f'part-reader-{width}.png')
        page.locator('#part_mfg').fill('Manual revision')
        apply.click()
        expect(status).to_contain_text('Kept your newer edits.')
        expect(part).to_have_value('EX-809')
        expect(desc).to_have_value('Office description')
        expect(page.locator('#part_mfg')).to_have_value('Manual revision')
        expect(page.locator('#part_price')).to_have_value('106')
        expect(page.locator('#part_supplier_rate')).to_have_value('52')
        assert not api.get(base+'/data/parts?q=EX-809').json()['items']
        page.locator('.drawer').last.get_by_role('button',name='Save',exact=True).click()
        expect(url).not_to_be_visible()
        saved,=api.get(base+'/data/parts?q=EX-809').json()['items']
        assert saved['product_url']==final and saved['manufacturer']=='Manual revision'
        page.reload()
        page.locator('#workspaceMosesBubble').wait_for()
        page.locator('#navEstimateInvoice').evaluate('b=>b.click()')
        open_blank_document(page,'estimate')
        page.locator('#part_lookup_new').click()
        quick=page.get_by_role('dialog',name='✨ New Part or Service')
        quick_url=quick.locator('[name=product_url]')
        quick_url.fill(final)
        quick_url.press('Enter')
        quick.get_by_role('button',name='Apply Selected Suggestions').click()
        expect(quick.locator('[name=part_number]')).to_have_value('EX-809')
        expect(quick.locator('[name=supplier_rate]')).to_have_value('')
        expect(quick.locator('[name=price]')).to_have_value('')
        assert len(api.get(base+'/data/parts?q=EX-809').json()['items'])==1
        assert not errors,errors
        browser.close()
        print('Verified public URL paste and drop, blocked pages, incomplete metadata, stale lookup, price and edit preservation, explicit catalog save.')


if __name__=='__main__':
    run_fixture(server.replace('uvicorn.run(',SEED+'\nuvicorn.run('),check)
