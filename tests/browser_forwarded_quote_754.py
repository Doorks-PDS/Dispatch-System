"""Review a quote photo and open the estimate editor in a disposable office."""
import re
from io import BytesIO
from PIL import Image
from playwright.sync_api import expect,sync_playwright
from browser_document_integrity_719 import CENTER_PIN,SERVER,TEST_PASSWORD,TEST_PIN
from browser_moses_office_662 import run_fixture


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context()
        api=ctx.request
        assert api.post(base+'/auth/login',data=dict(username='documentqa',password=TEST_PASSWORD)).ok
        assert api.post(base+'/auth/login-pin',data=dict(pin=TEST_PIN)).ok
        page=ctx.new_page()
        page.goto(base+'/ui')
        page.locator('#navReceptionist').click()
        if not api.get(base+'/pds-moses-center/access').json()['unlocked']:
            pin=page.get_by_label('Office PIN')
            expect(pin).to_have_attribute('type','password')
            pin.fill(CENTER_PIN)
            page.get_by_role('button',name='Unlock',exact=True).click()
        assert api.get(base+'/pds-moses-center/access').json()['unlocked']
        expect(page.locator('[data-moses-inbox]')).to_be_visible()
        pic=BytesIO()
        Image.new('RGB',(32,24)).save(pic,format='JPEG')
        assert api.post(base+'/pds-moses-center/manual',multipart=dict(lane='Reception',sender='reception@example.test',subject='FW: Quote request',
            body='From: Leslie <customer@example.test>\nCan you quote a new closet for this glass door at 110 Avenue of Sample suite #5?\nThanks\nLeslie Jones\nExample Properties\n22 Other Road',
            files={'name':'entry.jpg','mimeType':'image/jpeg','buffer':pic.getvalue()})).ok
        page.locator('#navReceptionist').evaluate('b=>b.click()')
        page.get_by_role('button',name='FW: Quote request',exact=False).click()
        page.locator('.drawer').last.get_by_text('Edit intake details',exact=True).click()
        approve=page.locator('.drawer').last.get_by_role('button',name='Approve routing to Estimates')
        approve.click()
        expect(approve).to_be_hidden()
        page.get_by_text('Original email and attachments (1)',exact=True).click()
        photo=page.get_by_role('img',name='entry.jpg')
        expect(photo).to_be_visible()
        page.wait_for_function("document.querySelector('.moses-photos img')?.naturalWidth===32")
        expect(page.get_by_label('Jobsite')).to_have_value('110 Avenue of Sample suite #5')
        expect(page.get_by_label('Scope',exact=True)).to_be_visible()
        expect(page.get_by_text('Confirm the requested part.',exact=False)).to_be_visible()
        page.get_by_label('Scope',exact=True).fill('Replace the closer on the glass entry door.')
        page.get_by_role('button',name='Review estimate draft',exact=True).click()
        expect(page.locator('#doc_customer')).to_have_value('Example Properties')
        expect(page.locator('#doc_work')).to_have_value(re.compile('closer',re.I))
        expect(page.locator('.pds-thread-reference').last).to_contain_text('entry.jpg')
        assert {'TRIP','FUEL'} <= {x.upper() for x in page.locator('#doc_items [data-k=code]').evaluate_all('inputs=>inputs.map(i=>i.value)')}
        assert not api.get(base+'/documents?type=estimate').json()['items']
        page.locator('#doc_completed_by').select_option(label='Document QA')
        page.locator('#doc_terms').select_option('Net 30')
        page.locator('#doc_tax_rate_select').select_option('government')
        page.get_by_role('button',name='Add line item').click()
        line=page.locator('#doc_items tr').last
        line.locator('[data-k="description"]').fill('Closer installation')
        line.locator('[data-k="rate"]').fill('175')
        page.on('dialog',lambda d:d.accept())
        page.get_by_role('button',name='Save estimate and review reply').click()
        freight=page.get_by_role('button',name='Continue without freight',exact=False)
        try: freight.wait_for(timeout=1000)
        except Exception: pass
        if freight.is_visible(): freight.click()
        expect(page.get_by_label('To',exact=True)).to_have_value('customer@example.test')
        selected=page.get_by_label('Saved estimate').input_value()
        assert selected.endswith('.pdf')
        expect(page.get_by_role('button',name='Attach selected estimate')).to_have_count(0)
        expect(page.get_by_text('Attached: '+selected,exact=True)).to_be_visible()
        assert api.get(base+'/pds-moses-center/cases').json()['items'][0]['owner']==''
        browser.close()
if __name__=='__main__':run_fixture(SERVER,check)
