"""Type into the chat launcher and check the editor Moses actually opens."""
import re
from playwright.sync_api import sync_playwright, expect
from browser_moses_office_662 import FIXTURE_SERVER, run_fixture


def check(base,chrome,screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':800,'height':1080})
        for path,data in [('login',dict(username='officeqa',password='localtest-only-662')),('login-pin',dict(pin='8341'))]:
            assert ctx.request.post(base+'/auth/'+path,data=data).ok
        p=ctx.new_page()
        p.set_default_navigation_timeout(60000)
        expect.set_options(timeout=20000)
        def turn(text):
            panel=p.locator('#workspaceMosesPanel')
            panel.locator('#mosesChatMessage').fill(text)
            with p.expect_response(lambda r:r.url.endswith('/doorks-assistant/chat')) as response:
                panel.get_by_role('button',name='Send message',exact=True).click()
            result=response.value.json()
            print(text,'→',result['answer'],flush=True)
            return result
        for kind,scope in [('estimate','Replace the side door closer.'),('invoice','We adjusted the main entry door.')]:
            p.goto(base+'/ui');p.locator('#workspaceMosesBubble').click()
            assert 'customer' in turn('Could you start an '+kind+' for me?')['answer'].lower()
            assert 'work' in turn('Alexandria Properties')['answer'].lower()
            assert turn(scope)['standalone_'+kind]['customer']=='Alexandria Properties'
            p.locator('#workspaceMosesPanel').get_by_role('button',name='Open '+kind,exact=True).last.click()
            expect(p.locator('#doc_customer')).to_have_value('Alexandria Properties')
            # The editor fills the customer first, then requests the formatted description.
            heading = 'Proposal Includes -' if kind=='estimate' else 'Invoice Includes -'
            body = 'replace the side door closer' if kind=='estimate' else 'adjusted the main entry door'
            expect(p.locator('#doc_work')).to_have_value(re.compile(
                '^' + re.escape(heading) + r'.*(?i:' + re.escape(body) + ')', re.S))
            assert p.locator('#doc_type').input_value()==kind
        p.goto(base+'/ui');p.locator('#workspaceMosesBubble').click()
        assert 'supplier' in turn('Make me a PO for three bronze hinges.')['answer'].lower()
        assert turn('Coastal Supply')['navigation'][0]['target']=='purchase_editor'
        p.get_by_role('button',name='Review purchase order').last.click()
        expect(p.locator('#upoLines')).to_be_visible()
        assert p.locator('#upoLines input').evaluate_all("els=>els.some(e=>e.value==='bronze hinges')")
        p.locator('#upoLines [data-key="rate"]').fill('12.50')
        p.locator('#upoTax').fill('0')
        p.locator('#upoShipping').fill('0')
        p.get_by_text('Shipping & tracking',exact=True).click()
        p.locator('#upoForm [name="ship_to"]').fill('Warehouse pickup')
        p.locator('#upoSave').click()
        expect(p.locator('.drawer').last).to_contain_text('Connect QuickBooks Desktop to continue')
        print('Saving the PO opened the office-admin handoff and reported the missing Desktop connection.')
        browser.close()


if __name__=='__main__':
    seed="""
from pathlib import Path
import json
folder=Path(s.data_dir)/'pds_suppliers'
folder.mkdir(exist_ok=True)
(folder/'records.json').write_text(json.dumps([{'id':'coastal','name':'Coastal Supply'}]))
"""
    run_fixture(FIXTURE_SERVER.replace('uvicorn.run',seed+'\nuvicorn.run'),check)
