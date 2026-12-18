"""Review an older terms correction and stop the unissued write, using a fake server."""
from browser_reminder_808 import (ENV, SEED, SERVER, REMINDERS, TEST_PASSWORD, TEST_PIN,
                                  run_fixture, sync_playwright, expect)


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':390,'height':844})
        api=ctx.request
        assert api.post(base+'/auth/login',data=dict(username='documentqa',password=TEST_PASSWORD)).ok
        assert api.post(base+'/auth/login-pin',data=dict(pin=TEST_PIN)).ok
        api.post(base+'/pds-moses-center/morning-review')
        page=ctx.new_page()
        errors=[]
        page.on('pageerror',lambda error:errors.append(str(error)))
        path=base+'/pds-quickbooks/desktop/'
        info=api.get(path+'tracker').json()
        row=dict(info['desktop_invoices'][0],desktop=False,number='JS80113',terms='Net 45',due='2027-01-22',
                 status='Review invoice terms',terms_review=True,terms_can_sync=True,qb_number='3412',
                 terms_mismatch=True,qb_terms='Due on Receipt',qb_due='2026-12-08',reissue_required=True)
        info.update(invoices=[row],desktop_invoices=[])
        calls=[]
        def capture(route):
            action=route.request.url.rsplit('/',1)[1]
            calls.append((action,route.request.post_data_json))
            queued=action=='queue'
            row.update(terms_can_sync=not queued,terms_sync=dict(id='a'*32,
                       state='queued' if queued else 'stopped',
                       message='Waiting for Web Connector' if queued else 'Stopped before submission'))
            route.fulfill(json=row['terms_sync'])
        page.route(path+'tracker',lambda route:route.fulfill(json=info))
        page.route(path+'invoice-terms/JS80113/*',capture)
        page.goto(base+'/ui')
        page.locator('#navAccounting').evaluate('e=>e.click()')
        pin=page.get_by_label('Office PIN')
        expect(pin.or_(page.locator('#pdsAcctHubCards'))).to_be_visible(timeout=15000)
        if pin.is_visible():
            pin.fill(TEST_PIN)
            page.get_by_role('button',name='Unlock',exact=True).click()
        page.locator('#pdsAcctHubCards').get_by_role('button',name='Accounts Receivable').click()
        page.get_by_role('button',name='All time',exact=True).click()
        card=page.locator('#acct_content article').filter(has_text='JS80113')
        expect(card).to_contain_text('Net 45')
        expect(card).to_contain_text('QuickBooks still shows Due on Receipt')
        expect(card.get_by_role('button',name='Send reminder')).to_have_count(0)
        button=card.get_by_role('button',name='Sync invoice terms')
        page.once('dialog',lambda d:d.dismiss())
        button.click()
        assert not calls
        page.on('dialog',lambda d:d.accept())
        button.click()
        expect(card).to_contain_text('Waiting for Web Connector')
        card.get_by_role('button',name='Stop terms sync').click()
        expect(card).to_contain_text('Stopped before submission')
        assert calls==[('queue',dict(qb_number='3412',terms='Net 45',due_date='2027-01-22',confirm=True)),
                       ('stop',dict(check_id='a'*32))] and not errors, (calls,errors)
        browser.close()
        print('Receivables comparison, cancel, confirmed terms request and stop passed.')


if __name__=='__main__':
    config=ENV+f"os.environ['DOORKS_ACCOUNTING_PIN']={TEST_PIN!r}\n"
    run_fixture(config+SERVER.replace('uvicorn.run(',SEED+REMINDERS+'\nuvicorn.run('),check)
