"""A local schedule email cannot use a moved visit or an edited, unreviewed body."""
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture
from playwright.sync_api import expect, sync_playwright


OFFLINE=SERVER.replace('uvicorn.run',"""
from app.services import moses_email_transport, pds_schedule_notifications
os.environ.update(PDS_SCHEDULE_EMAIL_SEND_ENABLED='true',MOSES_EMAIL_PROVIDER='resend',RESEND_API_KEY='re_simulated')
pds_schedule_notifications.ready=lambda sender:None
def capture(message):
    assert message['to']=='visit@example.test' and message['text'].endswith('Revised office message.')
    return 'fixture-not-delivery'
moses_email_transport.send_resend=capture
uvicorn.run""")


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1360,'height':940})
        api=ctx.request
        assert api.post(base+'/auth/login',data=dict(username='documentqa',password=TEST_PASSWORD)).ok
        assert api.post(base+'/auth/login-pin',data=dict(pin=TEST_PIN)).ok
        response=api.post(base+'/calendar/jobs',data=dict(customer='Synthetic Visit',contact='Fixture Contact',
                         email='visit@example.test',address='17 Test Place',kind='dispatch',status='Scheduled',
                         scheduled_date='2026-12-14',scheduled_time='08:00',date='2026-12-14'))
        assert response.ok,response.text()
        job=response.json()['job']
        p=ctx.new_page()
        p.on('dialog',lambda d:d.accept())
        p.set_default_timeout(10000)
        p.goto(base+'/ui')
        p.locator('#navAllJobs').click()
        p.locator('.jobrow').filter(has_text=job['customer']).first.click()
        form=p.locator('.drawer').last
        form.get_by_role('button',name='Scheduler',exact=True).click()
        form.get_by_label('Notify customer').click()
        editor=form.locator('.pds-visit-editor')
        prepare=editor.get_by_role('button',name='Review & Prepare')
        send=editor.get_by_role('button',name='Approve & Send')
        when=editor.get_by_label('Visit date')
        when.fill('2026-12-15')
        prepare.click()
        expect(editor).to_contain_text('Save the visit date')
        expect(send).to_have_count(0)
        when.fill('2026-12-14')
        prepare.click()
        expect(send).to_be_enabled()
        editor.get_by_label('Message',exact=True).fill('Priority Door Systems: Revised office message.')
        send.click()
        expect(editor).to_contain_text('The visit or message changed')
        prepare.click()
        send.click()
        expect(editor).to_contain_text('Accepted by provider')
        editor.get_by_label('Message',exact=True).fill('Priority Door Systems: Unsaved at provider.')
        prepare.click()
        expect(send).to_be_enabled()
        assert api.put(base+'/calendar/jobs/'+job['id'],data={'status':'Cancelled'}).ok
        send.click()
        expect(editor).to_contain_text('Nothing sent. Reopen the ticket')
        history=api.get(base+'/pds-schedule-notifications/jobs/'+job['id']+'/email-history').json()['items']
        assert sorted(r['status'] for r in history)==['pending','stale','submitted']
        browser.close()
        print('Appointment hold for unsaved date, edited message and cancellation. One simulated submission.')


if __name__=='__main__':
    run_fixture(OFFLINE,check)
