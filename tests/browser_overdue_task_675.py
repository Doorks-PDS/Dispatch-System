"""Make a Thursday pickup, open its memo at phone width, then finish it."""
from uuid import uuid4
from playwright.sync_api import sync_playwright
from browser_calendar_664 import SERVER
from browser_moses_office_662 import run_fixture

SERVER=SERVER.replace('uvicorn.run(', """from app.routers import pds_calendar_queue
from datetime import date
pds_calendar_queue.office_today=lambda: date(2026,12,4)
uvicorn.run(""")


def check(base,chrome,screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':390,'height':844})
        http=ctx.request
        assert http.post(base+'/auth/login',data=dict(username='officerailqa',password='localtest-only-662')).ok
        assert http.post(base+'/auth/login-pin',data={'pin':'8341'}).ok
        path=base+'/pds-scheduling/paperwork/tasks'
        title='Pick up Combo order'
        text='Collect the hardware from the counter.\nCheck the PO before leaving.'
        result=http.post(path,data=dict(id=str(uuid4()),title=title,notes=text,date='2026-12-03'))
        assert result.ok,result.text()
        page=ctx.new_page()
        page.goto(base+'/ui')
        page.get_by_placeholder('Customer, street or reference').fill('Combo')
        page.get_by_role('button',name=title,exact=True).click()
        dialog=page.get_by_role('dialog',name='Saved task')
        assert dialog.get_by_text(text,exact=True).is_visible()
        assert dialog.evaluate("e=>parseFloat(getComputedStyle(e).paddingLeft)>=16 && e.scrollWidth<=e.clientWidth")
        dialog.get_by_role('button',name='Edit',exact=True).click()
        editor=page.get_by_role('dialog',name='Calendar task')
        memo=editor.get_by_label('Instructions')
        assert memo.input_value()==text
        assert memo.evaluate("e=>parseFloat(getComputedStyle(e).paddingLeft)>=10 && parseFloat(getComputedStyle(e).paddingRight)>=10")
        editor.get_by_role('button',name='Cancel',exact=True).click()
        with page.expect_response(lambda r:'/complete?' in r.url) as saved:
            dialog.get_by_role('button',name='Mark complete').click()
        assert saved.value.ok
        assert http.get(base+'/pds-scheduling/calendar-queue',params={'q':'Combo','kind':'task'}).json()['total']==0
        browser.close()

if __name__=='__main__':
    run_fixture(SERVER,check)
