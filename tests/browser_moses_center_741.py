"""Exercise office intake using the real browser and an isolated PDS data directory."""
import secrets
from browser_quickbooks_batch_680 import ENV, run_fixture, sync_playwright, expect

password=secrets.token_urlsafe(24)
pin=str(secrets.randbelow(9000)+1000)
server=ENV+f'''from main import app
import uvicorn, sys
app.state.users_store.create_user(username='intakeqa',name='Intake Tester',email='tester@example.test',role='office_admin',password={password!r},pin={pin!r},active=True)
uvicorn.run(app,host='127.0.0.1',port=int(sys.argv[1]),log_level='warning')
'''


def check(base, chrome, _):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        ctx = browser.new_context()
        api = ctx.request
        assert not api.get(base+'/pds-moses-center/cases').ok
        for url,data in [('login',dict(username='intakeqa',password=password)),('login-pin',dict(pin=pin))]:
            assert api.post(base+'/auth/'+url,data=data).ok
        p=ctx.new_page()
        p.set_default_timeout(6500)
        p.goto(base+'/ui')
        p.locator('#navReceptionist').click()
        p.get_by_role('button',name='Add email',exact=True).click()
        p.get_by_label('From',exact=True).fill('Fixture Customer <office@example.test>')
        p.get_by_label('Subject',exact=True).fill('Work order for review')
        p.get_by_label('Original email').fill('Please accept the work order. Need help at 100 Example Way.')
        p.get_by_role('button',name='Add for review').click()
        expect(p.get_by_label('Jobsite')).to_have_value('100 Example Way')
        p.get_by_label('Office note').fill('Internal only')
        p.get_by_role('button',name='Approve job',exact=True).click()
        expect(p.get_by_role('button',name='Reopen',exact=True)).to_be_visible()
        row=api.get(base+'/pds-moses-center/cases').json()['items'][0]
        assert row['state']=='Approved' and row['job_id'] and row['acceptance']
        print('Verified manual intake, source review, acceptance flag and approved job in browser.')
        browser.close()


if __name__=='__main__':
    run_fixture(server,check)
