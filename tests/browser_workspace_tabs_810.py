"""Exercise Office Admin tabs, edited suggestions and gated tools in local workspaces."""
from playwright.sync_api import expect,sync_playwright
from browser_document_integrity_719 import SERVER,TEST_PASSWORD,TEST_PIN
from browser_moses_office_662 import run_fixture


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport=dict(width=1320,height=860))
        api=ctx.request
        for url,data in [('/auth/login',dict(username='documentqa',password=TEST_PASSWORD)),('/auth/login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+url,data=data).ok
        page=ctx.new_page()
        errors=[]
        page.on('pageerror',lambda err:errors.append(str(err)))
        page.set_default_timeout(12000)
        for platform,request,extra,expected in (
            ('pds','Create a tab named Desk with suppliers, parts list and payables','receipts','Receipts & Statements'),
            ('sdc','Make a workspace tab called Desk with products and Atlas Learning','course setup','Learning settings')):
            assert api.post(base+'/platforms/switch',data=dict(platform=platform)).ok
            if platform=='sdc':page.set_viewport_size(dict(width=390,height=844))
            endpoint=base+'/platform-layout/'+platform
            page.goto(base+'/ui')
            page.locator('#workspaceMosesBubble').click()
            chat=page.locator('#workspaceMosesPanel')
            for question in (request,'Also add '+extra,'Move '+extra+' first','Call it My team'):
                page.locator('#mosesChatMessage').fill(question)
                with page.expect_response(lambda r:r.url.endswith('/doorks-assistant/chat')) as reply:
                    chat.get_by_role('button',name='Send message',exact=True).click()
                answer=reply.value.json()
                assert answer['navigation'][0]['group']=='Workspace tabs',answer.get('answer')
                expect(chat.get_by_role('button',name='Review in Platform Editor',exact=True).last).to_be_visible()
            chat.get_by_role('button',name='Review in Platform Editor',exact=True).last.click()
            q=page.get_by_role('dialog',name='Platform Editor')
            expect(q.get_by_label('Custom page name')).to_have_value('My team')
            expect(q.get_by_label('Layout preview').locator('span').first).to_have_text(expected)
            assert api.get(endpoint).json()['revision']==0
            q.get_by_role('button',name='Publish layout').click()
            expect(q.get_by_role('status')).to_contain_text('published')
            assert q.evaluate('n=>n.scrollWidth<=n.clientWidth+1')
            q.get_by_role('button',name='Close',exact=True).click()
            page.goto(base+'/ui')
            if platform=='sdc':page.get_by_role('button',name='Open navigation').click()
            page.locator('.ops-workspace-tabs').get_by_role('button',name='My team',exact=True).click()
            sheet=page.get_by_role('dialog',name='My team')
            expect(sheet.get_by_role('button',name=expected,exact=True)).to_be_visible()
            sheet.get_by_role('button',name='Edit tab',exact=True).click()
            expect(q.get_by_label('Custom page name')).to_have_value('My team')
            q.get_by_label("Page to edit").select_option("-1")
            template="Purchasing" if platform=="pds" else "Learning studio"
            q.get_by_role('button',name=template,exact=False).first.click()
            expect(q.get_by_label('Custom page name')).to_have_value(template)
            q.get_by_role('button',name='Move tab up',exact=True).click()
            q.get_by_role('button',name='Publish layout',exact=True).click()
            expect(q.get_by_role('status')).to_contain_text('published')
            q.get_by_role('button',name='Close',exact=True).click()
            assert [b["name"] for b in api.get(endpoint).json()["layout"]["Workspace tabs"]["boards"]]==[template,"My team"]
            page.goto(base+'/ui')
            page.locator('#workspaceMosesBubble').click()
            page.locator('#mosesChatMessage').fill('Open the My team tab')
            chat.get_by_role('button',name='Send message',exact=True).click()
            chat.get_by_role('button',name='Open My team',exact=True).last.click()
            expect(sheet).to_be_visible()
            if platform=='pds':
                sheet.get_by_role('button',name='Accounts Payable').click()
                expect(page.get_by_label('Office PIN')).to_be_visible()
                assert api.get(base+'/accounting/access').json()['unlocked']==False
            else:
                with page.expect_popup() as popup:
                    sheet.get_by_role('button',name='Atlas Learning',exact=True).click()
                assert popup.value.url==base+'/software/learning'
                popup.value.close()
            print('Published private '+platform+' tab, reopened and verified shortcut.',flush=True)
        assert not errors,errors
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER,check)
