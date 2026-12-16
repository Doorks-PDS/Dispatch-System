"""Receipt evidence, navigation and course inquiries in the actual application."""
import re

from playwright.sync_api import expect, sync_playwright
from browser_moses_office_662 import run_fixture
from network_office_review_773 import server, TEST_PASSWORD, TEST_PIN


def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1280,'height':900})
        api=ctx.request
        page=ctx.new_page()
        page.set_default_timeout(9000)
        for width in (1280,390):
            page.goto(base+'/software/learning')
            page.set_viewport_size({'width':width,'height':870})
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
            expect(page.get_by_role('heading',level=1)).to_be_visible()
            page.get_by_role('link',name='Request terms').click()
            expect(page.locator('[name=package]')).to_have_value('Agency licensing')
            page.go_back()
            page.locator('#learning').scroll_into_view_if_needed()
            page.screenshot(path='/tmp/atlas-learning-785-'+str(width)+'.png')
        page.get_by_role('link',name='Request terms').click()
        page.get_by_label('Your name').fill('Training Reviewer')
        page.get_by_label('Business name').fill('Example Testing')
        page.get_by_label('Email',exact=True).fill('learner@example.test')
        page.get_by_role('button',name='Send inquiry',exact=True).click()
        expect(page.locator('#inquiry-reference')).to_have_text(re.compile('.+'))
        for path,data in [('/auth/login',dict(username='documentqa',password=TEST_PASSWORD)),('/auth/login-pin',dict(pin=TEST_PIN)),('/platforms/switch',dict(platform='sdc'))]:
            assert api.post(base+path,data=data).ok
        leads=api.get(base+'/api/software/inquiries').json()
        assert any(r['package']=='Agency licensing' for r in leads['items'])
        page.set_viewport_size({'width':1280,'height':900})
        statement=api.post(base+'/document-vault/sdc',multipart={'document_type':'statement','file':{'name':'card.csv','mimeType':'text/csv','buffer':
          b'Date,Description,Card Member,Account #,Amount,Appears On Your Statement As,Category\n12/02/2026,Tool store,Buyer,-12345,10.00,Tool store,Merchandise\n'}})
        assert statement.ok
        page.goto(base+'/ui')
        page.get_by_role('button',name='Accounting Hub',exact=True).click()
        page.get_by_role('button',name=re.compile('Spending|Expenses')).first.click()
        page.get_by_role('button',name=re.compile('Upload receipt')).click()
        form=page.locator('#dvForm')
        form.locator('[name=file]').set_input_files({'name':'receipt.txt','mimeType':'text/plain','buffer':
            b'Vendor: Tool store\nDate: 2026-12-02\nCity: Example City\nBolts 9.00\nSales tax 0.60\nRound-up 0.40\nTotal 10.00\nCard: Amex ending 2345'})
        form.get_by_role('button',name='Save Document').click()
        page.get_by_role('button',name='Receipt details and matches').click()
        drawer=page.get_by_role('dialog',name='Receipt & purchasing details')
        for term in ['Example City','9.00','Bolts','0.40','0.60','ending 2345']:
            expect(drawer).to_contain_text(term)
        drawer.get_by_role('button',name='Correct receipt').click()
        review=page.get_by_role('dialog',name='Correct receipt')
        review.get_by_label('City',exact=True).fill('Verified City')
        review.get_by_role('button',name='Save verified details').click()
        expect(drawer).to_contain_text('Verified City')
        drawer.get_by_role('button',name='View statement charge').click()
        charges=page.get_by_role('dialog',name='Statement charges')
        expect(charges).to_contain_text('Receipt matched')
        charges.get_by_role('button',name='Receipt details').click()
        detail=page.get_by_role('dialog',name='Receipt & purchasing details').last
        expect(detail).to_contain_text('Bolts')
        detail.get_by_role('button',name='Open expense').click()
        expect(page.get_by_role('button',name='Save expense',exact=True)).to_be_visible()
        page.get_by_role('button',name='Cancel',exact=True).last.click()
        page.get_by_role('button',name='Business Hub',exact=True).click()
        page.get_by_role('button',name=re.compile('Atlas Learning checkout')).click()
        settings=page.get_by_role('dialog',name='Atlas Learning checkout')
        expect(settings.get_by_label('Install the course handoff ZIP')).to_be_visible()
        expect(settings.get_by_role('link',name='Open My learning')).to_have_attribute('href','/learning')
        shopper=browser.new_context()
        public=shopper.new_page();public.goto(base+'/software/learning')
        expect(public.locator('.learning-options article')).to_have_count(9)
        expect(public.get_by_role('link',name='My learning')).to_have_attribute('href','/learning')
        print('Passed anonymous desktop/mobile learning selection, saved inquiry, signed-in receipt upload, item/tax/round-up display, charge → receipt → expense navigation.')
        browser.close()


if __name__=='__main__':run_fixture(server,check)
