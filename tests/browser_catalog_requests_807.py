"""Office chat can propose, correct and separately confirm the right workspace product."""
from playwright.sync_api import expect, sync_playwright
from browser_moses_office_662 import run_fixture
from browser_office_review_765 import SERVER, TEST_PASSWORD, TEST_PIN

SETTINGS="""
os.environ.update(DOORKS_SDC_MOSES_ACTIONS_ENABLED='true', DOORKS_MOSES_PDS_PART_ACTIONS_ENABLED='true')
"""


def check(base, chrome, _):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport=dict(width=390,height=844))
        api=ctx.request
        for path,data in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+'/auth/'+path,data=data).ok
        page=ctx.new_page()
        page.set_default_timeout(14000)
        errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        panel=page.locator('#workspaceMosesPanel')

        def ask(message):
            if not panel.is_visible():
                page.locator('#workspaceMosesBubble').click()
            page.locator('#mosesChatMessage').fill(message)
            with page.expect_response(lambda r:r.url.endswith('/doorks-assistant/chat')) as result:
                panel.get_by_role('button',name='Send message',exact=True).click()
            assert result.value.ok,result.value.text()
            return result.value.json()['answer']

        try:
            for p in ('pds','sdc'):
                assert api.post(base+'/platforms/switch',data=dict(platform=p)).ok
                if p=='pds':
                    api.post(base+'/pds-moses-center/morning-review')
                page.goto(base+'/ui')
                if p=='pds':
                    ask('Add a new catalog part Q-830: Bronze roller')
                    panel.locator('summary').filter(has_text='Review part').last.click()
                    expect(panel.locator('[name=part_number]')).to_have_value('Q-830')
                    expect(panel.locator('[name=description]')).to_have_value('Bronze roller')
                    panel.locator('[name=price]').fill('25')
                    panel.locator('[name=supplier_rate]').fill('12')
                    panel.get_by_role('button',name='Save catalog part').click()
                    expect(panel).to_contain_text('Saved to the parts catalog')
                    assert 'Replace the full description' in ask('Change the description on part Q-830 to Brass roller')
                    def saved():
                        return api.get(base+'/data/parts?q=Q-830').json()['items'][0]['description']
                    assert saved()=='Bronze roller'
                    assert 'Stainless roller' in ask('Actually use Stainless roller instead')
                    assert saved()=='Bronze roller'
                    ask('yes')
                    assert saved()=='Stainless roller'
                else:
                    dlg=page.get_by_role('dialog',name='Review product change')
                    for prompt in ('Create product Q-830: Maple pivot door','Set product Q-830 description to Oak pivot door'):
                        ask(prompt)
                        panel.get_by_role('button',name='Review product change').last.click()
                        expect(dlg.get_by_role('button',name='Yes, save product')).to_be_visible()
                        dlg.get_by_role('button',name='Yes, save product').click()
                        expect(dlg).to_contain_text('Saved in SDC.')
                        dlg.get_by_role('button',name='Close').click()
                    records=api.get(base+'/workspaces/sdc/products').json()['items']
                    assert [r['description'] for r in records if r.get('sku')=='Q-830']==['Oak pivot door']
                assert not errors,errors
                print(p,'passed')
        except Exception:
            print(errors,panel.inner_text()[-750:])
            raise
        finally:
            browser.close()


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run(',SETTINGS+'\nuvicorn.run('),check)
