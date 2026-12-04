"""Drive the real launcher and composer with a synthetic browser speech result."""
from playwright.sync_api import sync_playwright
from browser_moses_office_662 import FIXTURE_SERVER, run_fixture


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        context = browser.new_context()
        context.add_init_script("""window.SpeechRecognition=class {
          processLocally=false; static async available(){return 'available'}
          start(){window.testRecognizer=this} abort(){}
        };window.sayTest=(text,final=true)=>window.testRecognizer.onresult({
          resultIndex:0,results:[{isFinal:final,0:{transcript:text}}]})""")
        for path, data in [('login',dict(username='officeqa',password='localtest-only-662')),('login-pin',dict(pin='8341'))]:
            assert context.request.post(base+'/auth/'+path,data=data).ok
        page=context.new_page()
        page.goto(base+'/ui')
        page.locator('#workspaceMosesBubble').click()
        toggle=page.get_by_role('switch',name='Hands-free Hey Moses')
        toggle.click()
        assert toggle.get_attribute('aria-checked')=='true'
        page.get_by_role('button',name='Close Moses',exact=True).click()
        page.get_by_role('button',name='All Jobs',exact=False).first.click()
        panel=page.locator('#workspaceMosesPanel')
        assert panel.is_hidden()
        page.evaluate("sayTest('Talking about the shop')")
        assert panel.is_hidden()
        page.evaluate("sayTest('Hey Moses', false)")
        assert panel.is_visible()
        page.evaluate("sayTest('Hey Moses, list the dispatch queue')")
        with page.expect_response(lambda r:r.url.endswith('/doorks-assistant/chat')) as sent:
            page.evaluate("sayTest('Moses send message')")
        assert 'Futuristics Machine' in sent.value.json()['answer']
        browser.close()


if __name__=='__main__':
    run_fixture(FIXTURE_SERVER,check)
