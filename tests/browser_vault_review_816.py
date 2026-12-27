"""Check sequential upload and review with isolated records, mocked extraction and real vault saves."""
import re

from playwright.sync_api import expect, sync_playwright
from browser_moses_office_662 import run_fixture
from browser_office_review_765 import SERVER, TEST_PASSWORD, TEST_PIN, ACCOUNT_PIN


def document(name):
    return dict(name=name+'.txt',mimeType='text/plain',
                buffer=f'Vendor: Example {name}\nDate: 2026-12-21\nTotal 10.00\n'.encode())


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1260,'height':940})
        ctx.route('**/*',lambda route:route.continue_() if route.request.url.startswith(base+'/') else route.abort())
        api=ctx.request
        for path,data in [('/auth/login',dict(username='documentqa',password=TEST_PASSWORD)),
                          ('/auth/login-pin',dict(pin=TEST_PIN)),('/platforms/switch',dict(platform='sdc'))]:
            assert api.post(base+path,data=data).ok
        p=ctx.new_page()
        errors=[]
        p.on('pageerror',lambda err:errors.append(str(err)))
        p.goto(base+'/ui')
        p.get_by_role('button',name='Accounting Hub',exact=True).click()
        p.get_by_role('button',name=re.compile('Spending|Expenses')).first.click()
        p.get_by_role('button',name=re.compile('Upload receipt')).click()
        form=p.locator('#dvForm')
        file=form.locator('[name=file]')
        vendor=form.locator('[name=vendor]')
        ref=form.locator('[name=document_number]')
        save=form.locator('#dvSave')
        banner=p.get_by_role('region',name='Document uploads')
        more=banner.get_by_role('button',name=re.compile('Review next file'))
        def items(platform):
            r=api.get(base+'/document-vault/'+platform+'?library_scope=accounting')
            assert r.ok
            return r.json()['items']
        expect(form).to_be_visible()
        p.route('**/preview-file',lambda route:route.fulfill(json=dict(fields=dict(
            amount='10.00',vendor='Suggested supplier',document_number='A040',currency='USD'))))
        file.set_input_files(document('draft'))
        form.locator('#dvAnalyze').click()
        expect(ref).to_have_value('A040')
        vendor.fill('Office correction')
        file.set_input_files([document('one'),document('invalid'),document('two'),document('one')])
        expect(vendor).to_have_value('Office correction')
        expect(ref).to_have_value('')
        expect(p.locator('#dvReceiptSuggestion604')).to_be_hidden()
        assert not items('sdc')
        # Hold the first request while sending a second submit event, then release it.
        url=base+'/document-vault/sdc'
        pending=[]
        p.route(url,lambda route:pending.append(route))
        with p.expect_request(url):
            save.click()
        form.evaluate('f=>f.requestSubmit()')
        expect(save).to_be_disabled()
        assert len(pending)==1
        pending[0].continue_()
        p.unroute(url)
        expect(banner).to_contain_text('Saved · one.txt')
        assert len(items('sdc'))==1
        form.evaluate('f=>f.requestSubmit()')
        expect(more).to_be_visible()
        more.click()
        expect(vendor).to_have_value('')
        assert file.evaluate('f=>f.files[0].name')=='invalid.txt'
        p.route(url,lambda route:route.fulfill(status=422,json={'detail':'Review the original'}),times=1)
        save.click()
        expect(form).to_contain_text('Review the original')
        expect(save).to_be_enabled()
        assert len(items('sdc'))==1
        form.get_by_role('button',name='Skip this file').click()
        expect(banner).to_contain_text('1 skipped')
        p.set_viewport_size({'width':390,'height':844})
        more.click()
        expect(form.locator('[name=document_type]')).to_have_value('receipt')
        assert file.evaluate('f=>f.files[0].name')=='two.txt'
        vendor.fill('Second supplier')
        save.click()
        expect(banner).to_contain_text('2 saved')
        more.click()
        save.click()
        expect(banner).to_contain_text('2 saved · 1 already on file · 1 skipped')
        assert banner.evaluate('e=>e.scrollWidth<=e.clientWidth+2')
        rows=items('sdc')
        assert {r['original_filename']:r['vendor'] for r in rows}=={'one.txt':'Office correction','two.txt':'Second supplier'}
        assert len(rows)==2
        assert all(r['review_status']=='Saved - not posted' for r in rows)
        print('Passed SDC review, duplicate submit, skip, same-file match and mobile.',flush=True)
        assert api.post(base+'/platforms/switch',data={'platform':'pds'}).ok
        p.set_viewport_size({'width':1260,'height':940})
        p.goto(base+'/ui')
        p.locator('#navAccounting').click()
        p.get_by_label('Office PIN').fill(ACCOUNT_PIN)
        p.get_by_role('button',name='Unlock',exact=True).click()
        p.locator('#pdsAcctHubCards').get_by_text('Document Library',exact=True).click()
        p.locator('#dvNew').click()
        expect(form).to_be_visible()
        file.set_input_files([document('first'),document('second')])
        vendor.fill('Example Co')
        p.route('**/document-vault/pds?*',lambda route:route.fulfill(status=500,json={'detail':'List unavailable'}),times=1)
        save.click()
        expect(banner).to_contain_text('did not refresh')
        assert len(items('pds'))==1
        more.click()
        expect(vendor).to_have_value('')
        p.once('dialog',lambda d:d.accept())
        form.get_by_role('button',name='Stop review').click()
        expect(form).to_be_hidden()
        p.locator('#dvNew').click()
        assert file.evaluate('f=>f.files.length')==0
        assert len(items('pds'))==1
        assert not errors,errors
        print('Passed PDS confirmed save with refresh failure and cancellation without extra uploads.')
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER,check)
