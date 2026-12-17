"""Review from the calendar on a disposable server without opening the intake editor."""
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture

SEED = """
from types import SimpleNamespace
from app.routers import pds_moses_center as center
req=SimpleNamespace(app=app,state=SimpleNamespace())
for i,title in enumerate(('Earlier question','Latest question','Separate inquiry')):
    item=center.Input(sender='Customer <customer@example.test>',subject=title,body='Could you send an update?')
    center.store(req,item,'calendar-review-'+str(i),auto_route=True,mail=dict(
        mail_id=f'<message{i}@example.test>',mail_to=['office@example.test'],
        mail_refs=['<thread@example.test>'] if i<2 else []))
"""


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport=dict(width=1320,height=900))
        api=ctx.request
        for path,data in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+'/auth/'+path,data=data).ok
        api.post(base+'/pds-moses-center/morning-review')
        initial=api.get(base+'/calendar/jobs').json()['jobs']
        url=base+'/pds-moses-center/cases'
        def items():
            return {r['subject']:r for r in api.get(url).json()['items']}
        page=ctx.new_page()
        page.set_default_timeout(6000)
        errors=[]
        page.on('pageerror',lambda err:errors.append(str(err)))
        page.goto(base+'/ui')
        rail=page.locator('.pds-office-month>.pds-calendar-rail')
        rail.get_by_role('button',name='Moses Center',exact=True).click()
        inbox=rail.locator('.day-mail')
        queue=inbox.get_by_label('Message queue')
        rows=inbox.locator('.day-mail-entry')
        latest=rows.filter(has_text='Latest question')
        for width in (1320,390,320):
            page.set_viewport_size(dict(width=width,height=860))
            control=latest.get_by_role('button',name='Mark reviewed',exact=True)
            expect(control).to_be_visible()
            assert control.inner_text()=='✓'
            assert latest.evaluate('e=>e.scrollWidth<=e.clientWidth+1')
            if width<768:
                assert control.bounding_box()['width']>=44
            with page.expect_response(lambda r:r.url.endswith('/filing')) as request:
                control.click()
            assert request.value.ok
            expect(latest).to_have_count(0)
            expect(rows.filter(has_text='Earlier question')).to_be_visible()
            expect(page.locator('.drawer:visible')).to_have_count(0)
            current=items()
            assert current['Latest question']['inbox_folder']=='Reviewed'
            assert not current['Earlier question'].get('inbox_folder')
            assert not current['Latest question']['reply_id']
            queue.select_option('Reviewed')
            latest.get_by_role('button',name='Return to inbox').click()
            expect(latest).to_have_count(0)
            queue.select_option('Inbox')
            expect(latest).to_be_visible()
        # The second reviewer changes the record first. A stale click must not file it.
        old=items()['Separate inquiry']
        assert api.post(url+'/'+old['id']+'/filing',data=dict(version=old['version'],folder='Inbox')).ok
        with page.expect_response(lambda r:r.url.endswith('/filing')) as stale:
            rows.filter(has_text='Separate inquiry').get_by_role('button',name='Mark reviewed').click()
        assert stale.value.status==409
        expect(inbox.get_by_role('status')).to_contain_text('conversation changed')
        assert items()['Separate inquiry']['inbox_folder']=='Inbox'
        assert api.get(base+'/calendar/jobs').json()['jobs']==initial
        assert not errors,errors
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run',SEED+'\nuvicorn.run'),check)
