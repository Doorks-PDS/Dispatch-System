"""Approve a customer reply in the office UI with a simulated email provider."""
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import CENTER_PIN, SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture

OFFLINE_SERVER=SERVER.replace('uvicorn.run', """import os
os.environ.update(MOSES_PDS_DOCUMENT_SEND_ENABLED='true',MOSES_EMAIL_PROVIDER='resend',RESEND_API_KEY='re_fixture_only')
from app.services import moses_email_transport
moses_email_transport.send_resend_attachment=lambda *args,**kwargs:'fixture-accepted'
uvicorn.run""")


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context()
        api=ctx.request
        assert api.post(base+'/auth/login',data=dict(username='documentqa',password=TEST_PASSWORD)).ok
        assert api.post(base+'/auth/login-pin',data=dict(pin=TEST_PIN)).ok
        assert api.post(base+'/pds-moses-center/unlock',data={'pin':CENTER_PIN}).ok
        number=api.post(base+'/documents/estimate',data=dict(customer='Example Properties',
            address='14 Example Road',work='Replace the closer.')).json()['doc']['number']
        prop=api.post(f'{base}/moses-pds-email/estimate/{number}/proposal',data={'to':'buyer@example.test'}).json()['proposal']
        assert prop['from']==prop['reply_to']=='moses@prioritydoors.com'
        result=api.post(f"{base}/moses-pds-email/proposals/{prop['id']}/decision",data={'approve':True})
        assert result.json()['sent']
        assert api.post(base+'/pds-moses-center/manual',multipart=dict(lane='Reception',subject='Re: Estimate #'+number,
            sender='buyer@example.test',body='Hi Moses,\n\nThank you for the update. Please move forward as proposed.\n'
            'Please invoice against PO12345. Include the PO number on the invoice so it processes without delay.\n'
            'Let me know if you need anything else from me to get started.\nBest regards,\nTest buyer')).ok
        page=ctx.new_page()
        page.goto(base+'/ui')
        page.locator('#navReceptionist').evaluate('b=>b.click()')
        expect(page.get_by_role('button',name='Approve to Estimates')).to_have_count(0)
        card=page.locator('.moses-inquiry-ticket').filter(has_text=number)
        expect(card).not_to_contain_text('PO PO12345')
        card.get_by_role('button',name='Review customer approval').click()
        expect(page.get_by_text('Customer billing PO · PO12345',exact=True)).to_be_visible()
        expect(page.get_by_role('link',name='View estimate PDF')).to_be_visible()
        scope=page.get_by_label('Job description',exact=True)
        expect(scope).to_have_value('Replace the closer.')
        scope.fill('Replace the closer at the rear door.')
        prev=len(api.get(base+'/calendar/jobs').json()['jobs'])
        page.get_by_role('button',name='Approve · Create in Open Work').click()
        expect(page.get_by_role('button',name='Open job ',exact=False)).to_be_visible()
        jobs=api.get(base+'/calendar/jobs').json()['jobs']
        assert len(jobs)==prev+1 and any(j['estimate_number']==number and j.get('po_number')=='PO12345' and j['approved'] and j['status']=='Dispatch' and j['description']=='Replace the closer at the rear door.' for j in jobs)
        browser.close()


if __name__=='__main__':run_fixture(OFFLINE_SERVER,check)
