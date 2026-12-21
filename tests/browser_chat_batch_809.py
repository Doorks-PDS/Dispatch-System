"""Exercise the saved Moses chat to mixed board handoff. Local test data only."""
from playwright.sync_api import sync_playwright
from browser_billing_outbox_809 import SEED, SERVER, TEST_PASSWORD, TEST_PIN, run_fixture


def check(base,chrome,screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1280,'height':900})
        for path,data in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
            assert ctx.request.post(base+'/auth/'+path,data=data).ok
        ctx.request.post(base+'/pds-moses-center/morning-review')
        page=ctx.new_page()
        errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.set_default_timeout(10000)
        page.goto(base+'/ui')
        page.locator('#workspaceMosesBubble').click()
        page.locator('#mosesChatMessage').fill('What is ready to email?')
        with page.expect_response(lambda r:r.url.endswith('/doorks-assistant/chat')) as saved:
            page.get_by_role('button',name='Send message',exact=True).click()
        assert saved.value.ok,saved.value.text()
        result=saved.value.json()
        assert result['navigation'][0]['kind']=='mail',result
        assert '2 ready for email review' in result['answer'],result
        page.get_by_role('button',name='Review email batch',exact=True).click()
        board=page.locator('section.billing-board[data-moses-tab="mail"]')
        board.get_by_text('Batch approved',exact=False).first.wait_for()
        board.get_by_text('Batch missing',exact=False).first.wait_for()
        assert not ctx.request.get(base+'/local-sim').json()['sent']
        assert not errors,errors
        browser.close()
        print('Moses chat to mixed email batch passed with no sends.')


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run(',SEED+'\nuvicorn.run('),check)
