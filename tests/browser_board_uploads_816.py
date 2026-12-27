"""Disposable Draft Board. Exercise multiple portal uploads with no real transmissions."""
from pathlib import Path
from playwright.sync_api import expect, sync_playwright
from browser_moses_billing_board_725 import SERVER, SETUP, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport=dict(width=1280,height=855),accept_downloads=True)
        api=ctx.request
        for path,data in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+'/auth/'+path,data=data).ok
        endpoint=base+'/moses-action-center/pds/billing-board'
        delivery=base+'/crm/document-delivery'
        ids={c['name']:c['id'] for c in api.get(delivery).json()['items']}
        names=('North Entry','South Entry','West Entry')
        for name in names:
            assert api.patch(delivery+'/'+ids[name],data={'invoice':True,'url':'https://fixture.example.test/'+name.split()[0]}).ok
        def row(name):
            return next(r for r in api.get(endpoint+'?saved=true').json()['rows'] if r['customer']==name)
        for item in api.get(endpoint).json()['rows']:
            if item['customer'] not in (*names,'Third Entry'):continue
            path=endpoint+'/invoice/'+item['job_id']
            assert api.post(path+'/prepare',data={'revision':item['revision']}).ok
            if item['customer'] in names[:2]:
                assert api.post(path+'/stage',data={'revision':row(item['customer'])['revision']}).ok
        page=ctx.new_page()
        errors=[]
        writes=[]
        page.on('pageerror',lambda err:errors.append(str(err)))
        page.on('request',lambda r:writes.append(r.url) if r.method=='POST' and endpoint in r.url else None)
        ctx.route('**/*',lambda r:r.continue_() if r.request.url.startswith(base+'/') else
                  r.fulfill(body='Fixture portal') if r.request.url.startswith('https://fixture.example.test/') else r.abort())
        page.goto(base+'/ui')
        page.locator('#workspaceMosesBubble').wait_for()
        page.evaluate("document.dispatchEvent(new CustomEvent('pds-open-draft-library',{detail:{kind:'invoice'}}))")
        board=page.locator('#pdsMosesWorkQueue section.billing-board[data-moses-tab=invoice]')
        def card(name):return board.locator('article').filter(has_text=name)
        def button(host,label):return host.get_by_role('button',name=label,exact=True)
        for name in (*names,'Third Entry'):
            card(name).get_by_role('switch').check()
        expect(button(board,'Review emails (1)')).to_be_enabled()
        dialog=page.get_by_role('dialog',name='Review selected uploads')
        page.once('dialog',lambda d:d.dismiss())
        button(board,'Review uploads (3)').click()
        expect(dialog).to_have_count(0)
        assert not writes
        page.once('dialog',lambda d:d.accept())
        button(board,'Review uploads (3)').click()
        expect(dialog).to_contain_text('3 pending',timeout=20000)
        expect(dialog).not_to_contain_text('Third Entry')
        assert len(writes)==1 and writes[0].endswith('/stage'),writes
        assert not row('Third Entry')['number']
        def entry(name):return dialog.locator('.billing-emails-list > section').filter(has_text=name)
        for width in (1280,390,320):
            page.set_viewport_size(dict(width=width,height=850))
            assert dialog.evaluate('el=>[el,...el.querySelectorAll("section")].every(n=>n.scrollWidth<=n.clientWidth+2)')
            expect(button(dialog,'Back to drafts')).to_be_in_viewport()
            if screenshots:page.screenshot(path=screenshots/f'portal-review-{width}.png')
        def handoff(name,mark):
            chosen=entry(name)
            number=row(name)['number']
            expect(chosen.get_by_role('link',name=number+'.pdf')).to_be_visible()
            with page.expect_download() as download, ctx.expect_page() as portal:
                button(chosen,'Open portal').click()
            popup=portal.value
            popup.wait_for_url('https://fixture.example.test/'+name.split()[0])
            assert popup.evaluate('window.opener===null')
            popup.close()
            assert download.value.suggested_filename==number+'.pdf'
            assert Path(download.value.path()).read_bytes().startswith(b'%PDF')
            ready=page.get_by_role('dialog',name='Invoice ready to upload')
            expect(ready).to_contain_text(name)
            expect(ready).to_contain_text(number)
            if mark:
                page.once('dialog',lambda d:d.accept())
                button(ready,'Mark already uploaded').click()
                expect(button(ready,'Marked uploaded')).to_be_disabled()
            button(ready,'Done').click()
            expect(chosen).to_contain_text('Marked uploaded' if mark else 'Awaiting upload confirmation')
        handoff('North Entry',False)
        assert len(writes)==1 and not row('North Entry')['upload_receipt']
        handoff('South Entry',True)
        expect(dialog).to_contain_text('1 marked uploaded · 2 pending')
        expect(button(entry('South Entry'),'Open portal')).to_have_count(0)
        assert len(writes)==2 and writes[1].endswith('/upload-status') and row('South Entry')['upload_receipt']['uploaded']
        # Another office user changes the third account to email in the middle of review.
        assert api.patch(delivery+'/'+ids['West Entry'],data={'invoice':False}).ok
        button(entry('West Entry'),'Open portal').click()
        expect(dialog).to_contain_text('1 marked uploaded · 1 pending · 1 held')
        expect(button(entry('West Entry'),'Open portal')).to_have_count(0)
        expect(page.get_by_role('dialog',name='Invoice ready to upload')).to_have_count(0)
        button(dialog,'Back to drafts').click()
        expect(dialog).not_to_be_visible()
        expect(board).to_contain_text('Ready to upload (1)')
        assert len(writes)==2 and not errors, (writes,errors)
        # Quick edit offers the correct review route for a portal estimate.
        target='Estimate Labor'
        assert api.patch(delivery+'/'+ids[target],data={'estimate':True,'url':'https://fixture.example.test/Estimate'}).ok
        item=next(r for r in api.get(endpoint).json()['rows'] if r['customer']==target)
        assert api.post(endpoint+'/estimate/'+item['job_id']+'/prepare',data={'revision':item['revision']}).ok
        button(page.locator('#pdsMosesWorkQueue'),'Estimates').click()
        board=page.locator('#pdsMosesWorkQueue section.billing-board[data-moses-tab=estimate]')
        button(card(target),'Quick edit').click()
        editor=page.get_by_role('dialog',name='Quick edit estimate')
        expect(button(editor,'Save & review email')).to_have_count(0)
        editor.get_by_label('Payment terms').fill('Net 45')
        button(editor,'Save & review upload').click()
        expect(dialog).to_contain_text('1 pending',timeout=20000)
        expect(entry(target)).to_contain_text('fixture.example.test')
        assert row(target)['number'].startswith('RE')
        # An enabled account with a new URL also requires a fresh review.
        assert api.patch(delivery+'/'+ids[target],data={'url':'https://fixture.example.test/Changed'}).ok
        button(entry(target),'Open portal').click()
        expect(dialog).to_contain_text('Portal address changed')
        expect(page.get_by_role('dialog',name='Estimate ready to upload')).to_have_count(0)
        assert len([p for p in writes if p.endswith('/upload-status')])==1 and not errors,(writes,errors)
        assert not any('/email/' in p for p in writes)
        print('Three portal documents, separate email selection, approval, skipped handoff, stale destination and mobile layout passed.')
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run',SETUP+'\nuvicorn.run'),check)
