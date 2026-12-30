"""Exercise the estimate source choices through a real job ticket in both layouts."""
import re
from itertools import product
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import SERVER,TEST_PASSWORD,TEST_PIN
from browser_moses_office_662 import run_fixture


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport=dict(width=1300,height=900))
        api=ctx.request
        for url,data in [('/auth/login',dict(username='documentqa',password=TEST_PASSWORD)),('/auth/login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+url,data=data).ok
        job=api.get(base+'/calendar/jobs').json()['jobs'][0]
        assert api.put(base+'/calendar/jobs/'+job['id'],data=dict(status='Complete',completion_forms=[dict(id='report',form_kind='completion',tech_notes='Adjusted the door guide.',door_location='Rear',form_date='2026-12-04',time_in='08:00',time_out='09:00')])).ok
        doc=api.post(base+'/documents/estimate',data=dict(job_id=job['id'],job_number=job['job_number'],customer=job['customer'],
            work='Proposal Includes - Entry door\nReplace the guide.',items=[dict(code='G-42',kind='part',qty=2,rate=35,description='Door guide'),dict(code='LABOR',kind='labor',qty=1.5,rate=190,description='Install guide')])).json()['doc']
        assert api.put(base+'/document-approvals/estimate:'+doc['number'],data=dict(approved=True,filename=doc['filename'],estimate_number=doc['number'])).ok
        page=ctx.new_page()
        page.set_default_timeout(9000)
        for kind in ('invoice','purchase order'):
            for use, width in product((False, True), (390, 1300)):
                page.set_viewport_size(dict(width=width,height=850))
                page.goto(base+'/ui')
                if width == 390:
                    page.get_by_role('button', name='Open navigation').click()
                page.locator('#navAllJobs').click()
                page.locator('.jobrow').filter(has_text=job['customer']).first.click()
                if kind=='invoice':
                    page.locator('.drawer').last.get_by_role('button',name='Invoice',exact=True).click()
                else:
                    page.get_by_title('Quick order for this job').click()
                title='Invoice from an estimate?' if kind=='invoice' else 'Order parts from an estimate?'
                question=page.get_by_role('dialog',name=title)
                expect(question).to_contain_text(doc['number'])
                expect(question).to_contain_text('Approved')
                assert question.evaluate('d=>d.scrollWidth<=d.clientWidth+1')
                if kind=='invoice' and use:
                    question.get_by_label('Use the estimate wording').check()
                question.get_by_role('button',name=doc['number'] if use else 'No, start blank').click()
                expect(question).to_have_count(0)
                if kind=='invoice':
                    if use:
                        expect(page.locator('#doc_items tr')).to_have_count(2)
                        expect(page.locator('#doc_items [data-k=qty]').first).to_have_value('2')
                        expect(page.locator('#doc_items [data-k=rate]').first).to_have_value('35')
                        expect(page.locator('#doc_work')).to_have_value(re.compile('Replaced the guide'))
                    else:
                        expect(page.locator('#doc_work')).to_have_value('')
                        expect(page.locator('#doc_items [data-k=code]')).to_have_value('')
                else:
                    expect(page.locator('#upoLines tr')).to_have_count(1)
                    expect(page.locator('#upoLines [data-key=item]')).to_have_value('G-42' if use else '')
                    if use:
                        expect(page.locator('#upoLines [data-key=quantity]')).to_have_value('2')
                        expect(page.locator('#upoLines [data-key=rate]')).to_have_value('')
        # Older tickets keep approval on the job. Prefer that number over another linked draft.
        api.put(base+'/document-approvals/estimate:'+doc['number'],data=dict(approved=False,filename=doc['filename'],estimate_number=doc['number']))
        def linked_estimate():
            response=api.post(base+'/documents/estimate',data=dict(job_id=job['id'],job_number=job['job_number'],
                customer=job['customer'],work='Replace the hinge.',items=[dict(code='H-1',qty=1,rate=20,kind='part')]))
            assert response.ok
            return response.json()['doc']['number']
        selected,draft=linked_estimate(),linked_estimate()
        assert api.put(base+'/calendar/jobs/'+job['id'],data=dict(estimate_number=selected,approved=True,status='Complete')).ok
        page.goto(base+'/ui')
        page.locator('#navAllJobs').click()
        page.locator('.jobrow').filter(has_text=job['customer']).first.click()
        page.locator('.drawer').last.get_by_role('button',name='Invoice',exact=True).click()
        choices=page.get_by_role('dialog',name='Invoice from an estimate?')
        expect(choices).to_contain_text(selected)
        expect(choices).to_contain_text('Approved')
        expect(choices).not_to_contain_text(draft)
        expect(choices).not_to_contain_text(doc['number'])
        choices.get_by_role('button',name='Show other linked estimates').click()
        expect(choices).to_contain_text(draft)
        expect(choices).not_to_contain_text(doc['number'])
        browser.close()
        print('Invoice and PO: approved source, yes/no, preserved quote pricing, supplier-cost review and no labor on PO passed.')


if __name__=='__main__':
    run_fixture(SERVER,check)
