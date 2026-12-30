"""Check Employee Activity in a disposable UI with simulated provider checks only."""
from datetime import datetime
from zoneinfo import ZoneInfo

from playwright.sync_api import expect, sync_playwright
from browser_field_scope_797 import login
from browser_moses_office_662 import FIXTURE_SERVER, run_fixture
from browser_moses_roles_695 import SEED


ACTIVITY = """
import json
from datetime import datetime
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo
from app.services import delivery_observations
root = Path(s.data_dir)
month = datetime.now(ZoneInfo('America/Los_Angeles')).strftime('%Y-%m')
stamp = month + '-01T19:00:00Z'
index = s.documents_store.index_path
data = json.loads(index.read_text())
receipts = []
for number, customer, status in [
        ('RE00825','North Entrance','delivered'), ('RE00826','Saved Property',''),
        ('JS00825','Office Fixture','bounced')]:
    kind = 'estimate' if number.startswith('RE') else 'invoice'
    job = s.calendar_store.create_job(dict(customer=customer, date=month+'-01',status='Quote Sent'))
    fields = dict(number=number, customer=customer, job_id=job['id'], job_number=job['job_number'],
                  filename=number+'.pdf')
    data['items'].append(dict(fields, type=kind, platform='pds', created_at=stamp,
                         completed_by='Casey Example', items=[dict(description='Hinge', qty=1, rate=915.45)]))
    if status:
        ref = str(uuid4())
        delivery_observations.remember(root, ref, status)
        receipts.append(dict(id=uuid4().hex, state='sent', completed_at=stamp, provider_message_id=ref,
                             snapshot=dict(fields, workspace='pds', kind=kind)))
index.write_text(json.dumps(data))
(root/'moses_pds_document_delivery_actions.json').write_text(json.dumps(receipts))
"""


def check(base, chrome, screenshots):
    month = datetime.now(ZoneInfo('America/Los_Angeles')).strftime('%Y-%m')
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        for role in ('office', 'office_admin', 'tech'):
            field = role == 'tech'
            ctx = browser.new_context(viewport={'width': 390 if field else 1280,'height': 900})
            login(ctx, base, role)
            api = ctx.request
            for path in ('/pds-office-reports/employee-activity', '/moses-pds-email/activity'):
                res = api.get(base + path + '?month=' + month)
                assert res.status == (403 if field else 200), (role, path, res.text())
            page = ctx.new_page()
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(base + '/ui')
            if role == 'office':
                page.route('**/moses-pds-email/activity?month=*',
                           lambda route: route.fulfill(status=503, json={'detail':'Fixture unavailable'}), times=1)
            page.locator('#navDataCenter').evaluate('b => b.click()')
            center = page.locator('.pds-data-center')
            month_bar = center.locator('.pds-data-center-month')
            next_month = month_bar.get_by_role('button', name='Next month')
            expect(next_month).to_be_disabled()
            employee = center.get_by_role('button', name='Employee Activity', exact=True)
            if field:
                expect(center).to_contain_text('My productivity')
                employee.click()
                expect(center).to_contain_text('My employee activity')
                res = api.get(base + '/pds-office-reports/my-activity?month=' + month)
                assert res.ok and res.json()['documents'] == 0
                for text in ('Casey Example', 'JS00825', 'RE00825', '915.45', 'Office Fixture'):
                    assert text not in res.text() and text not in center.inner_text()
            else:
                if role == 'office':
                    alert = center.get_by_role('alert')
                    expect(alert).to_contain_text('Unable to load productivity')
                    alert.get_by_role('button', name='Retry').click()
                expect(center.locator('.jobrow').filter(has_text='North Entrance')).to_have_count(1)
                expect(center.locator('.jobrow').filter(has_text='Saved Property')).to_have_count(0)
                expect(center.locator('.label').filter(has_text='Quote Sent').locator('..').locator('> div').nth(1)).to_have_text('1')
                expect(center.locator('.label').filter(has_text='Estimates created').locator('..').locator('> div').nth(1)).to_have_text('2')
                if role == 'office_admin':
                    page.route('**/pds-office-reports/employee-activity?month=*',
                               lambda route: route.fulfill(status=503, json={'detail':'Fixture unavailable'}), times=1)
                employee.click()
                if role == 'office_admin':
                    center.get_by_role('button', name='Retry activity report').click()
                for key in ('estimates_sent','invoices_sent','saved_unconfirmed'):
                    expect(center.locator(f'[data-metric="{key}"] strong')).to_have_text('1')
                center.locator('[data-employee="Casey Example"]').click()
                rows = page.locator('.document-activity-item')
                expect(rows).to_have_count(3)
                expect(rows.filter(has_text='JS00825')).to_contain_text('Bounced')
                expect(rows.filter(has_text='RE00825')).to_contain_text('Delivered to recipient mail server')
                expect(rows.filter(has_text='RE00826')).to_contain_text('Saved / send not confirmed')
                page.locator('.drawer-close').last.click()
            label = month_bar.locator('> div')
            initial = label.inner_text()
            assert initial
            month_bar.get_by_role('button', name='Previous month').click()
            expect(label).not_to_have_text(initial)
            expect(next_month).to_be_enabled()
            next_month.click()
            expect(label).to_have_text(initial)
            expect(next_month).to_be_disabled()
            if field:
                expect(center).to_contain_text('My employee activity')
            else:
                expect(center.locator('[data-employee="Casey Example"]')).to_be_visible()
            if screenshots:
                page.screenshot(path=str(screenshots / ('activity-' + role + '.png')))
            assert not errors, (role, errors)
            print(role, 'monthly activity OK')
            ctx.close()
        browser.close()


if __name__ == '__main__':
    run_fixture(FIXTURE_SERVER.replace('uvicorn.run', SEED + ACTIVITY + '\nuvicorn.run'), check)
