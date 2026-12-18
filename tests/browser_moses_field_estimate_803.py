"""Exercise a dictated estimate in the real PDS chat and editor without saving or sending."""
from browser_moses_office_662 import FIXTURE_SERVER, run_fixture
from playwright.sync_api import sync_playwright, expect


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        context = browser.new_context(viewport={'width':820,'height':1080})
        for route, data in [('login',dict(username='officeqa',password='localtest-only-662')),
                            ('login-pin',dict(pin='8341'))]:
            assert context.request.post(base+'/auth/'+route, data=data).ok
        page = context.new_page()
        page.set_default_timeout(12000)
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.goto(base+'/ui')
        page.locator('#workspaceMosesBubble').click()
        panel = page.locator('#workspaceMosesPanel')

        def turn(text):
            panel.locator('#mosesChatMessage').fill(text)
            with page.expect_response(lambda r:r.url.endswith('/doorks-assistant/chat')) as response:
                panel.get_by_role('button',name='Send message',exact=True).click()
            return response.value.json()

        result = turn("Hey, I need you to create an estimate. I'm out in the field. The customer's name is "
                      "Ocean Center, with this address, 25 Spring St, Vista, CA 92084. I don't have the email yet. "
                      "We need to furnish and install one new passage lock set. Should take me about an hour and a half. "
                      "Might have to drill it out.")
        assert result['standalone_estimate']['labor_hours'] == 1.5, result
        with page.expect_response(lambda r:r.url.endswith('/doorks-assistant/chat')) as response:
            panel.get_by_role('button',name='Use FR-22',exact=True).click()
        assert response.value.json()['estimate_review']['parts'][0]['chosen']
        turn('The email is frontdesk@example.test')
        panel.get_by_role('button',name='Open estimate',exact=True).last.click()
        expect(page.locator('#doc_customer')).to_have_value('Ocean Center')
        expect(page.locator('#doc_address')).to_have_value('25 Spring St, Vista, CA 92084')
        scope = page.locator('#doc_work')
        expect(scope).to_be_editable()
        proposal = scope.input_value().lower()
        assert 'passage lock' in proposal and 'drill' not in proposal and 'example.test' not in proposal
        page.get_by_text('Office notes · excluded from PDF',exact=True).click()
        expect(page.get_by_text('Confirm before adding to scope · Might have to drill it out')).to_be_visible()
        expect(page.get_by_text('Email for review · frontdesk@example.test',exact=True)).to_be_visible()
        expect(page.locator('#doc_items tr')).to_have_count(4)
        inputs = page.locator('#doc_items input, #doc_items textarea').evaluate_all('els=>els.map(el=>el.value)')
        assert 'FR-22' in inputs and '1.5' in inputs, inputs
        assert not errors, errors
        browser.close()


if __name__ == '__main__':
    seed = """
import json
from pathlib import Path
(Path(s.data_dir)/'parts_catalog.json').write_text(json.dumps({"items":[dict(id='l1',part_number='FR-22',description='Grade 1 passage lockset',price='92.00',item_type='part')]}))
"""
    run_fixture(FIXTURE_SERVER.replace('uvicorn.run',seed+'\nuvicorn.run'),check)
