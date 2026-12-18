"""The same customer can have several sales leads. Inspect each site before creating an unsent draft."""
import re
from playwright.sync_api import expect, sync_playwright

from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture

SEED=r"""
from types import SimpleNamespace
from app.routers import pds_moses_center as center
req=SimpleNamespace(app=app,state=SimpleNamespace())
for i,(address,scope,status) in enumerate([
    ('42 Example Way, Suite 25','Check the entrance operator at the east lobby.','Quote'),
    ('108 Example Road, Unit B','Repair the dock entrance closer at the loading bay.','Quote Sent'),
]):
    app.state.calendar_store.create_job(dict(kind='sales_lead',status=status,date='2026-12-10',
        customer='Example Facilities',address=address,job_notes=scope,contact=['Taylor North','Avery West'][i],
        estimate_number='RE0080'+str(i),email='facilities@client.test',office_notes='Private office instructions'))
message=center.Input(subject='Re: Entrance repair',sender='Facilities <facilities@client.test>',body='Do you have an update on our repair?')
center.store(req,message,'two-sales-leads',auto_route=True)
"""


def check(base,chrome,screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1280,'height':880})
        api=ctx.request
        for path,data in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+'/auth/'+path,data=data).ok
        api.post(base+'/pds-moses-center/morning-review')
        def row():
            return api.get(base+'/pds-moses-center/cases').json()['items'][0]
        saved=row()
        initial=api.get(base+'/calendar/jobs').json()['jobs']
        target=next(j for j in initial if j['address'].startswith('108 Example'))
        page=ctx.new_page()
        errors=[]
        page.on('pageerror',lambda error:errors.append(str(error)))
        page.route('**/send',lambda r:(errors.append('Unexpected send'),r.abort()))
        page.set_default_timeout(11000)
        page.goto(base+'/ui')
        page.locator('#navReceptionist').click()
        page.locator('.moses-inquiry-ticket').filter(has_text='Entrance repair').get_by_role(
            'button',name=re.compile('^(Draft reply|Quick reply)$')).click()
        picker=page.locator('.moses-match-picker')
        cards=picker.locator('article.moses-match')
        expect(cards).to_have_count(2)
        chosen=cards.filter(has_text='108 Example Road')
        for text in ('Sales lead','Quote Sent','Repair the dock entrance','Avery West','RE00801'):
            expect(chosen).to_contain_text(text)
        expect(picker).not_to_contain_text('Private office instructions')
        expect(cards.filter(has_text='42 Example Way')).to_contain_text('east lobby')
        for width in [1280,320,390]:
            page.set_viewport_size(dict(width=width,height=844))
            expect(chosen.get_by_role('button',name=re.compile('^Link & draft'))).to_be_visible()
            assert picker.evaluate('n=>n.scrollWidth<=n.clientWidth+1')
            assert cards.evaluate_all('nodes=>nodes.every(n=>n.scrollWidth<=n.clientWidth+1)')
            if screenshots:
                page.screenshot(path=screenshots/f'choices-{width}.png')
        chosen.get_by_role('button',name=re.compile('^View ticket')).click()
        details=page.locator('.drawer').last
        expect(details.locator('.drawer-title')).to_contain_text('Job details')
        expect(details.locator('[data-pds-job-ticket]')).to_have_count(1)
        details.locator('.drawer-close').click()
        assert row()['version']==saved['version'] and not row().get('reply_id')
        chosen.get_by_role('button',name=re.compile('^Link & draft')).click()
        expect(page.get_by_label('Reply',exact=True).last).to_be_visible()
        expect(picker).to_have_count(0)
        after=row()
        assert after['reply_job_id']==target['id'] and not after.get('job_id')
        draft=api.get(base+'/pds-business-mail/'+after['reply_id']).json()
        assert draft['status']=='draft' and not draft.get('provider_id')
        assert 'Private office instructions' not in draft['body']
        assert api.get(base+'/calendar/jobs').json()['jobs']==initial
        # Link a customer PO to this same lead in the current office workflow.
        page.set_viewport_size(dict(width=1280,height=850))
        assert api.post(base+'/pds-moses-center/cases',data=dict(
            sender='facilities@client.test',subject='Customer purchase order',
            body='Please find our purchase order # EX-90100 attached.')).ok
        page.goto(base+'/ui')
        page.locator('#navReceptionist').click()
        page.get_by_role('button',name='Review customer PO').click()
        page.get_by_label('Find existing job',exact=True).fill('Example Facilities')
        po=page.locator('.moses-po-matches .moses-match')
        expect(po).to_have_count(2)
        po.filter(has_text='108 Example Road').get_by_role('button',name=re.compile('^Choose ticket')).click()
        page.get_by_role('button',name='Approve PO link to '+target['job_number'],exact=True).click()
        expect(page.get_by_role('button',name='Open job '+target['job_number'],exact=True)).to_be_visible()
        jobs=api.get(base+'/calendar/jobs').json()['jobs']
        assert len(jobs)==len(initial)
        assert [j['id'] for j in jobs if j.get('po_number')=='EX-90100']==[target['id']]
        assert not errors,errors
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run(',SEED+'\nuvicorn.run('),check)
