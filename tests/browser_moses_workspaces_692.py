"""Exercise native chat workspaces, tickets, drawer return and daily stop ordering on a phone."""
from browser_moses_office_662 import FIXTURE_SERVER, run_fixture, sync_playwright
from playwright.sync_api import expect

SEED = """
import os
os.environ['DOORKS_ACCOUNTING_PIN']='1234'
s.users_store.create_user(username='routeqa',name='Route Technician',role='tech',email='route@example.test',password='localtest-only-662',pin='8342',active=True)
employee=s.employees_store.create(dict(name='Route Technician',role='tech',active=True))
for i in (1,2):
    job=s.calendar_store.create_job(dict(customer='Fixture Alexandria',date='2026-12-07',address='4040 Town Center Dr',description='Entrance '+str(i)))
    s.calendar_store.update_job(job['id'],dict(status='Scheduled',assigned_employee_ids=[employee['id']],assignment_tentative=False,published_stop_order=str(i)))
"""

SCREENS=[
    ("estimates","Estimates"),("invoices","Invoices"),("purchase orders","Purchase Orders"),
    ("parts list","Parts List"),("suppliers","Supplier"),("customers","Customer"),
    ("document library","Document"),("door records","Door"),("receipts","Receipt"),
    ("time card","Time Card"),("time off requests","Time Off"),("accounts receivable","Receivable"),
    ("accounts payable","Payable"),("supplier bills","Supplier"),("tax report","Tax"),
    ("QuickBooks hub","QuickBooks"),("receptionist","Refresh inbox"),("technical library","Technical"),
]


def check(base,chrome,screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={"width":390,"height":844})
        for path,data in [('login',dict(username='officeqa',password='localtest-only-662')),('login-pin',dict(pin='8341'))]:
            assert ctx.request.post(base+'/auth/'+path,data=data).ok
        p=ctx.new_page();p.set_default_timeout(11000)
        errors=[];p.on('pageerror',lambda e:errors.append(str(e)))
        p.goto(base+'/ui');p.locator('#workspaceMosesBubble').click()
        panel=p.locator('#workspaceMosesPanel')
        def turn(text):
            panel.locator('#mosesChatMessage').fill(text)
            with p.expect_response(lambda r:r.url.endswith('/doorks-assistant/chat')) as resp:
                panel.get_by_role('button',name='Send message',exact=True).click()
            assert resp.value.ok,resp.value.text()
            return resp.value.json()
        reply=turn('Get the Fixture Alexandria job for 40-40 Town Center Drive')
        assert len(reply['ticket_view']['cards'])==2
        card=panel.locator('.moses-dispatch-ticket').last
        card.locator('summary').click()
        card.get_by_role('button',name='Open job ticket').click()
        drawer=p.locator('[data-moses-chat-ticket]');expect(drawer).to_be_visible()
        drawer.locator('.drawer-close').click()
        expect(card.get_by_role('button',name='Use this ticket')).to_be_visible()
        with p.expect_response(lambda r:r.url.endswith('/doorks-assistant/chat')):
            card.get_by_role('button',name='Use this ticket').click()
        expect(panel).to_contain_text('Which day')
        turn('cancel')
        turn('Show me the daily schedule for Monday, December 7')
        board=panel.locator('.moses-inline-schedule').last
        stop=board.locator('details').filter(has_text='Route Technician').filter(has_text='Entrance 2')
        stop.locator('summary .moses-ticket-scope').click()
        stop.get_by_role('button',name='Move earlier').click()
        expect(board.locator('.moses-route-preview li')).to_have_count(2)
        with p.expect_response(lambda r:'/route-order' in r.url and r.request.post_data_json.get("approval")) as rep:
            board.get_by_role('button',name='Save stop order').click()
        assert rep.value.json()['saved']
        expect(board.locator('details').filter(has_text='Route Technician').first).to_contain_text('Entrance 2')
        print('Mobile ticket selection, drawer return, and route reorder passed',flush=True)
        for key,heading in SCREENS:
            response=turn('Open '+key+' in chat')
            assert response['workspace_card'],key
            shell=panel.locator('.moses-native-workspace').last
            frame=shell.frame_locator('iframe')
            if key in {'accounts receivable','accounts payable','supplier bills','tax report'}:
                frame.get_by_label('Office PIN').fill('1234')
                frame.get_by_role('button',name='Unlock',exact=True).click()
            from re import compile,I
            content='body' if key=='technical library' else '#workspaceBody'
            expect(frame.locator(content)).to_contain_text(compile(heading,I))
            if key=='receptionist':
                expect(frame.locator('#workspaceTitle')).to_have_text('Moses Center')
                expect(frame.locator('[data-moses-inbox]')).to_be_visible()
            expect(frame.locator('#pdsBusinessCards')).not_to_be_visible()
            expect(frame.locator('#pdsAcctHubCards')).not_to_be_visible()
            expect(frame.locator('#workspaceMosesBubble')).not_to_be_visible()
            if key=='time card':
                frame.locator('textarea:visible').first.fill('Unsaved chat fixture')
                shell.get_by_role('button',name='Expand workspace').click()
                expect(frame.locator('textarea:visible').first).to_have_value('Unsaved chat fixture')
                shell.get_by_role('button',name='Back to chat').click()
                expect(frame.locator('textarea:visible').first).to_have_value('Unsaved chat fixture')
            p.once('dialog',lambda d:d.accept()) if key in {'accounts receivable','accounts payable','supplier bills','tax report','time card'} else None
            shell.get_by_role('button',name='Close workspace').click()
            expect(shell.locator('iframe')).to_have_count(0)
            print('Opened native '+key,flush=True)
        assert not errors,errors
        browser.close()


if __name__=='__main__':
    run_fixture(FIXTURE_SERVER.replace('uvicorn.run',SEED+'\nuvicorn.run'),check)
