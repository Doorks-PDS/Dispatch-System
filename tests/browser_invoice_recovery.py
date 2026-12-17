"""Exercise PDS invoice recovery with a disposable workspace and stubbed Desktop responses."""
from browser_quickbooks_batch_680 import ENV, SEED, FIXTURE_SERVER, run_fixture, sync_playwright, expect

LINK = """
from app.services import pds_quickbooks_numbering as numbering
qb._save(numbering._links_path(req), dict(version=1,items={'invoice:JS00680':
    dict(quickbooks_company_id=scope,quickbooks_record_id='txn-1',quickbooks_number='00612',source_hash='fixture')}))
"""


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx = browser.new_context(viewport={'width':1150,'height':850})
        assert ctx.request.post(base+'/auth/login',data={'username':'officeqa','password':'localtest-only-662'}).ok
        assert ctx.request.post(base+'/auth/login-pin',data={'pin':'8341'}).ok
        p = ctx.new_page()
        p.set_default_timeout(6000)
        errors, calls = [], []
        p.on('pageerror',lambda err:errors.append(str(err)))
        state = dict(number='JS00680',customer='Fixture Properties',total='100.00',state='linked',
                     quickbooks_number='00612',blocker='',matched=False,reference='',version='a'*64,
                     conflict='',message='Existing invoice link.')
        def recovery(route):
            if route.request.method=='GET':
                return route.fulfill(json=state)
            data=route.request.post_data_json
            calls.append(data)
            if data['action']=='check':
                state.update(reference=data['reference'],matched=True,version='b'*64)
                return route.fulfill(json={'message':'Match found.'})
            return route.fulfill(json={'message':'Local action saved.'})
        p.route('**/desktop/invoices/JS00680/recovery',recovery)
        p.route('**/documents/JS00680.pdf*',lambda r:r.fulfill(status=409,json={'detail':'Invoice is linked to QuickBooks.'}) if r.request.method=='DELETE' else r.continue_())
        p.goto(base+'/ui')
        p.locator('#navEstimateInvoice').click()
        p.locator('#pdsBusinessCards').get_by_text('Invoices',exact=True).click()
        row=p.locator('.jobrow').filter(has_text='JS00680')
        dlg=p.get_by_role('dialog',name='Fix QuickBooks link · JS00680')
        def btn(host,name):
            return host.get_by_role('button',name=name,exact=True)
        btn(row,'Fix QuickBooks link').click()
        expect(dlg).to_contain_text('$100.00')
        expect(dlg).to_contain_text('QuickBooks #00612')
        number=dlg.get_by_label('Existing QuickBooks invoice number')
        number.fill('00089')
        btn(dlg,'Check existing invoice').click()
        expect(dlg).to_contain_text('Verified match · QuickBooks #00089')
        assert calls==[dict(action='check',reference='00089',version='a'*64,confirm=True)]
        expect(dlg).to_contain_text('QuickBooks #00612')
        number.fill('00088')
        expect(btn(dlg,'Confirm link')).to_be_disabled()
        number.fill('00089')
        btn(dlg,'Confirm link').click()
        expect(dlg).to_contain_text('Local action saved.')
        assert calls[-1]==dict(action='confirm',version='b'*64,confirm=True)
        btn(dlg,'Close').click()
        state.update(conflict='This number belongs to JS00681.')
        p.once('dialog',lambda d:d.accept())
        btn(row,'Delete').click()
        expect(dlg).to_contain_text('Invoice is linked to QuickBooks.')
        expect(dlg).to_contain_text('This number belongs to JS00681.')
        expect(btn(dlg,'Confirm link')).to_have_count(0)
        p.set_viewport_size({'width':320,'height':680})
        assert dlg.evaluate('e=>e.scrollWidth<=e.clientWidth+1')
        questions=[]
        def reject(d):
            questions.append(d.message)
            d.dismiss()
        p.once('dialog',reject)
        btn(dlg,'Delete from Doorks only').click()
        assert len(calls)==2
        assert all(word in questions[0] for word in ('JS00680','00612','Fixture Properties','$100.00','archive','untouched'))
        p.once('dialog',lambda d:d.accept())
        btn(dlg,'Delete from Doorks only').click()
        expect(dlg).to_contain_text('Local action saved.')
        assert calls[-1]==dict(action='remove',version='b'*64,confirm=True)
        btn(dlg,'Close').click()
        p.set_viewport_size({'width':1150,'height':850})
        p.locator('#navQuickBooks').click()
        state.update(blocker='A payment requires reconciliation.')
        for name in ['Invoice','Activity']:
            if name=='Activity':p.locator('[data-qbh-tab=activity]').click()
            article=p.locator('#qbh'+name+'Rows article.qbh-invoice').filter(has_text='JS00680')
            article.get_by_text('More actions',exact=True).click()
            btn(article,'Fix QuickBooks link').click()
            expect(dlg).to_contain_text(state['blocker'])
            for label in ['Check existing invoice','Confirm link','Delete from Doorks only']:
                expect(btn(dlg,label)).to_have_count(0)
            btn(dlg,'Close').click()
        assert len(calls)==3 and not errors, errors
        browser.close()


if __name__=='__main__':
    run_fixture(ENV+FIXTURE_SERVER.replace('uvicorn.run',SEED+LINK+'\nuvicorn.run'),check)
