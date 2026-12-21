"""Use normal office controls with a private local fixture and simulated merchant and caller."""
from playwright.sync_api import expect,sync_playwright
from browser_office_review_765 import SERVER,ACCOUNT_PIN,CENTER_PIN,TEST_PASSWORD,TEST_PIN
from browser_moses_office_662 import run_fixture


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1140,'height':820})
        api=ctx.request
        for path,data in [('/auth/login',dict(username='documentqa',password=TEST_PASSWORD)),('/auth/login-pin',dict(pin=TEST_PIN)),
                          ('/pds-moses-center/unlock',dict(pin=CENTER_PIN)),('/accounting/unlock',dict(pin=ACCOUNT_PIN))]:
            assert api.post(base+path,data=data).ok
        p=ctx.new_page()
        p.set_default_timeout(8000)
        p.goto(base+'/ui');p.locator('#navReceptionist').click()
        p.get_by_role('button',name='Log phone call').click()
        for label,value in [('Caller name','Jamie'),('Callback number','5555550116'),('Company','Example Site'),('What did the caller request?','Please send a technician. The only exit is blocked.')]:
            p.get_by_label(label,exact=True).fill(value)
        p.get_by_role('button',name='Add call for review').click()
        expect(p.get_by_role('link',name='Call 5555550116')).to_be_visible()
        expect(p.get_by_role('definition').filter(has_text='Immediate review')).to_be_visible()
        p.goto(base+'/ui');p.locator('#navReceptionist').click()
        assert api.post(base+'/pds-moses-center/cases',data=dict(subject='Receipt',sender='Store <orders@example.test>',
            body='Please check this before posting.\nMerchant: Demo Shop\nTransaction date: 2026-12-07\nYour digital receipt\nPrinter toner $49.00\nTotal paid: $49.00\nCard ending 2345\nReceipt #ABC321')).ok
        p.get_by_role('button',name='Refresh inbox').click()
        p.get_by_role('button',name='Review expense receipt',exact=True).click()
        expect(p.get_by_label('Merchant',exact=True)).to_have_value('Demo Shop')
        expect(p.get_by_label('Card ending')).to_have_value('2345')
        expect(p.get_by_label('Item description')).to_have_value('Printer toner')
        p.get_by_label('Item category').select_option(label='Personal / Nonbusiness')
        expect(p.get_by_text('$49.00 personal',exact=False).first).to_be_visible()
        p.get_by_label('Expense notes').fill('Office copy')
        p.get_by_role('button',name='Save for later').click()
        p.locator('.drawer').last.get_by_role('button',name='Review expense receipt',exact=True).click()
        expect(p.get_by_label('Expense notes')).to_have_value('Office copy')
        expect(p.get_by_label('Item category')).to_have_value('Personal / Nonbusiness')
        p.get_by_label('Item category').select_option(label='Office Supplies')
        p.get_by_role('button',name='File in Accounting receipts').click()
        expect(p.get_by_text('Verify payment before filing.',exact=True)).to_be_visible()
        assert not api.get(base+'/receipts').json()['items']
        p.get_by_label('I verified that this expense was paid').check()
        p.get_by_role('button',name='File in Accounting receipts').click()
        p.get_by_role('button',name='Open Accounting receipts').click()
        expect(p.get_by_text('Demo Shop',exact=False).first).to_be_visible()
        records=api.get(base+'/receipts').json()['items']
        assert len(records)==1 and records[0]['expense_lines'][0]['amount']==49 and records[0]['notes']=='Office copy'
        assert records[0]['expense_lines'][0]['category']=='Office Supplies'
        phone=next(r for r in api.get(base+'/pds-moses-center/cases').json()['items'] if r.get('channel')=='Phone')
        assert api.post(base+'/pds-moses-center/cases/'+phone['id'],data={**phone,'action':'Save review','assign_to_me':True}).ok
        p.locator('#navMyAssignments').click()
        expect(p.get_by_role('heading',name='My Moses assignments (1)')).to_be_visible()
        p.get_by_role('button',name=phone['subject'],exact=True).click()
        expect(p.get_by_role('link',name='Call 5555550116')).to_be_visible()
        browser.close()
        print('Phone entry and priority, receipt classification, saved corrections, payment verification, one posting and Accounting navigation passed.',flush=True)


if __name__=='__main__':run_fixture(SERVER,check)
