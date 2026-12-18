"""Upload a statement through Atlas and reconcile a late receipt on a disposable server."""
from playwright.sync_api import expect, sync_playwright
from network_office_review_773 import server, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture
from secrets import token_hex

PIN=token_hex(4)
SETUP="""
req=SimpleNamespace(app=app)
inbox.ingest(req,'statement-notice',center.Input(sender='office@example.test',subject='Fwd: Your monthly statement is ready',body='From: American Express <notice@welcome.americanexpress.com>\\nSubject: Your monthly statement is ready\\n\\nSign in to view your Business Checking statement.'),[],[])
"""
FILE={'name':'fixture.csv','mimeType':'text/csv','buffer':b'Date,Description,Debit,Credit\n12/01/26,Shop Hosting,50.69,\n12/01/26,Store,6,\n12/03/26,Refund,,3.25\n'}


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        context=browser.new_context(viewport={'width':1220,'height':850})
        api=context.request
        for path,data in [('/auth/login',dict(username='documentqa',password=TEST_PASSWORD)),('/auth/login-pin',dict(pin=TEST_PIN)),('/platforms/switch',dict(platform='sdc'))]:
            assert api.post(base+path,data=data).ok
        page=context.new_page();page.set_default_timeout(8000);page.goto(base+'/ui')
        page.locator('#sdcOfficeNav').get_by_role('button',name='Atlas Center',exact=True).click()
        page.locator('button.atlas-mail-ticket').filter(has_text='Your monthly statement is ready').click()
        ticket=page.get_by_role('dialog',name='Atlas ticket')
        link=ticket.get_by_role('link',name='Open American Express')
        expect(link).to_have_attribute('target','_blank')
        expect(link).to_have_attribute('href','https://www.americanexpress.com/')
        ticket.get_by_role('button',name='Upload downloaded statement').click()
        form=page.locator('#dvForm');expect(form).to_be_visible()
        form.locator('[name=file]').set_input_files(FILE)
        expect(form.get_by_label('CSV amount format')).to_be_visible()
        form.locator('#dvSave').click()
        page.get_by_role('button',name='Review statement charges').first.click()
        report=page.get_by_role('dialog',name='Statement charges')
        expect(report).to_contain_text('Missing receipt (2)')
        expect(report).to_contain_text('Credit or deposit (1)')
        receipt=api.post(base+'/document-vault/sdc',multipart={'library_scope':'accounting','document_type':'receipt','vendor':'Shop Hosting','document_date':'2026-12-01',
                 'extracted_json':'{"amount":"50.69","currency":"USD"}','file':{'name':'receipt.txt','mimeType':'text/plain','buffer':b'Test receipt'}})
        assert receipt.ok,receipt.text()
        report.get_by_role('button',name='Refresh matches').click()
        expect(report).to_contain_text('Receipt matched (1)')
        expect(report).to_contain_text('Missing receipt (1)')
        report.get_by_role('checkbox').check()
        expect(report.locator('article')).to_have_count(1)
        expect(report.locator('article')).to_contain_text('Store')
        page.set_viewport_size({'width':390,'height':844})
        assert report.evaluate('node=>node.scrollWidth<=node.clientWidth+1')
        # Exercise PDS via staff login and its independent accounting PIN.
        assert api.post(base+'/platforms/switch',data={'platform':'pds'}).ok
        assert api.post(base+'/accounting/unlock',data={'pin':PIN}).ok
        extracted=api.post(base+'/accounting/statements/extract',multipart={'file':FILE})
        assert extracted.ok,extracted.text()
        parsed=extracted.json()['fields']
        assert len(parsed['transactions'])==3
        body={**parsed,'statement_digest':'a'*64}
        record=api.post(base+'/accounting/statements',data=body).json()['item']
        assert api.post(base+'/accounting/statements',data=body).json()['item']['id']==record['id']
        assert api.post(base+'/accounting/statements/'+record['id']+'/file',multipart={'file':FILE}).ok
        assert api.get(base+'/sdc/accounting/statements/'+record['id']+'/reconciliation').status==403
        browser.close()
        print('Atlas notice, issuer button, upload, both ledger states, missing-only filter, mobile, PDS upload/duplicate and workspace isolation passed.')


if __name__=='__main__':
    run_fixture(server.replace('uvicorn.run(',SETUP+'\nos.environ["DOORKS_ACCOUNTING_PIN"]='+repr(PIN)+'\nuvicorn.run('),check)
