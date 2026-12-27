"""Check job scope on field accounts and intact office actions on an isolated server."""
import json
import re
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from browser_moses_office_662 import FIXTURE_SERVER, run_fixture
from browser_moses_roles_695 import ROLES, SEED


def login(ctx, base, role):
    for route, payload in (('login', dict(username='qa'+role, password='localtest-only-662')),
                           ('login-pin', dict(pin='8341'))):
        assert ctx.request.post(base + '/auth/' + route, data=payload).ok


def seed(api, base):
    def post(path, payload):
        res = api.post(base + path, data=payload)
        assert res.ok, (path, res.text())
        return res.json()
    job = post('/calendar/jobs', dict(kind='dispatch', date='2026-12-08', customer='Job Scope Fixture',
                                      address='52 Example Road', description='Rear entrance service'))['job']
    assert api.put(base + '/calendar/jobs/' + job['id'], data=dict(status='Complete')).ok
    supplier = post('/pds-purchase-orders/suppliers', {'data': {'name': 'Fixture Supply'}})['item']
    post('/data/parts', dict(part_number='AX-797', description='Fixture closer', price=587.25,
                             supplier=supplier['name'], supplier_id=supplier['id'], supplier_rate=413.42))
    refs = dict(job_id=job['id'], customer=job['customer'])
    docs = []
    for kind, text, qty in [('estimate', 'Replace the guide.', 2), ('invoice', 'Installed a closer.', 3)]:
        doc = post('/documents/' + kind, dict(**refs, job_number=job['job_number'], work=text,
                   items=[dict(code='AX-797', kind='part', qty=qty, rate=587.25, description='Fixture closer')]))
        docs.append(doc['doc'])
    lines = [dict(item='G-797', description='Rear guide', quantity=4, rate=413.42)]
    order = post('/pds-purchase-orders', dict(data=dict(**refs, work_order_number=job['job_number'],
                 work_order=job['job_number'], vendor=supplier['name'], supplier_id=supplier['id'],
                 status='Ordered', quantity=4, unit_cost=413.42, total=1653.68, line_items=json.dumps(lines))))
    return job, docs, order


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        owner = browser.new_context()
        login(owner, base, 'office_admin')
        job, docs, order = seed(owner.request, base)
        owner.close()
        for role in ROLES:
            field = role in {'tech', 'lead', 'hybrid'}
            ctx = browser.new_context(viewport={'width': 390 if field else 1260, 'height': 850})
            login(ctx, base, role)
            p = ctx.new_page()
            p.set_default_timeout(8000)
            errors, hits = [], []
            p.on('pageerror', lambda err: errors.append(str(err)))
            p.on('request', lambda req: hits.append(urlsplit(req.url).path))
            p.goto(base + '/ui')
            p.locator('#navAllJobs').evaluate('button=>button.click()')
            p.locator('.jobrow').filter(has_text=job['customer']).first.click()
            ticket = p.locator('[data-pds-job-ticket="' + job['id'] + '"]')
            expect(ticket).to_be_visible()
            for label in ('Estimate', 'Invoice', 'Purchase Order'):
                expect(ticket.get_by_role('button', name=label, exact=True)).to_have_count(0 if field else 1)
            scope = ticket.locator('.pds-field-document-scope')
            if field:
                expect(scope.locator('details')).to_have_count(3)
                for row in scope.locator('details').all():
                    row.locator('summary').click()
                for text in ('Replace the guide.', 'Installed a closer.', 'Fixture closer', 'Rear guide',
                             'Qty 2', 'Qty 3', 'Qty 4', order['po_number'], *(d['number'] for d in docs)):
                    expect(scope).to_contain_text(text)
                assert not re.search(r'\$|587\.25|413\.42|1653\.68|unit price|subtotal', ticket.inner_text(), re.I)
                expect(scope.locator('button,a,input,select,textarea')).to_have_count(0)
                expect(ticket.locator('a[href*="/documents/download/"],a[href*="/pds-purchase-orders/"]')).to_have_count(0)
                assert '/documents/job-scope/' + job['id'] in hits
                assert not set(hits).intersection({'/documents','/pds-purchase-orders','/document-approvals'})
                for doc in docs:
                    assert ctx.request.get(base+'/documents/download/'+doc['filename']).status == 403
                assert ctx.request.get(base+'/pds-purchase-orders/'+order['id']+'/document.pdf').status == 403
                ticket.get_by_role('button', name='Alternate', exact=True).click()
                menu = p.locator('.pds-alternate-overlay')
                expect(menu.get_by_role('button')).to_have_text(['Close ×','Receipt','Packing Slip'])
                menu.get_by_role('button', name='Close ×').click()
                ticket.get_by_role('button', name='Completion Form', exact=True).click()
                p.get_by_role('button', name='Complete', exact=True).click()
                expect(p.locator('#cf_tech')).to_be_visible()
                expect(p.get_by_role('button', name=re.compile('Save & (Estimate|Invoice)'))).to_have_count(0)
                p.goto(base+'/ui')
                p.locator('#navMyAssignments').evaluate('button=>button.click()')
                expect(p.locator('.pds649-todo')).to_be_visible()
                expect(p.locator('#pdsWorkShortcuts')).to_be_hidden()
                expect(p.get_by_role('button', name='My Draft Board', exact=True)).to_have_count(0)
                expect(p.get_by_text('My quotes & invoices', exact=True)).to_have_count(0)
            else:
                expect(scope).to_have_count(0)
                expect(ticket.get_by_label('Status for '+order['po_number'])).to_be_visible()
                expect(ticket.get_by_role('button',name='View/Edit',exact=True)).to_have_count(3)
                for doc in docs:
                    assert ctx.request.get(base+'/documents/download/'+doc['filename']).ok
                assert ctx.request.get(base+'/pds-purchase-orders/'+order['id']+'/document.pdf').ok
            p.goto(base + '/ui')
            p.locator('#navEstimateInvoice').evaluate('button=>button.click()')
            cards = p.locator('#pdsBusinessCards')
            expect(cards).to_be_visible()
            for name in ('Estimates', 'Invoices', 'Purchase Orders', 'Draft Board'):
                expect(cards.get_by_text(name, exact=True)).to_have_count(0 if field else 1)
            receive = cards.get_by_text('Receive deliveries', exact=True)
            if field:
                expect(receive).to_have_count(0)
                expect(p.locator('#navEstimateInvoice')).to_contain_text('Tech Hub')
                search = p.get_by_label('Search job paperwork')
                search.fill('587.25')
                search.press('Enter')
                expect(p.locator('[data-tech-results] button')).to_have_count(0)
                search.fill(docs[0]['number'])
                search.press('Enter')
                result = p.locator('[data-tech-results] button')
                expect(result).to_contain_text(job['customer'])
                expect(result).to_contain_text(docs[1]['number'])
                result.click()
                scope = p.locator('.pds-field-document-scope')
                expect(scope).to_contain_text('Replace the guide.')
                expect(scope).to_contain_text('Installed a closer.')
                assert not re.search(r'[$]|587.25|413.42|1653.68', scope.text_content())
                expect(scope.locator('a, input, button')).to_have_count(0)
                p.locator('.overlay:visible .drawer-close').last.click()
                cards.get_by_text('Report a delivery',exact=True).click()
                form = p.locator('#receipt_submit_form')
                expect(form.locator('[name=document_type]')).to_have_value('Packing Slip')
                expect(form.locator('[name=amount]')).to_be_hidden()
                form.locator('[name=po_number]').fill(order['po_number'])
                form.locator('[name=vendor]').fill('Fixture Supply')
                form.locator('[name=notes]').fill('Rear guide, quantity 1')
                form.locator('[name=file]').set_input_files(dict(name='slip.pdf', mimeType='application/pdf',
                                                              buffer=b'%PDF-1.4 synthetic packing slip'))
                with p.expect_response(lambda r: r.url.endswith('/receipts') and r.request.method=='POST') as uploaded:
                    form.get_by_role('button',name='Save Packing Slip').click()
                assert uploaded.value.ok,uploaded.value.text()
                item = uploaded.value.json()['item']
                assert item['authorization_status']=='Pending Authorization' and 'amount' not in item
                expect(p.locator('#receipt_feedback')).to_contain_text('office review')
                p.locator('#navEstimateInvoice').evaluate('button=>button.click()')
            if role == 'tech':
                def go_hub():
                    p.locator('#navEstimateInvoice').evaluate('button=>button.click()')
                    expect(cards).to_be_visible()
                cards.get_by_text('Customers & Contacts',exact=True).click()
                directory = p.locator('#pdsCustomerCards')
                expect(directory.get_by_text('Vendors',exact=True)).to_have_count(0)
                directory.get_by_text('Customers & Contacts',exact=True).click()
                p.get_by_role("button",name="Open customer Alexandria Properties").click()
                drawer = p.locator('.drawer:visible').last
                expect(drawer).to_contain_text("Customer details")
                expect(drawer.get_by_role('button',name='Edit billing')).to_have_count(0)
                drawer.get_by_role('button',name='Edit customer',exact=True).click()
                editor = p.locator('.directory-edit-form')
                expect(editor.locator('[name=company_name]')).to_have_value('Alexandria Properties')
                for name in ('invoice_email','invoice_cc','payment_terms','billing_address'):
                    expect(editor.locator('[name='+name+']')).to_have_count(0)
                editor.get_by_role('button',name='Cancel',exact=True).click()
                go_hub()
                cards.get_by_text('Email workspace',exact=True).click()
                expect(p.locator('.pds-mail [data-subject]')).to_be_visible()
                p.locator('.pds-mail [data-back]').click()
                cards.get_by_text('My assignments',exact=True).click()
                expect(p.locator('.pds649-todo')).to_be_visible()
                go_hub()
                cards.get_by_text('Door Records',exact=True).click()
                expect(p.locator('#dl_search')).to_be_visible()
                go_hub()
                cards.get_by_text('New dispatch',exact=True).click()
                expect(p.locator('#nj_customer')).to_be_visible()
                expect(p.locator('#nj_billing_email')).to_have_count(0)
                p.locator('.overlay:visible .drawer-close').last.click()
                go_hub()
            cards.get_by_text('Parts List',exact=True).click()
            p.get_by_label('Search saved parts').fill('AX-797')
            part = p.locator('.pds-part-card').filter(has_text='AX-797')
            expect(part).to_contain_text('Fixture closer')
            if field:
                expect(part.locator('.pds-part-price,.pds-part-supplier,.pds-part-product')).to_have_count(0)
                expect(part.get_by_role('button')).to_have_count(1)
                expect(p.locator('#parts_add')).to_be_hidden()
                expect(p.locator('#pdsQuoteQueue')).to_have_count(0)
                assert '$' not in part.inner_text()
            else:
                expect(part.locator('.pds-part-price')).to_contain_text('$587.25')
                expect(p.locator('#parts_add')).to_be_visible()
            p.locator('#workspaceMosesBubble').click()
            center = p.locator('#mosesActionCenterArea')
            if field:
                expect(p.locator('#mosesActionCenterBtn')).to_be_hidden()
                p.get_by_role("button", name="More Moses actions").click()
                expect(p.locator('#mosesHeaderMenu').get_by_role('button', name='Drafts', exact=True)).to_have_count(0)
                p.evaluate("""() => document.dispatchEvent(new CustomEvent('moses-center-drafts', {
                    detail:{jobId:'test',prepareIfMissing:true}}))""")
                expect(center).to_be_hidden()
                assert not set(hits).intersection({'/moses-drafts', '/moses-action-center/pds/billing-board',
                                                   '/moses-pds-email/review-queue', '/moses-action-center/overview'})
            else:
                p.locator('#mosesActionCenterBtn').click()
                for tab in ('work', 'draft', 'invoice', 'estimate', 'purchase_orders'):
                    expect(center.locator('button[data-moses-tab="' + tab + '"]')).to_have_count(1, timeout=12000)
            assert not errors, (role, errors)
            print(role + ' job scope, links and controls passed', flush=True)
            ctx.close()
        browser.close()


if __name__ == '__main__':
    run_fixture(FIXTURE_SERVER.replace('uvicorn.run', SEED + '\nuvicorn.run'), check)
