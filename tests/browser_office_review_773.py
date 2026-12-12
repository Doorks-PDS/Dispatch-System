"""Verify the dashboard, source order, and saved reply through actual SDC controls."""
import re
from playwright.sync_api import expect, sync_playwright
from network_office_review_773 import server, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


def check(base, chrome, _):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1365,'height':900})
        api=ctx.request
        for path,data in [('/auth/login',dict(username='documentqa',password=TEST_PASSWORD)),('/auth/login-pin',dict(pin=TEST_PIN)),('/platforms/switch',dict(platform='sdc'))]:
            assert api.post(base+path,data=data).ok
        page=ctx.new_page();page.set_default_timeout(9000)
        page.goto(base+'/ui')
        dash=page.locator('.sdc-dashboard-finances')
        expect(dash.get_by_role('button',name='Net order sales')).to_contain_text('$2,400.00')
        dash.get_by_role('button',name='Month',exact=True).click()
        dash.get_by_label('Month',exact=True).fill('2025-11')
        expect(dash.get_by_role('button',name='Net order sales')).to_contain_text('$1,200.00')
        expect(dash.get_by_role('button',name='Recorded expenses')).to_contain_text('$0.00')
        dash.get_by_role('button',name='Year',exact=True).click();dash.get_by_label('Year',exact=True).fill('2026')
        expect(dash.get_by_role('button',name='Recorded expenses')).to_contain_text('$38.40')
        dash.get_by_role('button',name='Date range').click()
        dash.get_by_label('From',exact=True).fill('2026-12-01');dash.get_by_label('Through').fill('2026-12-02')
        expect(dash.get_by_role('button',name='Recorded expenses')).to_contain_text('$38.40')
        dash.get_by_role('button',name='Net order sales').click()
        expect(page.locator('#sdcAccountFrom')).to_have_value('2026-12-01')
        expect(page.locator('#sdcAccountTo')).to_have_value('2026-12-02')
        expect(page.locator('#sdcAccountMetrics')).to_contain_text('1,200.00')
        page.locator('#sdcOfficeNav').get_by_role('button',name='Atlas Center',exact=True).click()
        hub=page.get_by_role('dialog',name='Atlas Center',exact=True)
        hub.get_by_role('button',name='FW: Shop00 order SD-1000 update',exact=False).click()
        ticket=page.get_by_role('dialog',name='Atlas ticket',exact=True)
        ticket.get_by_role('button',name='Review suggested reply').click()
        expect(ticket.get_by_label('Reply',exact=True)).to_have_value(re.compile('QA1000XYZ'))
        expect(ticket.get_by_role('button',name='Approve and send')).to_be_disabled()
        ticket.get_by_label('Reply',exact=True).fill('Our shop checked your order. Your doors have shipped.')
        ticket.get_by_role('button',name='Save reply draft').click()
        expect(ticket.get_by_role('button',name='Approve and send')).to_be_enabled()
        ticket.get_by_role('button',name='Close',exact=True).click()
        hub.get_by_role('button',name='FW: Shop00 order SD-1000 update',exact=False).click()
        ticket.get_by_role('button',name='Review saved reply').click()
        expect(ticket.get_by_label('Reply',exact=True)).to_have_value('Our shop checked your order. Your doors have shipped.')
        ticket.get_by_role('button',name='Close',exact=True).click()
        hub.get_by_role('button',name='FW: Shop00 order SD-1001 update',exact=False).click()
        ticket.get_by_role('button',name='Review suggested reply').click()
        ticket.get_by_role('button',name='Open related order').click()
        order=page.get_by_role('dialog',name='SDC order ticket')
        expect(order).to_contain_text('SD-1001');order.get_by_role('button',name='Close',exact=True).click()
        page.set_viewport_size({'width':390,'height':844});page.goto(base+'/ui')
        expect(dash.get_by_role('button',name='Net order sales')).to_be_visible()
        assert dash.evaluate('n=>n.scrollWidth<=n.clientWidth+1')
        dash.get_by_role('button',name='Date range').click()
        dash.get_by_label('From',exact=True).fill('2026-12-30');dash.get_by_label('Through').fill('2026-12-01')
        expect(dash.get_by_role('status')).to_contain_text('valid reporting period')
        expect(dash.get_by_role('button',name='Net order sales')).to_have_count(0)
        print('Dashboard month, year, range, accounting drill-through, source order, review, saved edits and mobile layout verified.')
        browser.close()


if __name__=='__main__':
    run_fixture(server,check)
