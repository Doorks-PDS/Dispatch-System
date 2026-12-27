"""Exercise authenticated Atlas navigation without posting drafts, code or purchases."""
from playwright.sync_api import expect,sync_playwright
from browser_document_integrity_719 import SERVER,TEST_PASSWORD,TEST_PIN,run_fixture

OWNER="""
import os
os.environ['DOORKS_ASSISTANT_OWNER_ID']=s.users_store.get_by_username('documentqa')['id']
"""


def check(base,chrome,shots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1260,'height':900})
        api=ctx.request
        for path,data in [('/auth/login',dict(username='documentqa',password=TEST_PASSWORD)),
                          ('/auth/login-pin',dict(pin=TEST_PIN)),('/platforms/switch',dict(platform='sdc'))]:
            assert api.post(base+path,data=data).ok
        ctx.route('**/*',lambda route:route.continue_() if route.request.url.startswith(base+'/') else route.abort())
        page=ctx.new_page()
        page.set_default_timeout(8000)
        errors=[]
        page.on('pageerror',lambda exc:errors.append(str(exc)))
        page.goto(base+'/ui')
        panel=page.locator('#workspaceMosesPanel')
        def open_panel():
            if not panel.is_visible():
                page.get_by_role('button',name='Open Atlas assistant').click()
        def ask(text,*targets):
            open_panel()
            panel.locator('#mosesChatMessage').fill(text)
            with page.expect_response(lambda r:r.url.endswith('/doorks-assistant/chat')) as sent:
                panel.get_by_role('button',name='Send message',exact=True).click()
            assert sent.value.ok,sent.value.text()[:200]
            data=sent.value.json()
            print(text,[item['target'] for item in data.get('navigation',[])],flush=True)
            assert all(any(n['target']==name for n in data['navigation']) for name in targets),str(data)[:350]
            expect(panel.get_by_role('button',name='Send message',exact=True)).to_be_enabled()
        def tool(target):
            return panel.locator('[data-atlas-destination="'+target+'"]').last
        for text,name,path in [('Open the Atlas storefront','sdc_atlas_storefront','/software'),
                               ('Open the door storefront','sdc_storefront','/saddleback/doors'),
                               ('Take me to Atlas Learning','sdc_learning','/software/learning'),
                               ('Open My Learning','sdc_my_learning','/learning')]:
            ask(text,name)
            with ctx.expect_page() as opened:
                tool(name).click()
            popup=opened.value
            popup.wait_for_load_state('domcontentloaded')
            assert popup.url.startswith(base+path),popup.url
            assert not popup.evaluate('!!window.opener')
            assert 'Not Found' not in popup.locator('body').inner_text()[:200]
            popup.close()
        ask('Open learning settings','sdc_learning_settings')
        tool('sdc_learning_settings').click()
        learning=page.get_by_role('dialog',name='Atlas Learning checkout')
        expect(learning.get_by_role('button',name='Install verified courses')).to_be_visible()
        learning.get_by_role('button',name='Close').click()
        ask('Open software leads','sdc_software_inquiries')
        tool('sdc_software_inquiries').click()
        expect(page.frame_locator('iframe[title="Atlas software sales and inquiry management"]').locator('#leads')).to_be_attached()
        ask('Open products','sdc_products')
        tool('sdc_products').click()
        expect(page.locator('#workspaceBody')).to_contain_text('Products')
        ask('Open the Business Hub','sdc_business_hub')
        tool('sdc_business_hub').click()
        expect(page.locator('#businessHubActions')).to_be_visible()
        ask('Show web design tools','sdc_project_files','sdc_ai_coding','sdc_atlas_storefront')
        # A slow project list must not trap the user behind the dialog.
        pending=[]
        pattern='**/doorks-assistant/atlas/file-projects'
        page.route(pattern,lambda route:pending.append(route))
        with page.expect_request(pattern):
            tool('sdc_project_files').click()
        files=page.get_by_role('dialog',name='Project files')
        expect(files).to_be_visible()
        files.get_by_role('button',name='Back to chat').click()
        expect(files).not_to_be_visible()
        assert len(pending)==1
        pending[0].continue_()
        page.unroute(pattern)
        ask('Show software tools','sdc_terminal','sdc_ai_coding','sdc_project_files')
        for key in ('sdc_terminal','sdc_ai_coding'):
            tool(key).click()
            dialog=page.get_by_role('dialog',name='Atlas development terminal')
            expect(dialog).to_be_visible()
            coding=dialog.get_by_label('Coding request')
            if key=='sdc_ai_coding':expect(coding).to_be_visible()
            else:expect(coding).to_be_hidden()
            page.keyboard.press('Escape')
        ask('Open the platform editor','platform_editor')
        panel.get_by_role('button',name='Platform Editor',exact=True).last.click()
        editor=page.get_by_role('dialog',name='Platform Editor')
        expect(editor).to_be_visible()
        editor.get_by_role('button',name='Close',exact=True).click()
        ask('Open business settings','settings_home')
        panel.get_by_role('button',name='Business settings',exact=True).last.click()
        expect(page.locator('#sdcAssistantConfig')).to_be_visible()
        page.set_viewport_size({'width':390,'height':844})
        page.reload()
        open_panel()
        panel.get_by_role('button',name='Chats and tools').click()
        saved=panel.get_by_role('navigation',name='Saved conversations')
        saved.get_by_role('button').first.click()
        expect(tool('sdc_learning_settings')).to_be_visible()
        expect(panel.locator('[data-atlas-destination=sdc_project_files]')).to_have_count(2)
        tool('sdc_learning_settings').click()
        expect(learning).to_be_visible()
        learning.get_by_role('button',name='Close').click()
        open_panel()
        ask('Show web design tools','sdc_atlas_storefront')
        ask('The first one','sdc_project_files')
        assert page.locator('body').get_attribute('data-platform')=='sdc'
        expect(tool('sdc_products')).to_be_attached()
        page.locator('#platformSelect').select_option('pds')
        expect(page.locator('body')).to_have_attribute('data-platform','pds')
        expect(page.locator('#workspaceBody')).not_to_contain_text('SDC — Products')
        expect(panel.locator('[data-atlas-destination]')).to_have_count(0)
        assert not errors,errors
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run(',OWNER+'\nuvicorn.run('),check)
