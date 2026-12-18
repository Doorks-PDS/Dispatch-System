"""Personal draft terms, admin billing settings and field-role isolation on a disposable server."""
import re

from playwright.sync_api import expect, sync_playwright

from browser_document_integrity_719 import TEST_PASSWORD, TEST_PIN, open_blank_document
from browser_moses_office_662 import run_fixture

SERVER = f"""
import sys, uvicorn
from main import app
s = app.state
for role, name in [('office_admin','Admin Sample'), ('office','Office Sample'),
                   ('lead','Lead Sample'), ('hybrid','Hybrid Sample'), ('tech','Tech Sample')]:
    s.users_store.create_user(username='terms'+role, name=name, role=role,
        active=True, email=role+'@example.test', password={TEST_PASSWORD!r}, pin={TEST_PIN!r})
for name, door, terms in [('Sample Storefront','Automatic Door','Due on Receipt'),
                          ('Sample Warehouse','Roll Up','')]:
    customer = s.crm_store.create_customer(dict(company_name=name, payment_terms=terms))
    job = s.calendar_store.create_job(dict(customer=name, customer_id=customer['id'],
        date='2026-12-18', address='1 Example Street', kind='dispatch'))
    s.calendar_store.add_completion_form(job['id'], dict(form_kind='completion', date='2026-12-18',
        time_in='09:00', time_out='10:00', door_type=door, technician_name='Lead Sample',
        tech_notes='Adjusted the door.', recommendations='Replace the damaged guide.', parts_used='None'))
    s.calendar_store.update_job(job['id'], dict(status='Complete/Quote'))
uvicorn.run(app, host='127.0.0.1', port=int(sys.argv[1]), log_level='warning')
"""


def check(base, chrome, screenshots):
    routing = base + '/pds-scheduling/paperwork/document-routing'
    personal = base + '/moses-action-center/pds/billing-board?personal=true&saved=true'
    errors = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])

        def login(role, width=390):
            ctx = browser.new_context(viewport=dict(width=width, height=900))
            api = ctx.request
            assert api.post(base + '/auth/login', data=dict(username='terms'+role, password=TEST_PASSWORD)).ok
            assert api.post(base + '/auth/login-pin', data=dict(pin=TEST_PIN)).ok
            page = ctx.new_page()
            page.set_default_timeout(14000)
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.on('dialog', lambda dialog: dialog.accept() if dialog.type == 'beforeunload' else dialog.dismiss())
            page.goto(base + '/ui')
            return page, api

        def button(host, name):
            return host.get_by_role('button', name=name, exact=True)

        admin, api = login('office_admin', 1366)
        settings = api.get(routing).json()
        ids = {staff['name']: staff['id'] for staff in settings['staff']}
        assert set(ids) == {'Admin Sample', 'Office Sample'}
        rules = dict(enabled=True, revision=settings['settings']['revision'], rotation=list(ids.values()),
                     invoice_owner=ids['Admin Sample'],
                     specialties={'Automatic Door': ids['Office Sample'], 'Roll Up': ids['Admin Sample']})
        assert api.put(routing, data=rules).ok
        assert api.post(routing+'/apply').ok
        assert api.get(base+'/pricing').json()['default_terms'] == 'Net 30'

        office, staff = login('office')
        assert staff.get(routing).status == 403
        assert staff.put(base+'/pricing', data=dict(default_terms='Net 90')).status == 403
        office.locator('#navMyAssignments').evaluate('b=>b.click()')
        toolbar = office.locator('.pds-draft-toolbar').filter(has_text='My Assigned Quotes')
        expect(toolbar.get_by_role('heading')).to_contain_text('(1)')
        draft = button(toolbar, 'Moses · Draft estimates')
        expect(draft).to_be_disabled()
        toolbar.get_by_role('switch', name='Select all').check()
        draft.click()
        confirm = office.get_by_role('dialog', name='Confirm estimate drafts')
        expect(confirm).to_contain_text('Sample Storefront')
        expect(confirm).not_to_contain_text('Sample Warehouse')
        button(confirm, 'Continue').click()
        panel = office.locator('#pdsMosesWorkQueue')
        item = panel.locator('article').filter(has_text='Sample Storefront')
        expect(item).to_be_visible()
        expect(panel.locator('article').filter(has_text='Sample Warehouse')).to_have_count(0)
        button(item, 'Open estimate').click()
        expect(office.locator('#doc_terms')).to_have_value('Due on Receipt')
        drawer = office.locator('.drawer').last
        button(drawer, 'Save board draft').click()
        expect(drawer).not_to_be_visible()
        rows = staff.get(personal).json()['rows']
        assert [r['customer'] for r in rows] == ['Sample Storefront']

        def open_hub():
            admin.goto(base+'/ui')
            admin.locator('#navEstimateInvoice').evaluate('b=>b.click()')

        def new_invoice(terms):
            open_hub()
            open_blank_document(admin, 'invoice')
            admin.locator('#doc_customer').fill('Sample Warehouse')
            expect(admin.locator('#doc_terms')).to_have_value(terms)
            admin.locator('#doc_customer').fill('Sample Storefront')
            expect(admin.locator('#doc_terms')).to_have_value('Due on Receipt')

        new_invoice('Net 30')
        open_hub()
        admin.locator('#pdsBusinessCards').get_by_text('Billing settings', exact=True).click()
        expect(admin.locator('#ps_default_terms')).to_have_value('Net 30')
        admin.locator('#ps_default_terms').select_option(label='Net 15')
        button(admin, 'Save Billing Settings').click()
        expect(admin.locator('#ps_status')).to_have_text('Billing settings saved.')
        assert api.get(base+'/pricing').json()['default_terms'] == 'Net 15'
        new_invoice('Net 15')

        for role in ('lead', 'hybrid', 'tech'):
            page, field = login(role)
            assert field.get(routing).status == 403
            assert field.post(routing+'/apply').status == 403
            assert field.get(personal).status == 403
            assert field.get(base+'/pricing').json() == {}
            assert field.put(base+'/pricing', data=dict(default_terms='Net 90')).status == 403
            for kind in ('estimate', 'invoice'):
                assert field.post(base+'/documents/'+kind, data=dict(customer='Sample Warehouse')).status == 403
            page.locator('#navMyAssignments').evaluate('b=>b.click()')
            expect(page.get_by_role('heading', name=re.compile('To-Do List')).first).to_be_visible()
            expect(page.locator('.pds-draft-toolbar')).to_have_count(0)
            expect(button(page, 'My Draft Board')).not_to_be_visible()
            page.context.close()
        assert not errors, errors
        browser.close()
    print('Office assignment, personal board, saved and fallback terms, and all three field roles passed.')


if __name__ == '__main__':
    run_fixture(SERVER, check)
