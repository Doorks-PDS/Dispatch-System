"""Native workspace switching and the same card activity in Moses and Atlas."""
from playwright.sync_api import expect, sync_playwright
from browser_moses_office_662 import run_fixture
from browser_office_review_765 import ACCOUNT_PIN, TEST_PASSWORD, TEST_PIN
from network_office_review_773 import server
from amex_workbook_fixture import workbook


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1400,'height':900})
        api=ctx.request
        for url,payload in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+'/auth/'+url,data=payload).ok
        page=ctx.new_page()
        page.set_default_timeout(10000)
        page.goto(base+'/ui')
        switch=page.locator('#platformSelect')
        for dest in ['sdc','pds']:
            expect(switch).to_be_visible()
            assert switch.locator('option').evaluate_all('options=>options.map(o=>o.value)')==['pds','sdc']
            switch.click()
            expect(page.locator('.sdc-record-drawer[open]')).to_have_count(0)
            page.keyboard.press('Escape')
            switch.focus()
            switch.press('ArrowDown' if dest=='sdc' else 'ArrowUp')
            expect(page.locator('body')).to_have_attribute('data-platform',dest)
            if dest=='sdc':
                data=api.get(base+'/sdc/accounting/spending?period=all').json()
                assert [p['name'] for p in data['people']]==['Unassigned','Jason Brewster','Reese Brewster']
        assert api.post(base+'/accounting/unlock',data={'pin':ACCOUNT_PIN}).ok
        page.locator('#navReceptionist').click()
        page.locator('.moses-case').filter(has_text='QA monthly card statement').first.click()
        review=page.get_by_role('button',name='Review amex.xlsx')
        review.click()
        approve=page.get_by_role('button',name='Approve and file statement')
        expect(approve).to_be_visible()
        expect(page.get_by_text('A Example',exact=False).last).to_be_visible()
        assert api.get(base+'/accounting/statements').json()['items']==[]
        approve.click()
        expect(page.get_by_label('Paid by',exact=True).first).to_have_value('A Example')
        scope=page.get_by_label('Expense type',exact=True).first
        scope.select_option('personal')
        expect(scope).to_be_enabled()
        cat=page.get_by_label('Change transaction category').first
        cat.select_option('Tools & Equipment')
        expect(cat).to_be_enabled()
        payer=page.get_by_label('Paid by',exact=True).first
        payer.fill('Office purchaser')
        payer.press('Tab')
        expect(payer).to_be_enabled()
        rec,=api.get(base+'/accounting/statements').json()['items']
        first=rec['transactions'][0]
        assert (first['category'],first['employee'],first['expense_scope'])==('Tools & Equipment','Office purchaser','personal')
        assert first['cardholder']=='A Example' and rec['original_filename']=='amex.xlsx'
        print('Passed actual pointer/keyboard switch in both directions, isolated SDC roster, Moses attachment preview, approval, editable payer, category and expense type.')
        browser.close()


if __name__=='__main__':
    seed="center.store(req,center.Input(sender='office@example.test',subject='QA monthly card statement',body='Please review.'),'qa-784',[('amex.xlsx',"+repr(workbook())+")])\n"
    run_fixture(server.replace('uvicorn.run(',seed+'uvicorn.run('),check)
