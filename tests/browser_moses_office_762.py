"""Check Office isolation and follow an admin-reviewed work order through to its signed job attachments."""
from io import BytesIO
from playwright.sync_api import expect, sync_playwright
from reportlab.pdfgen.canvas import Canvas

from browser_document_integrity_719 import CENTER_PIN, SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


SERVER=SERVER.replace("role='office_admin',active=True,email='documentqa", "role='office',active=True,email='documentqa")


def check(base, chrome, _):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        context=browser.new_context()
        api=context.request
        assert api.post(base+'/auth/login',data={'username':'documentqa','password':TEST_PASSWORD}).ok
        assert api.post(base+'/auth/login-pin',data={'pin':TEST_PIN}).ok
        assert api.get(base+'/auth/me').json()['user']['role']=='office'
        assert api.get(base+'/pds-moses-center/cases').status==403
        office=api
        assert office.post(base+'/pds-moses-center/unlock',data={'pin':CENTER_PIN}).status==403
        staff=context.new_page()
        staff.goto(base+'/ui')
        expect(staff.locator('#navAllJobs')).to_be_visible()
        expect(staff.locator('#navReceptionist')).to_be_hidden()
        # Center access is tied to an administrator, separate from the billing and payroll PINs.
        admin=browser.new_context()
        api=admin.request
        assert api.post(base+'/auth/login',data={'username':'officeqa','password':'localtest-only-662'}).ok
        assert api.post(base+'/auth/login-pin',data={'pin':'8341'}).ok
        assert api.get(base+'/pds-moses-center/access').json()['unlocked']
        page=admin.new_page()
        page.goto(base+'/ui')
        assert not api.get(base+'/accounting/access').json()['unlocked']
        assert not api.get(base+'/pds-office-reports/access').json()['unlocked']
        raw=BytesIO()
        pdf=Canvas(raw)
        for y,line in [(750,'Work Order #771-2'),(725,'Job Site: 42 Example Way'),(700,'Description'),
                       (680,'Rear gate not latching when closing'),(655,'Property Notes'),(635,'Internal logistics')]:
            pdf.drawString(35,y,line)
        pdf.save()
        subject='FW: Work Order #771-2 for 42 Example Way from Example Properties'
        result=api.post(base+'/pds-moses-center/manual',multipart={
            'lane':'Reception','sender':'office@example.test','subject':subject,
            'body':'From: Example Manager <manager@example.test>\nLet me know when you can take a look.',
            'files':{'name':'gate-order.pdf','mimeType':'application/pdf','buffer':raw.getvalue()}})
        assert result.ok,result.text()
        page.locator('#navReceptionist').click()
        center=page.locator('.moses-intake[data-moses-inbox]')
        inquiry=center.locator('button[data-queue="Inquiries"]')
        expect(inquiry).to_have_attribute('aria-label','Inquiries (1)')
        if not inquiry.is_visible():
            center.locator('.moses-inbox-filters summary').click()
        inquiry.click()
        center.locator('.moses-case').filter(has_text=subject).click()
        review=page.locator('.drawer').last
        review.locator('summary').filter(has_text='Edit intake details').click()
        review.get_by_role('button',name='Approve routing to Reception',exact=True).click()
        expect(review.get_by_role('button',name='Approve sales lead')).to_be_visible()
        scope=review.get_by_label('Scope',exact=True)
        expect(scope).to_be_visible()
        assert page.locator('.moses-review-actions').evaluate("actions=>Boolean(actions.compareDocumentPosition(actions.parentElement.querySelector('.moses-review-fields').closest('details')) & Node.DOCUMENT_POSITION_FOLLOWING)")

        expect(scope).to_have_value('Rear gate not latching when closing')
        expect(page.get_by_label('Jobsite',exact=True)).to_have_value('42 Example Way')
        page.get_by_label('Customer or supplier').fill('Example Properties')
        page.get_by_label('Site contact',exact=True).fill('Field Contact')
        with page.expect_response(lambda r: '/pds-moses-center/cases/' in r.url and r.request.method=='POST') as saved:
            review.get_by_role('button',name='Save review',exact=True).click()
        assert saved.value.ok,saved.value.text()
        page.on('dialog',lambda d:d.accept())
        page.get_by_role('button',name='Approve sales lead').click()
        open_job=review.get_by_role('button',name='Open job ',exact=False)
        expect(open_job).to_be_visible()
        item=api.get(base+'/pds-moses-center/cases').json()['items'][0]
        response=api.post(base+'/documents/signoff',data={'job_id':item['job_id'],'job_number':item['job_number'],'contact_name':'Example Signer'})
        assert response.ok,response.text()
        open_job.click()
        ticket=page.locator('.pds-office-ticket').last
        signed=ticket.get_by_role('link',name='Signed PDF',exact=False)
        expect(signed).to_be_visible()
        assert api.get(base+signed.get_attribute('href')).ok
        assert ticket.get_by_text('Customer sign-offs',exact=True).count()==0
        assert ticket.locator('summary').filter(has_text='Technician preferences').evaluate(
            "s=>Boolean(s.compareDocumentPosition([...s.closest('.pds-office-ticket').querySelectorAll('h3')].find(h=>h.textContent==='Job & contact information')) & Node.DOCUMENT_POSITION_FOLLOWING)")
        sign=ticket.get_by_role('button',name='New sign-off',exact=True)
        expect(sign).to_be_visible()
        assert sign.evaluate("b=>[...b.parentElement.querySelectorAll('button')].some(x=>x.textContent==='Request supplier quote')")
        ticket.get_by_role('button',name='Edit',exact=True).click()
        primary=page.get_by_label('Job description',exact=True)
        expect(primary).to_have_value('Rear gate not latching when closing')
        primary.fill('Repair the rear gate latch.')
        page.locator('.drawer').last.get_by_role('button',name='Save',exact=True).click()
        expect(ticket).to_contain_text('Repair the rear gate latch.')
        expect(ticket.get_by_text('Additional Job Notes',exact=True)).to_have_count(0)
        changed=api.get(base+'/calendar/jobs/'+item['job_id']).json()['job']
        assert changed['description']==changed['job_notes']=='Repair the rear gate latch.'
        reference=api.get(base+'/pds-moses-center/document-source',params={'job_id':item['job_id']}).json()
        assert reference['items'][0]['files'][0]['name']=='gate-order.pdf'
        file_url=base+'/pds-moses-center/files/'+reference['items'][0]['files'][0]['id']+'?preview=true'
        assert api.get(file_url).headers['content-type']=='application/pdf'
        assert office.get(file_url).status==403
        assert api.post(base+'/auth/logout').ok
        assert api.get(file_url).status in (401,403)
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER,check)
