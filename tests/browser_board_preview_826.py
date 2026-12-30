"""Check collapsed scopes and delivery holds in a local office session."""
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        ctx = browser.new_context(viewport={'width': 1360, 'height': 940})
        assert ctx.request.post(base+'/auth/login', data=dict(username='documentqa', password=TEST_PASSWORD)).ok
        assert ctx.request.post(base+'/auth/login-pin', data=dict(pin=TEST_PIN)).ok
        page = ctx.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('popup', lambda popup: errors.append('Unexpected new tab'))
        page.goto(base+'/ui')
        page.locator('#workspaceMosesBubble').wait_for()
        page.evaluate("document.addEventListener('pds-billing-board-open',()=>window.openedCard=true)")
        long = 'North entry storefront doors\n\n' + '\n'.join('Door '+str(i)+' — '+('Adjust the strike and check door alignment.' if i%2 else
                           'Replace the hydraulic closer and verify closing speed.') for i in range(1, 34))
        sample = dict(number='', address='12 Sample Lane', draft=True, issues=[], bucket='Draft ready',
                      parts=[dict(description='Labor', qty=1, rate=175)], quick_edit=True)
        rows = []
        for kind in ('estimate', 'invoice'):
            rows.extend([dict(sample, customer='North entry', kind=kind, job_id='one', scope=long),
                         dict(sample, customer='Side entry', kind=kind, job_id='two', scope='Adjust strike.'),
                         dict(sample, customer='Unconfirmed '+kind, kind=kind, number='SAMPLE-'+kind, delivery_hold=True,
                              bucket='Check delivery', delivery_lane='Check delivery', draft=False,
                              issues=['Email outcome unconfirmed.'])])
        other = [dict(kind='estimate', origin='plan', customer='Saved scope', title=long)]
        page.route('**/moses-action-center/pds/billing-board?*', lambda r: r.fulfill(
            json=dict(rows=rows, other_drafts=other, can_prepare=True)))
        page.evaluate("document.dispatchEvent(new CustomEvent('pds-open-draft-library',{detail:{kind:'estimate'}}))")
        queue = page.locator('#pdsMosesWorkQueue')
        board = queue.locator('.billing-board')
        def tab(label):
            queue.locator('.pds-draft-toolbar').get_by_role('button',name=label,exact=True).click()

        def exercise(ticket, label):
            box = ticket.locator('.billing-scope-preview')
            scope = box.locator('p')
            toggle = box.get_by_role('button')
            expect(toggle).to_have_text('Show more')
            expect(toggle).to_be_visible()
            expect(toggle).to_have_attribute('aria-controls', scope.get_attribute('id'))
            expect(toggle).to_have_attribute('aria-expanded', 'false')
            assert scope.text_content() == long.replace('\n\n','\n')
            assert scope.evaluate('p=>p.clientHeight<=3*parseFloat(getComputedStyle(p).lineHeight)+1 && p.scrollHeight>p.clientHeight')
            assert ticket.evaluate('e=>e.scrollWidth<=e.clientWidth+2')
            if screenshots:
                ticket.screenshot(path=screenshots/(label+'.png'))
            height = ticket.bounding_box()['height']
            toggle.click()
            expect(toggle).to_have_text('Show less')
            expect(toggle).to_have_attribute('aria-expanded', 'true')
            assert scope.evaluate('p=>p.scrollHeight<=p.clientHeight+1')
            assert scope.text_content() == long
            toggle.click()
            expect(toggle).to_have_attribute('aria-expanded', 'false')
            assert abs(ticket.bounding_box()['height'] - height)<2
            assert not page.evaluate('Boolean(window.openedCard)')

        for kind, count in [('Estimates',3), ('Invoices',3)]:
            if kind=='Invoices':
                tab(kind)
            expect(board.locator('.moses-center-toolbar strong').first).to_have_text(f'{kind} ({count})')
            expect(board.get_by_text('Check delivery', exact=False)).to_have_count(int(kind=='Invoices'))
            expect(board.get_by_text('Unconfirmed estimate', exact=True)).to_have_count(0)
            expect(board.locator('article').filter(has_text='Side entry').locator('.billing-scope-toggle')).to_be_hidden()
            first = board.locator('article').filter(has_text='North entry')
            exercise(first, kind)
            page.set_viewport_size({'width':390,'height':844})
            exercise(first, kind+'-mobile')
            if kind=='Estimates':
                exercise(queue.locator('article').filter(has_text='Saved scope'), 'other')
            page.set_viewport_size({'width':1360,'height':940})
        tab('Estimates')
        tab('Choose jobs to draft')
        expect(board.get_by_text('Check delivery', exact=False)).to_have_count(0)
        expect(board.locator('article.billing-board-ticket')).to_have_count(2)
        tab('View saved drafts')
        tab('Email batch')
        expect(board.get_by_text('Check delivery (2)',exact=True)).to_be_visible()
        for kind in ('estimate','invoice'):
            held = board.locator('article').filter(has_text='Unconfirmed '+kind)
            expect(held.get_by_role('button')).to_have_text('Review delivery history')
            expect(held.get_by_role('checkbox')).to_have_count(0)
        board.get_by_label('Find batch documents').fill('Door 33')
        expect(board.locator('article:visible')).to_have_count(2)
        assert not errors, errors
        print('Desktop and mobile scope previews, office saves, search and protected holds passed.')
        browser.close()


if __name__ == '__main__':
    run_fixture(SERVER, check)
