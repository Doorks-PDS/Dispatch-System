"""Check the tracking line on the actual Open Work card and job drawer."""
from playwright.sync_api import expect, sync_playwright
from browser_moses_office_662 import run_fixture
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN

SEED = """
import json
from pathlib import Path
shipment_job=s.calendar_store.create_job(dict(customer='Shipment fixture',date='2026-12-14',status='Parts on Order'))
folder=Path(s.data_dir)/'pds_purchase_orders'
folder.mkdir(exist_ok=True)
(folder/'records.json').write_text(json.dumps([dict(id='order',job_id=shipment_job['id'],po_number='PO-12345',tracking_number='123456789012',shipment_notices={'123456789012':{'carrier':'fedex'}},arrival_date='2026-12-18')]))
"""


def check(base, chrome, _):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx = browser.new_context(viewport={'width':1440, 'height':720})
        assert ctx.request.post(base+'/auth/login', data=dict(username='documentqa',password=TEST_PASSWORD)).ok
        assert ctx.request.post(base+'/auth/login-pin', data=dict(pin=TEST_PIN)).ok
        page = ctx.new_page()
        page.goto(base+'/ui')
        rail = page.locator('.pds-rail-shipment').first
        expect(rail).to_contain_text("Expected Dec 18, 2026")
        expect(rail.get_by_role('link')).to_have_attribute('href','https://www.fedex.com/fedextrack/?trknbr=123456789012')
        footer=rail.locator('..').locator('.pds-work-footer')
        expect(footer.get_by_role('button',name='Move to Dispatch')).to_be_visible()
        quick=rail.locator('..').get_by_role('button',name='Moses Quick Read')
        expect(quick).to_be_visible()
        assert quick.bounding_box()['y'] < footer.bounding_box()['y']
        expect(footer.locator('button')).to_have_count(1)
        page.locator('#navAllJobs').click()
        page.locator('.jobrow').filter(has_text='Shipment fixture').first.click()
        ticket=page.locator('.pds-job-shipment').last
        expect(ticket).to_be_in_viewport()
        expect(ticket).to_contain_text('PO-12345')
        sidebar=page.locator('#pdsSidebar')
        assert sidebar.evaluate('e=>e.scrollHeight>e.clientHeight')
        for button in sidebar.locator('.navbtn:visible').all():
            button.scroll_into_view_if_needed()
            assert button.evaluate('e=>{const b=e.getBoundingClientRect(),p=e.closest(".panel").getBoundingClientRect();return b.top>=p.top-1 && b.bottom<=p.bottom+1}')
        expect(page.locator('.drawer-close').last).to_be_in_viewport()
        if _:
            page.screenshot(path=str(_/'shipment-desktop.png'))
        browser.close()
        print('Passed Open Work and job ticket tracking display.')


if __name__ == '__main__':
    run_fixture(SERVER.replace('uvicorn.run', SEED+'\nuvicorn.run'), check)
