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
(folder/'records.json').write_text(json.dumps([dict(id='order',job_id=shipment_job['id'],po_number='PO-12345',tracking_number='TRACK12345',arrival_date='2026-12-18')]))
"""


def check(base, chrome, _):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx = browser.new_context(viewport={'width':1440, 'height':900})
        assert ctx.request.post(base+'/auth/login', data=dict(username='documentqa',password=TEST_PASSWORD)).ok
        assert ctx.request.post(base+'/auth/login-pin', data=dict(pin=TEST_PIN)).ok
        page = ctx.new_page()
        page.goto(base+'/ui')
        label = 'PO-12345 · Tracking TRACK12345 · Expected Dec 18, 2026'
        expect(page.locator('.pds-rail-shipment').first).to_have_text(label)
        page.locator('#navAllJobs').evaluate('b=>b.click()')
        page.locator('.jobrow').filter(has_text='Shipment fixture').first.click()
        expect(page.locator('.pds-job-shipment').last).to_have_text(label)
        browser.close()
        print('Passed Open Work and job ticket tracking display.')


if __name__ == '__main__':
    run_fixture(SERVER.replace('uvicorn.run', SEED+'\nuvicorn.run'), check)
