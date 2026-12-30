"""Compare Dispatch and the Draft Board on an isolated server with disposable records."""
import re

from playwright.sync_api import expect, sync_playwright

from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


SEED = """
for name in ('Quoted Entry', 'Unquoted Visit'):
    customer = s.crm_store.create_customer(dict(company_name=name, payment_terms='Net 30'))
    job = s.calendar_store.create_job(dict(customer=name, kind='dispatch', date='2026-12-08', address='24 Example Lane'))
    s.calendar_store.update_job(job['id'], dict(status='Complete', customer_id=customer['id']))
    s.calendar_store.add_completion_form(job['id'], dict(
        form_kind='completion', date='2026-12-08', technician_name='Fixture Tech', door_type='Storefront',
        time_in='08:00', time_out='09:00', parts_used='None', tech_notes='Adjusted the main closer and tested the door.'))
"""


def check(base, chrome, _):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        ctx = browser.new_context(viewport={'width': 1380, 'height': 920}, timezone_id='America/Los_Angeles')
        api = ctx.request

        def post(path, data):
            response = api.post(base + path, data=data)
            assert response.ok, response.text()
            return response.json()

        post('/auth/login', dict(username='documentqa', password=TEST_PASSWORD))
        post('/auth/login-pin', dict(pin=TEST_PIN))
        jobs = {j['customer']: j for j in api.get(base + '/calendar/jobs').json()['jobs']}
        job = jobs['Quoted Entry']
        linked = dict(job_id=job['id'], job_number=job['job_number'], customer=job['customer'], customer_id=job['customer_id'])
        alternate = post('/documents/estimate', dict(**linked, work='Replace the hinge.',
                         items=[dict(code='H-02', kind='part', qty=1, rate=12)]))['doc']
        quote = post('/documents/estimate', dict(
            **linked, work='Proposal Includes - Rear entry\nReplace the guide.', po_number='SITE-812', terms='Net 45',
            ship_to='35 Example Street', tax_rate=8.25, items=[
                dict(code='G-42', kind='part', description='Door guide', qty=2, rate=35, taxable=True),
                dict(code='LABOR', kind='labor', description='Install guide', qty=1.5, rate=185, taxable=False),
            ]))['doc']
        approval = api.put(base + '/document-approvals/estimate:' + quote['number'], data=dict(
            approved=True, filename=quote['filename'], estimate_number=quote['number']))
        assert approval.ok, approval.text()
        next_number = api.get(base + '/documents/next-number/invoice').json()['number']
        board = '/moses-action-center/pds/billing-board'

        def packet(name):
            rows = api.get(base + board).json()['rows']
            row = next(r for r in rows if r['kind'] == 'invoice' and r['customer'] == name)
            assert not row['number']
            return post(board + '/invoice/' + row['job_id'] + '/prepare', dict(revision=row['revision']))

        original = packet(job['customer'])
        unquoted = packet('Unquoted Visit')
        page = ctx.new_page()
        page.set_default_timeout(10000)
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.on('dialog', lambda d: d.accept() if d.type == 'beforeunload' or
                d.message.startswith('Use the completed work and prices from ') else (errors.append(d.message), d.dismiss()))
        tax_path = '**/addresses/pds/service-tax'
        page.route(tax_path, lambda route: route.fulfill(json=dict(message='Choose a local test rate.')))
        choice = page.get_by_role('dialog', name='Invoice from an estimate?')
        work = page.locator('#doc_work')
        queue = page.locator('#pdsMosesWorkQueue')

        def button(parent, label):
            return parent.get_by_role('button', name=label, exact=True)

        def open_draft(name):
            page.goto(base + '/ui')
            page.locator('#navJobFlow').evaluate('b => b.click()')
            shortcuts = page.get_by_role('navigation', name='Moses office shortcuts')
            button(shortcuts, 'Draft Board').click()
            button(queue, 'Invoices').click()
            card = queue.locator('article.billing-board-ticket').filter(has_text=name)
            button(card, 'Open invoice').click()
            expect(work).to_be_visible()
            expect(page.locator('#doc_type')).to_have_value('invoice')

        def assert_lines(items):
            rows = page.locator('#doc_items tr')
            expect(rows).to_have_count(len(items))
            for index, item in enumerate(items):
                row = rows.nth(index)
                expect(row.locator('[data-k=code]')).to_have_value(item['code'])
                for key in ('qty', 'rate'):
                    assert float(row.locator('[data-k=' + key + ']').input_value()) == float(item[key])

        def assert_quoted():
            expect(work).to_have_value(re.compile(r'Invoice Includes -.*Replaced the guide', re.S))
            assert_lines(quote['items'])
            expect(page.locator('#doc_po')).to_have_value('SITE-812')
            expect(page.locator('#doc_terms')).to_have_value('Net 45')
            expect(page.locator('#doc_ship')).to_have_value('35 Example Street')
            expect(page.locator('#doc_tax')).to_have_text('$5.78')

        # Dispatch defines the expected prompt and completed-work wording.
        page.goto(base + '/ui')
        page.locator('#navAllJobs').click()
        page.locator('.jobrow').filter(has_text=job['customer']).first.click()
        button(page.locator('.drawer').last, 'Invoice').click()
        expect(choice).to_contain_text(quote['number'])
        expect(choice).to_contain_text('Approved')
        expect(choice).not_to_contain_text(alternate['number'])
        offers = choice.locator('.pds-source-option').all_inner_texts()
        choice.get_by_label('Use the estimate wording').check()
        choice.get_by_role('button', name=quote['number']).click()
        expect(choice).to_have_count(0)
        assert_quoted()
        dispatch_scope = work.input_value()

        for action in ('Cancel', 'No, start blank'):
            open_draft(job['customer'])
            expect(choice).to_be_visible()
            assert choice.locator('.pds-source-option').all_inner_texts() == offers
            button(choice, action).click()
            expect(choice).to_have_count(0)
            if action == 'No, start blank':
                expect(work).to_have_value('')
                expect(page.locator('#doc_items [data-k=code]')).to_have_value('')
            else:
                expect(work).to_have_value(original['editor']['work'])
                assert_lines(original['editor']['items'])
            assert packet(job['customer']) == original

        # A draft with no linked quote opens normally. If a quote appears later,
        # keeping the existing charges should survive Save draft on editor exit.
        second = jobs['Unquoted Visit']
        open_draft(second['customer'])
        expect(work).to_have_value(unquoted['editor']['work'])
        assert_lines(unquoted['editor']['items'])
        expect(choice).to_have_count(0)
        late = post('/documents/estimate', dict(
            job_id=second['id'], job_number=second['job_number'], customer=second['customer'],
            work='Replace the hinge.', items=[dict(code='ALT', kind='part', qty=1, rate=28)]))['doc']
        open_draft(second['customer'])
        expect(choice).to_contain_text(late['number'])
        expect(choice).not_to_contain_text(quote['number'])
        button(choice, 'Keep current draft').click()
        expect(work).to_have_value(unquoted['editor']['work'])
        assert_lines(unquoted['editor']['items'])
        revised = work.input_value().replace('Adjusted the main closer', 'Adjusted and verified the main closer')
        assert revised != work.input_value()
        work.fill(revised)
        page.locator('#doc_cancel').click()
        button(page.locator('.pds-exit-dialog'), 'Save draft').click()
        expect(work).to_be_hidden()
        kept = packet(second['customer'])
        assert kept.get('independent_version') and kept['editor']['work'] == revised
        assert not kept['editor'].get('source_estimate_number')
        open_draft(second['customer'])
        expect(work).to_have_value(revised)
        assert_lines(unquoted['editor']['items'])
        expect(choice).to_have_count(0)

        open_draft(job['customer'])
        page.set_viewport_size({'width': 390, 'height': 860})
        expect(choice).to_be_visible()
        assert choice.evaluate('d => d.scrollWidth <= d.clientWidth + 1')
        choice.get_by_label('Use the estimate wording').check()
        choice.get_by_role('button', name=quote['number']).click()
        expect(choice).to_have_count(0)
        assert_quoted()
        expect(work).to_have_value(dispatch_scope)
        assert packet(job['customer']) == original
        page.set_viewport_size({'width': 1380, 'height': 920})
        button(page, 'Save board draft').click()
        expect(work).to_be_hidden()
        saved = packet(job['customer'])['editor']
        assert saved['source_estimate_number'] == quote['number']
        assert saved['tax_rate'] == 8.25 and saved['terms'] == 'Net 45'
        assert saved['work'] == dispatch_scope

        open_draft(job['customer'])
        assert_quoted()
        expect(choice).to_have_count(0)
        # A second estimate with no PO or billing address must not inherit the first one's.
        page.locator('summary').filter(has_text='Estimate lines · ' + quote['number']).click()
        page.get_by_label('Saved estimate to use for this invoice').select_option(alternate['filename'])
        button(page, 'Use estimate lines').click()
        expect(page.locator('#doc_po')).not_to_have_value('SITE-812')
        expect(page.locator('#doc_ship')).not_to_have_value('35 Example Street')
        assert_lines(alternate['items'])
        assert packet(job['customer'])['editor'] == saved
        # Simulate a slow jobsite tax lookup that returns after the quote was applied.
        delayed = []
        page.route(tax_path, lambda route: delayed.append(route))
        with page.expect_request(tax_path):
            page.locator('#doc_address').fill('36 Example Street')
        page.get_by_label('Saved estimate to use for this invoice').select_option(quote['filename'])
        button(page, 'Use estimate lines').click()
        assert_quoted()
        with page.expect_response(tax_path):
            delayed.pop().fulfill(json=dict(percent=10, jurisdiction='Test', address='36 Example Street'))
        page.wait_for_load_state('networkidle')
        assert_quoted()
        assert api.get(base + '/documents?type=invoice').json()['items'] == []
        assert api.get(base + '/documents/next-number/invoice').json()['number'] == next_number
        assert not errors, errors
        browser.close()
        print('Draft Board matched Dispatch, preserved canceled drafts, and saved quoted lines without issuing an invoice.')


if __name__ == '__main__':
    run_fixture(SERVER.replace('uvicorn.run(', SEED + '\nuvicorn.run('), check)
