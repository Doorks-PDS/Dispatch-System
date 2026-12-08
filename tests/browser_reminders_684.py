"""Exercise two invoices for one account and a separate service-channel account."""
from browser_quickbooks_batch_680 import ENV, FIXTURE_SERVER, SEED, run_fixture, sync_playwright, expect

EXTRA = """
s.documents_store.create_pdf('invoice',dict(number='JS00684',customer_id=customer['id'],customer=customer['company_name'],terms='Net 30',items=[]))
from datetime import datetime,timezone
from app.services import pds_quickbooks_numbering as numbering
qb._save(numbering._links_path(req),dict(version=1,items={'invoice:'+n:dict(quickbooks_company_id=scope,quickbooks_number=n+'QB') for n in ['JS00680','JS00684','JS00681']}))
actions=[]
for n,account in [('JS00680',customer),('JS00684',customer),('JS00681',other)]:
    actions.append(dict(id=n,state='sent',completed_at=datetime.now(timezone.utc).isoformat(),snapshot=dict(
        number=n,kind='invoice',workspace='pds',customer=account['company_name'],to='qa@example.test',subject='QA invoice '+n)))
(Path(s.data_dir)/'moses_pds_document_delivery_actions.json').write_text(json.dumps(actions))
"""


def check(base,chrome,screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context()
        for path,data in [('login',dict(username='officeqa',password='localtest-only-662')),('login-pin',dict(pin='8341'))]:
            assert ctx.request.post(base+'/auth/'+path,data=data).ok
        p=ctx.new_page();p.set_default_timeout(6500);p.goto(base+'/ui')
        def accounting():
            p.locator('#navAccounting').click()
            pin=p.get_by_label('Office PIN')
            hub=p.locator('#pdsAcctHubCards')
            expect(pin.or_(hub)).to_be_visible()
            if pin.is_visible():
                pin.fill('1234')
                p.get_by_role('button',name='Unlock',exact=True).click()
            p.get_by_role('button',name='Accounts Receivable',exact=False).last.click()
        accounting()
        def toggle(number,name):
            return p.locator('#acct_content article').filter(has_text=number).get_by_role('switch',name=name,exact=False)
        expect(toggle('JS00681','Email reminders')).not_to_be_checked()
        toggle('JS00680','Email reminders').check()
        expect(toggle('JS00684','Email reminders')).to_be_checked()
        toggle('JS00684','Pause only').check()
        expect(toggle('JS00681','Email reminders')).not_to_be_checked()
        p.get_by_role('button',name='Business Hub',exact=False).first.click()
        for _ in range(2):p.get_by_text('Customers & Contacts',exact=True).filter(visible=True).last.click()
        p.get_by_role('button',name='Open customer Fixture Properties').click()
        control=p.locator('.drawer').last.get_by_role('switch',name='Email reminders',exact=False)
        expect(control).to_be_checked()
        with p.expect_response(lambda r:'/reminder-customers/' in r.url and r.request.method=='PUT') as saved:
            control.uncheck()
        assert saved.value.ok
        p.goto(base+'/ui');accounting()
        expect(toggle('JS00680','Email reminders')).not_to_be_checked()
        expect(toggle('JS00684','Email reminders')).not_to_be_checked()
        expect(toggle('JS00684','Pause only')).to_be_checked()
        print('Tracker synchronized both invoices. Customer drawer disabled both. Individual pause persisted. Other customer stayed off.',flush=True)
        p.get_by_role('button',name='Business Hub',exact=False).first.click()
        p.get_by_text('Email workspace',exact=True).filter(visible=True).first.click()
        ticket=p.locator('.mail-ticket').filter(has_text='QA invoice JS00684')
        ticket.locator('summary').click()
        expect(ticket.get_by_role('switch',name='Pause only JS00684')).to_be_checked()
        expect(ticket.get_by_role('switch',name='Email reminders',exact=False)).not_to_be_checked()
        with p.expect_response(lambda r:'/reminder-invoices/JS00684' in r.url and r.request.method=='PUT') as saved:
            ticket.get_by_role('switch',name='Pause only JS00684').uncheck()
        assert saved.value.ok
        p.goto(base+'/ui');accounting()
        card=p.locator('#acct_content article').filter(has_text='JS00684')
        card.get_by_role('button',name='Details & history').click()
        drawer=p.locator('.drawer').last
        p.once('dialog',lambda dialog:dialog.accept())
        drawer.get_by_role('button',name='Mark paid in Doorks').click()
        expect(drawer).to_contain_text('awaiting Desktop confirmation')
        expect(card).to_have_count(0)
        drawer.get_by_role('button',name='Close JS00684').click()
        p.locator('#navQuickBooks').click()
        p.get_by_role('button',name='Activity',exact=True).click()
        panel=p.locator('[data-qbh-panel="activity"]')
        p.set_viewport_size({'width':390,'height':844})
        expect(panel.locator('#qbhActivityRows article').filter(has_text='JS00684')).to_have_count(1)
        expect(panel.locator('#qbhActivityRows')).not_to_contain_text('PO-00681')
        panel.get_by_role('button',name='Purchase Orders',exact=True).click()
        expect(panel.locator('#qbhActivityRows')).to_contain_text('PO-00681')
        expect(panel.locator('#qbhActivityRows')).not_to_contain_text('JS00684')
        print('Mobile Activity switches one list between invoices and POs.')
        browser.close()


if __name__=='__main__':
    run_fixture(ENV+"os.environ['DOORKS_ACCOUNTING_PIN']='1234'\n"+FIXTURE_SERVER.replace('uvicorn.run',SEED+EXTRA+'\nuvicorn.run'),check)
