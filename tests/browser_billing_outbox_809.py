"""Real PDS board and PDFs, local-only transport. Exercise mixed approval and partial failure."""
import re

from playwright.sync_api import expect, sync_playwright

from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture

SEED = """
import os
from app.services import pds_moses_batch as billing, moses_email_transport as transport
os.environ.update(MOSES_DOCUMENTS_FROM='office@example.test',MOSES_PDS_DOCUMENT_SEND_ENABLED='true')
billing.qb_link=lambda *a: None
sent=[]
transport.ready=lambda *args:'resend'
def fake(msg,pdf,filename,*args,**kwargs):
    assert pdf.startswith(b'%PDF')
    sent.append([msg['to'],filename])
    if 'uncertain' in msg['to']:
        raise TimeoutError()
    return 'local-'+str(len(sent))
transport.send_resend_attachment=fake
@app.get('/local-sim')
def count():return {'sent':sent}
@app.post('/local-change')
def change():
    s.crm_store.confirm_billing_email(account,'ap-stale@example.test','updated@example.test')
    return {'changed':True}
for n,label in enumerate(['deposit','skip','uncertain','approved','stale','missing','fresh']):
    kind='estimate' if n in (1,3) else 'invoice'
    name='Batch '+label
    recipient=label+'@example.test'
    customer=s.crm_store.create_customer(dict(company_name=name,payment_terms='Net 30',email=recipient if kind=='estimate' else 'other@example.test'))
    if label!='missing':
        s.crm_store.confirm_billing_email(customer['id'],'','ap-'+recipient)
    if label=='stale':account=customer['id']
    job=s.calendar_store.create_job(dict(customer=name,kind='dispatch',address='44 Example Drive, Sample City, CA 90805',date='2026-12-07',email=recipient))
    s.calendar_store.update_job(job['id'],dict(status='Quote' if kind=='estimate' else 'Complete',customer_id=customer['id']))
    if label=='fresh':
        s.calendar_store.add_completion_form(job['id'],dict(form_kind='completion',date='2026-12-07',door_type='Storefront',
              technician_name='Field Crew',time_in='08:00',time_out='09:00',parts_used='None',
              tech_notes='Adjusted the main closer and tested the door.'))
        continue
    ref=('RE' if kind=='estimate' else 'JS')+'0809'+str(n)
    s.documents_store.create_pdf(kind,dict(number=ref,job_id=job['id'],job_number=job['job_number'],
        date='2026-12-07',customer=name,customer_id=customer['id'],completed_by='Office QA',
        work=('Proposal Includes - ' if kind=='estimate' else '')+'Replace the pivot on the front door.',
        items=[dict(code='PART',description='Pivot',qty=1,rate=10+n,kind='part',taxable=True)],
        terms='Net 30',tax_rate=8.25))
"""


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        ctx = browser.new_context(viewport={'width':1280,'height':900})
        api=ctx.request
        for path,data in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+'/auth/'+path,data=data).ok
        api.post(base+'/pds-moses-center/morning-review')
        endpoint=base+'/moses-action-center/pds/billing-board'
        def rows():return api.get(endpoint+'?saved=true').json()['rows']
        row=next(r for r in api.get(endpoint).json()['rows'] if r['customer']=='Batch fresh')
        assert api.post(endpoint+'/invoice/'+row['job_id']+'/prepare',data=dict(revision=row['revision'])).ok
        assert len([r for r in rows() if r['customer'].startswith('Batch')])==7
        page=ctx.new_page()
        errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.on('dialog',lambda d:(errors.append(d.message),d.dismiss()))
        page.set_default_timeout(10000)
        page.goto(base+'/ui')
        page.locator('#workspaceMosesBubble').wait_for()
        page.evaluate("document.dispatchEvent(new CustomEvent('pds-open-draft-library',{detail:{kind:'invoice'}}))")
        def button(scope,name):return scope.get_by_role('button',name=name,exact=True)
        button(page,'Email batch').click()
        board=page.locator('section.billing-board[data-moses-tab="mail"]')
        dialog=page.get_by_role('dialog',name='Review selected emails')
        def deliveries():return api.get(base+'/local-sim').json()['sent']
        def preview():
            board.get_by_role('switch',name='Select all').check()
            button(board,'Review emails (7)').click()
            expect(dialog).to_be_visible()
            expect(button(dialog,'Send 6 emails')).to_be_enabled(timeout=20000)
            expect(dialog).to_contain_text('No AP email')
            assert not deliveries()
        # Select everything under a filter and stop a pending preview. Hidden
        # documents must not reach even a preview endpoint.
        search=board.get_by_role('searchbox',name='Find batch documents')
        search.fill('batch skip')
        expect(board).to_contain_text('Showing 1 of 7')
        board.get_by_role('switch',name='Select all').check()
        page.evaluate("""() => {
            const original = window.fetch, wait = new Promise(resolve=>window.finishPreview=resolve);
            window.previews = [];
            window.fetch = async function(path, options){
                if(String(path).endsWith('/email/review')){
                    window.previews.push(JSON.parse(options.body).number);
                    await wait;
                }
                return original.call(this,path,options);
            };
        }""")
        button(board,'Review emails (1)').click()
        button(dialog,'Back to drafts').click()
        expect(button(dialog,'Stopping…')).to_be_disabled()
        assert page.evaluate('window.previews')==['RE08091']
        page.evaluate('window.finishPreview()')
        expect(dialog).not_to_be_visible()
        expect(search).to_have_value('')
        preview()
        button(dialog,'Back to drafts').click()
        expect(board).to_contain_text('JS08096')
        preview()
        for width in (1280,390,320,390):
            page.set_viewport_size(dict(width=width,height=855))
            assert dialog.evaluate('el=>[el,...el.querySelectorAll("section")].every(n=>n.scrollWidth<=n.clientWidth+2)')
            expect(button(dialog,'Send 6 emails')).to_be_in_viewport()
            if screenshots:
                page.screenshot(path=screenshots/f'batch-{width}.png')
        dialog.get_by_role('switch',name=re.compile('to skip@')).uncheck()
        assert api.post(base+'/local-change').ok
        button(dialog,'Send 5 emails').click()
        expect(button(dialog,'Done')).to_be_visible(timeout=20000)
        expect(dialog).to_contain_text('3 accepted · 3 need attention · 1 skipped')
        expect(dialog).to_contain_text('Check delivery history before retrying')
        expect(dialog).to_contain_text('Review this email again')
        assert sorted(deliveries())==sorted([['approved@example.test','RE08093.pdf'],
            ['ap-deposit@example.test','JS08090.pdf'],['ap-fresh@example.test','JS08096.pdf'],
            ['ap-uncertain@example.test','JS08092.pdf']]),deliveries()
        button(dialog,'Done').click()
        expect(board).not_to_contain_text('Batch approved')
        expect(board).to_contain_text('Batch skip')
        # Reopening leaves the unknown result on hold, never silently retries it.
        held=board.locator('article').filter(has_text="Batch uncertain")
        expect(held).to_contain_text('Email outcome unconfirmed')
        expect(button(held,'Review delivery history')).to_be_visible()
        expect(held.get_by_role('switch')).to_have_count(0)
        expect(button(held,'Mark already emailed')).to_have_count(0)
        page.evaluate('window.previews=[]')
        board.get_by_role('switch',name='Select all').check()
        button(board,'Review emails (3)').click()
        expect(button(dialog,'Send 2 emails')).to_be_enabled()
        assert sorted(page.evaluate('window.previews'))==['JS08094','JS08095','RE08091']
        expect(dialog).not_to_contain_text('Batch uncertain')
        assert len(deliveries())==4
        button(dialog,'Back to drafts').click()
        expect(dialog).not_to_be_visible()
        with page.expect_response(lambda r:r.url.endswith('/moses-pds-email/invoice/JS08092/history')) as history:
            button(held,'Review delivery history').click()
        assert history.value.ok and history.value.request.method=='GET'
        expect(page.get_by_text('Outcome unconfirmed',exact=True).last).to_be_visible()
        page.get_by_text('Review send hold',exact=True).last.click()
        expect(button(page,'Clear unsent hold')).to_be_disabled()
        expect(page.get_by_role('dialog',name='Review PDS document email')).to_have_count(0)
        assert len(deliveries())==4
        assert not errors,errors
        browser.close()
        print('Mixed draft and saved documents, preview-only cancellation, per-recipient approval, skipped row, stale AP and uncertain delivery passed.')


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run(',SEED+'\nuvicorn.run('),check)
