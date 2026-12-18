"""A private SDC Atlas quote should open in the existing editor for final review."""
from browser_atlas_workspace_711 import EXTRA, SERVER, run_fixture
from playwright.sync_api import sync_playwright, expect


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        for width in (1220,390):
            ctx=browser.new_context(viewport={'width':width,'height':860})
            for path,data in [('/auth/login',{'username':'officeqa','password':'localtest-only-662'}),
                              ('/auth/login-pin',{'pin':'8341'}),('/platforms/switch',{'platform':'sdc'})]:
                assert ctx.request.post(base+path,data=data).ok
            page=ctx.new_page()
            page.set_default_timeout(7000)
            errors=[]
            page.on('pageerror',lambda err:errors.append(str(err)))
            page.goto(base+'/ui')
            page.get_by_role('button',name='Open Atlas assistant').click()
            panel=page.locator('#workspaceMosesPanel')
            def chat(text):
                panel.locator('#mosesChatMessage').fill(text)
                with page.expect_response(lambda r:r.url.endswith('/doorks-assistant/chat')) as response:
                    panel.get_by_role('button',name='Send message',exact=True).click()
                assert response.value.ok,response.value.text()
                assert response.value.json()['navigation'][0]['target']=='sdc_door_draft'
            chat('Prepare a quote for Cedar Fixture, two custom cane doors, 32 x 80, no email yet.')
            chat('Use the first one.')
            chat('Make it three doors, $850 each.')
            button=panel.get_by_role('button',name='Edit SDC estimate')
            expect(button).to_have_count(1)
            button.click()
            form=page.locator('#wedForm')
            expect(form).to_be_visible()
            expect(form.locator('[name="customer"]')).to_have_value('Cedar Fixture')
            expect(form.locator('[data-k="quantity"]')).to_have_value('3')
            expect(form.locator('[data-k="rate"]')).to_have_value('850')
            expect(form.locator('[data-k="item"]')).to_have_value('CF01')
            expect(form.locator('[name="status"]')).to_have_value('Draft')
            expect(form.locator('[name="document_number"]')).to_have_value('')
            expect(form.locator('[name="tax_rate"]')).to_have_value('')
            assert len(ctx.request.get(base+'/workspaces/sdc/estimates_invoices').json()['items'])==2
            assert not errors,errors
            print('PASS Atlas editable door quote',width)
            ctx.close()
        browser.close()


if __name__=='__main__':run_fixture(SERVER.replace('uvicorn.run(',EXTRA+'\nuvicorn.run('),check)
