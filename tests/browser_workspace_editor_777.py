"""Review chat proposals, publish, reopen and restore layouts on desktop and mobile."""
from playwright.sync_api import expect,sync_playwright
from browser_document_integrity_719 import SERVER,TEST_PASSWORD,TEST_PIN
from browser_moses_office_662 import run_fixture


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport=dict(width=1300,height=850))
        api=ctx.request
        for url,data in [('/auth/login',dict(username='documentqa',password=TEST_PASSWORD)),('/auth/login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+url,data=data).ok
        page=ctx.new_page()
        errors=[]
        page.on('pageerror',lambda err:errors.append(str(err)))
        page.set_default_timeout(12000)
        def ask(message,button):
            page.goto(base+'/ui')
            page.locator('#workspaceMosesBubble').click()
            page.locator('#mosesChatMessage').fill(message)
            page.get_by_role('button',name='Send message',exact=True).click()
            action=page.locator('#workspaceMosesPanel').get_by_role('button',name=button,exact=True).last
            expect(action).to_be_visible()
            expect(page.locator('#workspaceMosesPanel .ops-chat-preview').last).to_be_visible()
            action.click()
            return page.get_by_role('dialog').last

        for platform,hub in [('pds','Estimates, invoices & orders'),('sdc','Business Hub')]:
            assert api.post(base+'/platforms/switch',data=dict(platform=platform)).ok
            if platform=='sdc':page.set_viewport_size(dict(width=390,height=844))
            endpoint=base+'/platform-layout/'+platform
            q=ask('Create a page called Service Desk with Estimates and Invoices','Review in Platform Editor')
            expect(q.get_by_label('Custom page name')).to_have_value('Service Desk')
            assert api.get(endpoint).json()['revision']==0
            expect(q.get_by_label('Layout preview')).to_contain_text('Invoices')
            q.get_by_label('Label for Invoices').fill('Final billing')
            q.get_by_role('button',name='Move Invoices up').click()
            q.get_by_role('button',name='Publish layout').click()
            expect(q.get_by_role('status')).to_contain_text('published')
            saved=api.get(endpoint).json()
            assert saved['layout'][hub]['boards'][0]['cards'][0]['label']=='Final billing'
            assert q.evaluate('n=>n.scrollWidth<=n.clientWidth+1')
            q.get_by_role('button',name='Close',exact=True).click()
            page.goto(base+'/ui')
            if platform=='sdc':
                page.get_by_role('button',name='Open navigation').click()
                page.locator('#doorksBusinessSidebar').get_by_role('button',name='Business Hub',exact=True).click()
            else:
                page.get_by_role('button',name='Business Hub',exact=False).first.click()
            page.get_by_role('button',name='Service Desk',exact=True).click()
            board=page.get_by_role('dialog',name='Service Desk')
            expect(board.get_by_role('button',name='Final billing')).to_be_visible()
            board.get_by_role('button',name='Final billing').click()
            expect(board).to_have_count(0)
            q=ask('Remove Invoices from the Service Desk page','Review in Platform Editor')
            expect(q.get_by_label('Custom page name')).to_have_value('Service Desk')
            expect(q.get_by_label('Label for Invoices')).to_have_count(0)
            assert api.get(endpoint).json()['revision']==1
            q.get_by_label('Module to add').select_option('Invoices')
            q.get_by_role('button',name='Add module').click()
            remove=q.get_by_role('button',name='Remove Invoices from page')
            assert remove.evaluate('b=>b.clientWidth >= b.scrollWidth && b.clientWidth >= 60')
            remove.click()
            expect(q.get_by_label('Label for Invoices')).to_have_count(0)
            q.get_by_label('Show Estimates').uncheck()
            q.get_by_role('button',name='Publish layout').click()
            expect(q.get_by_role('status')).to_contain_text('Show at least one module on Service Desk')
            assert api.get(endpoint).json()['revision']==1
            q.get_by_role('button',name='Close',exact=True).click()
            q=ask('Restore the layout to version 0','Review in Platform Editor')
            expect(q.get_by_text('Original hub layouts',exact=True)).to_be_visible()
            q.get_by_role('button',name='Restore selected version').click()
            expect(q.get_by_role('status')).to_contain_text('Restored')
            assert api.get(endpoint).json()['revision']==2 and api.get(endpoint).json()['layout']=={}
            assert api.get(endpoint+'/history/1').json()['data'][hub]['boards'][0]['name']=='Service Desk'
            q.get_by_role('button',name='Close',exact=True).click()
            if platform=='pds':
                q=ask('Set travel buffer to 45 minutes','Review scheduling rules')
                expect(q.get_by_label('Travel and overrun per stop (minutes)')).to_have_value('45')
                rules=base+'/pds-scheduling/operations-settings'
                assert api.get(rules).json()['rules']['buffer_minutes']==30
                q.get_by_role('button',name='Save rules').click()
                expect(q.get_by_role('status')).to_contain_text('saved')
                assert api.get(rules).json()['rules']['buffer_minutes']==45
                initial=api.get(base+'/pricing').json()['trip']
                ask('Set trip charge to $207.50','Review billing settings')
                expect(page.locator('#ps_trip')).to_have_value('207.5')
                assert api.get(base+'/pricing').json()['trip']==initial
                page.locator('#ps_save').click()
                expect(page.locator('#ps_status')).to_have_text('Billing settings saved.')
                assert api.get(base+'/pricing').json()['trip']==207.5
                ask('Restore billing settings to version 0','Review billing settings')
                page.get_by_role('button',name='Restore selected version').click()
                expect(page.locator('#ps_trip')).to_have_value(str(int(initial)))
                assert api.get(base+'/pricing').json()['trip']==initial
        assert not errors,errors
        browser.close()
        print('Desktop Moses and phone Atlas chat previews, approval, live custom pages, reload, retained history, restore, and scheduling rules passed.')


if __name__=='__main__':
    run_fixture(SERVER,check)
