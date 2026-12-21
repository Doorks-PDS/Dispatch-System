"""Read a synthetic split receipt, compare card activity and drill into business totals."""
from datetime import date
from playwright.sync_api import expect,sync_playwright
from browser_office_review_765 import SERVER,ACCOUNT_PIN,TEST_PASSWORD,TEST_PIN
from browser_moses_office_662 import run_fixture

PERSONAL='Personal / Nonbusiness'


def check(base,chrome,shots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1200,'height':880})
        api=ctx.request
        for path,data in [('/auth/login',dict(username='documentqa',password=TEST_PASSWORD)),('/auth/login-pin',dict(pin=TEST_PIN)),
                          ('/accounting/unlock',dict(pin=ACCOUNT_PIN))]:
            assert api.post(base+path,data=data).ok
        page=ctx.new_page()
        errors=[]
        page.on('pageerror',lambda exc:errors.append(str(exc)))
        page.set_default_timeout(9000)
        today=date.today().isoformat()
        # Keep OCR offline, use the real receipt form, API, accounting register and report.
        fields=dict(document_type='Receipt',category='Fuel',date=today,amount=68.47,card_last4='1234',
                    vendor='Mixed Stop',receipt_number='M-001',expense_lines=[
                        dict(description='Unleaded',category='Fuel',amount=60.25),
                        dict(description='Private item',category='Other',amount=8.22)])
        page.route('**/receipts/extract',lambda r:r.fulfill(json={'fields':fields}))
        page.goto(base+'/ui')
        page.locator('#navFormsReceipts').evaluate('e=>e.click()')
        page.set_viewport_size({'width':390,'height':844})
        page.get_by_title('Read a receipt or packing slip').click()
        form=page.locator('#receipt_submit_form')
        form.locator('input[name=file]').set_input_files(dict(name='split.pdf',mimeType='application/pdf',buffer=b'%PDF-1.4 test'))
        items=form.get_by_label('Item category')
        expect(items).to_have_count(2)
        expect(items.last.locator('option').filter(has_text=PERSONAL)).to_have_count(1)
        items.last.select_option(PERSONAL)
        expect(form).to_contain_text('$60.25 business')
        expect(form).to_contain_text('$8.22 personal')
        assert form.evaluate('e=>e.scrollWidth<=e.clientWidth+2')
        with page.expect_response(lambda r:r.url.endswith('/receipts') and r.request.method=='POST') as saved:
            form.get_by_role('button',name='Save Receipt',exact=True).click()
        assert saved.value.ok,saved.value.text()[:250]
        split=saved.value.json()['item']
        assert split['expense_lines'][1]['category']==PERSONAL
        assert api.post(base+'/receipts/'+split['id']+'/authorize').ok
        statement=dict(issuer='Test card',period_start=today,period_end=today,transactions=[
            dict(date=today,vendor='Mixed Stop',amount=68.47,expense_scope='business',category='Fuel',card_last4='1234'),
            dict(date=today,vendor='Personal Stop',amount=3.25,expense_scope='personal',category='Meals'),
            dict(date=today,vendor='Other Stop',amount=4.5,expense_scope='business',category='Other')])
        posted=api.post(base+'/accounting/statements',data=statement)
        assert posted.ok,posted.text()[:250]
        page.set_viewport_size({'width':1200,'height':880})
        page.goto(base+'/ui')
        page.locator('#navAccounting').evaluate('e=>e.click()')
        page.get_by_label('Office PIN').fill(ACCOUNT_PIN)
        page.get_by_role('button',name='Unlock',exact=True).click()
        page.get_by_role('button',name='Receipts & Statements',exact=False).first.click()
        page.get_by_text('Dashboard & Reports',exact=True).click()
        page.set_viewport_size({'width':390,'height':844})
        summary=page.locator('#acct_content details').filter(has_text='Dashboard & Reports')
        expect(summary).to_contain_text('$60.25')
        expect(summary).to_contain_text('$8.22')
        page.get_by_role('button',name='View Statement',exact=True).click()
        modal=page.get_by_role('dialog',name='Statement ticket')
        rows=modal.locator('.pds-tx-row')
        mixed=rows.filter(has_text='Mixed Stop')
        expect(mixed).to_contain_text('Receipt matched')
        expect(mixed).to_contain_text('$60.25 business')
        expect(modal.locator('.pds-accounting-metrics')).to_contain_text('$11.47')
        personal=rows.filter(has_text='Personal Stop')
        expect(personal).not_to_contain_text('Missing receipt')
        expect(personal).to_contain_text('Personal')
        expect(personal.get_by_role('button',name='Link receipt')).to_have_count(0)
        other=rows.filter(has_text='Other Stop')
        expect(other).to_contain_text('Missing receipt')
        other.get_by_label('Expense type').select_option('personal')
        expect(other).not_to_contain_text('Missing receipt')
        expect(other).to_contain_text('Personal')
        expect(modal.locator('.pds-accounting-metrics')).to_contain_text('$15.97')
        assert modal.evaluate('e=>e.scrollWidth<=e.clientWidth+2')
        if shots:modal.screenshot(path=str(shots/'expense-matching-phone.png'))
        modal.get_by_role('button',name='Close ticket').click()
        page.set_viewport_size({'width':1200,'height':880})
        page.get_by_role('button',name='Overview & Tax Report',exact=False).first.click()
        expect(page.get_by_role('button',name='Authorized receipt expenses')).to_contain_text('$60.25')
        expect(page.locator('.pds-expense-section')).to_contain_text('$60.25')
        expect(page.locator('.pds-expense-section')).not_to_contain_text('$8.22')
        page.get_by_role('button',name='Spending by employee').click()
        expect(page.locator('.drawer').last).to_contain_text('$60.25')
        assert not errors,errors
        browser.close()
        print('Phone split receipt, authorization, personal charge, statement link and business-only reports verified.')


if __name__=='__main__':
    run_fixture(SERVER,check)
