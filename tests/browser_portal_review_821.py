"""Check the editor and upload handoff with a disposable company and no provider."""
from browser_customer_portal_706 import (
    PASSWORD, PIN, SERVER, SETUP, STAFF, open_blank_document, run_fixture,
)
from playwright.sync_api import expect, sync_playwright

COMPANY = """
from app.services import moses_email_transport as mail
def blocked(*a, **kw):
    raise AssertionError('Review must never send')
mail.send_resend_attachment = blocked
customer = s.crm_store.create_customer(dict(company_name='Irvine Company', email='main@example.test'))
s.crm_store.create_contact(dict(customer_id=customer['id'],name='Buyer',email='buyer@example.test'))
"""


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        ctx = browser.new_context(accept_downloads=True)
        assert ctx.request.post(base+'/auth/login', data={'username':'portalqa','password':PASSWORD}).ok
        assert ctx.request.post(base+'/auth/login-pin', data={'pin':PIN}).ok
        page = ctx.new_page()
        errors, downloads, writes = [], [], []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.on('dialog', lambda d: d.accept())
        page.on('download', lambda d: downloads.append(d.suggested_filename))
        page.on('request', lambda r: writes.append(r.url) if r.method == 'POST' else None)
        for index in range(4):
            page.goto(base+'/ui')
            page.get_by_role('button',name='Business Hub').first.click()
            open_blank_document(page, 'invoice')
            page.locator('#doc_customer').fill('Irvine Company')
            primary = page.locator('#doc_save_email')
            expect(primary).to_have_text('Save & Upload')
            page.locator('#doc_po').fill(f'ABC-{index}')
            page.locator('#doc_work').fill('Adjusted the closer on the entry door.')
            page.locator('#doc_completed_by').select_option(label='Office Tester')
            page.locator('#doc_tax_rate_select').select_option('7.75')
            page.locator('#doc_terms').select_option('Net 30')
            page.locator('#part_lookup').fill('TEST668')
            page.get_by_role('option',name='TEST668').click()
            if index < 2:
                expect(page.get_by_role('button', name='Save & request PO update', exact=True)).to_have_count(0)
                expect(page.get_by_role('button', name='Save & email copy', exact=True)).to_have_count(0)
                page.get_by_role('button', name='Save & email', exact=True).click()
            else:
                with page.expect_download():
                    primary.click()
                upload = page.get_by_role('dialog', name='Invoice ready to upload')
                if index == 3:
                    # Changing the account preference after opening the handoff
                    # must not turn the copy into a fresh billing delivery.
                    delivery = base + '/crm/document-delivery'
                    customer = next(c for c in ctx.request.get(delivery).json()['items']
                                    if c['name'] == 'Irvine Company')
                    assert ctx.request.patch(delivery + '/' + customer['id'], data=dict(invoice=False)).ok
                expect(upload.get_by_role('button', name='Email for PO update', exact=True)).to_have_count(0)
                expect(upload.get_by_role('button', name='Email copy', exact=True)).to_have_count(0)
                upload.get_by_role('button', name='Email', exact=True).click()
                expect(upload).to_have_count(0)
            review = page.get_by_role('dialog', name='Review PDS document email')
            body = review.get_by_role('textbox', name='Email message', exact=True)
            expect(body).to_be_visible()
            purpose = review.get_by_role('combobox', name='Email purpose')
            expect(purpose).to_have_value('invoice_copy')
            if index % 2 == 0:
                purpose.select_option('po_update')
                expect(review).to_contain_text('Please update the purchase order')
            expect(review).to_contain_text('PO #ABC-'+str(index))
            assert ('Please update the purchase order' if index%2==0 else 'for your records') in body.input_value()
            expect(review.get_by_role('button', name='Send email', exact=True)).to_be_enabled()
            review.get_by_label('Saved customer contacts').select_option('buyer@example.test')
            review.get_by_role('button', name='Use as To').click()
            expect(review.get_by_placeholder('ap@customer.com; manager@customer.com')).to_have_value('buyer@example.test')
            review.get_by_role('button',name='Close',exact=True).click()
            expect(review).to_have_count(0)
            assert len(ctx.pages) == 1 and len(downloads)==max(0,index-1)
            assert not errors and not [w for w in writes if w.endswith(('/upload-status','/proposal','/decision','/billing-email'))]
        print('Both editor and handoff paths, customer contact selection and cancel passed.')
        ctx.close()
        browser.close()


if __name__ == '__main__':
    run_fixture(SERVER.replace('uvicorn.run',SETUP+COMPANY+STAFF+'\nuvicorn.run'), check)
