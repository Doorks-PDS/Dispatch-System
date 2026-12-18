"""Recover an emailed Excel statement and change a charge from Atlas in a disposable workspace."""
from playwright.sync_api import expect, sync_playwright
from browser_moses_office_662 import run_fixture
from network_office_review_773 import server, TEST_PASSWORD, TEST_PIN
from amex_workbook_fixture import workbook

SEED="""
req=SimpleNamespace(app=app)
case=inbox.ingest(req,'retained-workbook',center.Input(sender='sender@example.test',subject='Your monthly statement is ready',
    body='Your American Express statement is ready.'),[('activity.xlsx',WORKBOOK)],[],automatic=True)
with inbox.database(req) as db:
    item=inbox.ticket(db,case)
    fields=dict(item['fields'],auto_intake='checked',auto_reason='Choose the original statement attachment.')
    db.execute('UPDATE tickets SET fields=? WHERE id=?',(json.dumps(fields),case))
"""


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        context=browser.new_context(viewport={'width':1280,'height':820})
        for path,data in [('/auth/login',dict(username='documentqa',password=TEST_PASSWORD)),('/auth/login-pin',dict(pin=TEST_PIN)),('/platforms/switch',dict(platform='sdc'))]:
            assert context.request.post(base+path,data=data).ok
        page=context.new_page()
        page.goto(base+'/ui')
        page.get_by_role('button',name='Atlas Center',exact=True).click()
        page.get_by_role('button',name='Filed by Atlas').click()
        page.locator('button.atlas-mail-ticket').filter(has_text='Your monthly statement is ready').click()
        page.get_by_role('button',name='Review statement charges').click()
        report=page.get_by_role('dialog',name='Statement charges')
        expect(report).to_contain_text('3 rows read')
        charge=report.locator('article').filter(has_text='Ad purchase')
        expect(charge).to_contain_text('A Example')
        expect(charge).to_contain_text('business')
        baseline=context.request.get(base+'/sdc/accounting/spending?period=all').json()
        scopes={group['id']:float(group['net']) for group in baseline['breakdowns']['by_scope']}
        total=float(baseline['summary']['net'])
        charge.get_by_role('button',name='Open expense').click()
        form=page.get_by_role('dialog',name='Review expense')
        expect(form).to_be_visible()
        payer=form.locator('[name=person_id]')
        assert payer.locator('option').all_text_contents()==['Choose a person','Unassigned — review later','Jason Brewster','Reese Brewster']
        payer.click()
        expect(page.locator('.sdc-record-drawer[open]')).to_have_count(0)
        page.keyboard.press('Escape')
        payer.select_option('sdc:reese-brewster')
        form.locator('[name=expense_scope]').select_option('personal')
        form.get_by_role('checkbox',name='I checked the date',exact=False).check()
        form.locator('[type=submit]').click()
        expect(form).to_be_hidden()
        page.get_by_role('button',name='All time',exact=True).click()
        metrics=page.locator('#sdcSpendMetrics')
        def amount(label):
            return metrics.locator('.sdc-spend-metric').filter(has=page.get_by_text(label,exact=True)).locator('strong')
        for label,value in [('Net spending',total),('Personal spending',scopes.get('personal',0)+80),
                            ('Business spending',scopes['business']-80),('Awaiting classification',scopes['unclassified'])]:
            expect(amount(label)).to_have_text(f'${value:,.2f}')
        page.locator('#sdcSpendRows tr').filter(has_text='Ad purchase').get_by_role('button',name='Review / edit').click()
        form.locator('[name=expense_scope]').select_option('business')
        form.get_by_role('checkbox',name='I checked the date',exact=False).check()
        form.locator('[type=submit]').click()
        expect(form).to_be_hidden()
        expect(amount('Business spending')).to_have_text(f"${scopes['business']:,.2f}")
        expect(amount('Net spending')).to_have_text(f'${total:,.2f}')
        rows=context.request.get(base+'/sdc/accounting/spending?period=all').json()['items']
        matched=[r for r in rows if r['vendor']=='Ad purchase']
        assert len(matched)==1 and matched[0]['expense_scope']=='business' and matched[0]['person_name']=='Reese Brewster'
        print('Passed retained workbook, automatic filing, statement review and editing the same expense.')
        browser.close()


if __name__=='__main__':
    run_fixture(server.replace('uvicorn.run(', 'import json\nWORKBOOK='+repr(workbook())+'\n'+SEED+'\nuvicorn.run('),check)
