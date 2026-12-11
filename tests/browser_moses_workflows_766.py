"""Exercise the phone scroll boundary, then approve and review a prepared estimate on a local server."""
import re
from playwright.sync_api import sync_playwright, expect
from browser_document_integrity_719 import SERVER, CENTER_PIN, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


def swipe(cdp,x,start,end):
    for i in range(7):
        cdp.send('Input.dispatchTouchEvent',{'type':'touchStart' if i==0 else 'touchMove',
            'touchPoints':[{'x':x,'y':start+(end-start)*i/6}]})
    cdp.send('Input.dispatchTouchEvent',{'type':'touchEnd','touchPoints':[]})


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':390,'height':730},is_mobile=True,has_touch=True)
        api=ctx.request
        assert api.post(base+'/auth/login',data={'username':'documentqa','password':TEST_PASSWORD}).ok
        assert api.post(base+'/auth/login-pin',data={'pin':TEST_PIN}).ok
        assert api.post(base+'/pds-moses-center/unlock',data={'pin':CENTER_PIN}).ok
        p=ctx.new_page()
        p.set_default_timeout(8000)
        p.goto(base+'/ui')
        p.locator('#pdsMenuToggle').click()
        menu=p.locator('#pdsSidebar')
        cdp=ctx.new_cdp_session(p)
        base_y=p.evaluate('window.scrollY')
        locked_top=p.locator('.topbar').bounding_box()['y']
        assert abs(locked_top)<1
        assert p.locator('.workspace').first.evaluate('e=>e.inert')
        swipe(cdp,125,590,220)
        p.wait_for_function("document.querySelector('#pdsSidebar').scrollTop>0")
        menu.evaluate('m=>m.scrollTop=m.scrollHeight')
        swipe(cdp,125,590,200)
        swipe(cdp,375,590,200)
        p.wait_for_timeout(350)
        assert p.evaluate('window.scrollY')==base_y
        assert p.evaluate("document.elementFromPoint(375,340).id==='pdsMenuShade'")
        for control in ('#pdsMenuToggle','#headerCalendarBtn'):
            assert p.locator(control).bounding_box()['y']<70
        p.locator('#pdsMenuShade').tap(position={'x':375,'y':215})
        expect(p.locator('#pdsMenuToggle')).to_have_attribute('aria-expanded','false')
        p.evaluate('window.scrollTo(0,220)')
        original=p.evaluate('window.scrollY')
        assert original>0
        # The keyboard shortcut/control can open the menu on an already-scrolled view.
        p.locator('#pdsMenuToggle').evaluate('e=>e.click()')
        assert abs(p.locator('.topbar').bounding_box()['y'])<1
        p.keyboard.press('Escape')
        assert p.evaluate('window.scrollY')==original
        assert not p.locator('.workspace').first.evaluate('e=>e.inert')
        print('Touch scroll, menu boundary, backdrop, header hit targets and scroll restoration passed.',flush=True)

        item={'lane':'Reception','sender':'Office <field@example.test>','subject':'FW: Quote request',
              'body':'From: Site Manager <manager@example.test>\nCustomer: Example Properties\nJobsite: 12 Example Way\nRequested work: Replace the rear fire exit brush sweep.'}
        assert api.post(base+'/pds-moses-center/cases',data=item).ok
        p.set_viewport_size({'width':1280,'height':850})
        p.locator('#navReceptionist').click()
        p.get_by_role('button',name='Approve to Estimates').click()
        p.locator('.moses-queue-tile[data-queue="Office"]').click()
        p.get_by_role('button',name='Open prepared estimate',exact=True).click()
        body=p.locator('#doc_work')
        expect(body).to_have_value(re.compile('Proposal Includes -.*brush sweep',re.S|re.I))
        row=api.get(base+'/pds-moses-center/cases').json()['items'][0]
        assert body.input_value()==row['prepared_estimate']['proposal'] and not row['reply_id']
        assert not api.get(base+'/documents',params={'type':'estimate'}).json()['items'] or not any(
            str(doc.get('save_key','')).startswith(row['id']) for doc in api.get(base+'/documents',params={'type':'estimate'}).json()['items'])
        print('Inquiries → Office → prepared estimate opened in the real builder with the stored PDS proposal.',flush=True)
        p.reload()
        p.locator('#workspaceMosesBubble').click()
        def say(message):
            p.locator('#mosesChatMessage').fill(message)
            with p.expect_response(lambda r:'/doorks-assistant/chat' in r.url) as response:
                p.locator('#workspaceMosesPanel').get_by_role('button',name='Send message',exact=True).click()
            assert response.value.ok
            return response.value.json()
        found=say('Search Moses Center for Quote request')
        assert any(n.get('case_id')==row['id'] for n in found.get('navigation',[])),found
        draft=say("What's ready for this inquiry?")
        assert row['prepared_estimate']['proposal'] in draft['answer'] and draft['read_only']
        print('Office chat found the routed inquiry and returned the same proposal shown in the builder.',flush=True)
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER,check)
