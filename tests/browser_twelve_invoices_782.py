"""Exercise a single office selection with twelve distinct completed jobs."""
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture

SEED = """
from app.services import pds_moses_batch as board
board.qb_link=lambda *_: {"list_id":"fixture"}
for index in range(12):
    name=f"Invoice fixture {index:02}"
    account=s.crm_store.create_customer({"company_name":name})
    s.crm_store.confirm_billing_email(account["id"],"",f"ap{index}@example.test")
    job=s.calendar_store.create_job(dict(customer=name,customer_id=account["id"],date="2026-12-12"))
    s.calendar_store.update_job(job["id"],dict(status="Complete"))
    s.calendar_store.add_completion_form(job["id"],dict(form_kind="completion",date="2026-12-12",technician_name="Field A",time_in="09:00",time_out="10:00",door_type="Storefront",tech_notes=f"Installed brush seal at entrance {index+100}. Tested closing and latching.",parts_used='One brush seal'))
"""

def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1440,'height':900})
        assert ctx.request.post(base+'/auth/login',data=dict(username='documentqa',password=TEST_PASSWORD)).ok
        assert ctx.request.post(base+'/auth/login-pin',data=dict(pin=TEST_PIN)).ok
        page=ctx.new_page()
        page.goto(base+'/ui')
        page.locator('#workspaceMosesBubble').click()
        page.locator('#mosesActionCenterBtn').click()
        page.locator('button[data-moses-tab="invoice"]').click()
        board=page.locator('section.billing-board[data-moses-tab="invoice"]')
        board.get_by_role('switch',name='Select all').check()
        board.get_by_role('button',name='Prepare drafts').click()
        page.get_by_role('dialog',name='Confirm invoice drafts').get_by_role('button',name='Continue').click()
        cards=page.locator('#pdsMosesWorkQueue section.billing-board article')
        expect(cards).to_have_count(12,timeout=45000)
        rows=ctx.request.get(base+'/moses-action-center/pds/billing-board').json()['rows']
        for index in range(12):
            row=next(r for r in rows if r['customer']==f'Invoice fixture {index:02}')
            assert row['draft'] and not row['number']
            card=cards.filter(has_text=row['customer'])
            card.get_by_role('button',name='Open invoice').click()
            work=page.locator('#doc_work').input_value()
            assert 'brush seal' in work.lower() and f'entrance {index+100}' in work,work
            assert 'service the other' not in work.lower() and 'other installation' not in work.lower()
            print(row['customer'],work,flush=True)
            page.get_by_role('button',name='Save board draft').click()
            expect(page.locator('#doc_work')).to_be_hidden()
        browser.close()

if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run',SEED+'\nuvicorn.run'),check)
