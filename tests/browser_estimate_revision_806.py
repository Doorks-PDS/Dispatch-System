"""Real proposal editing with a temporary office and no external services or delivery."""
from playwright.sync_api import expect, sync_playwright

from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


def check(base, chrome, _):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        context = browser.new_context(viewport={'width': 1220, 'height': 850})
        api = context.request
        for endpoint,data in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+'/auth/'+endpoint, data=data).ok
        lines = [dict(code='H-1',description='Hinge',qty=4,rate=10,kind='part',taxable=True),
                 dict(code='P-2',description='Pivot',qty=2,rate=20,kind='part',taxable=True),
                 dict(code='P-3',description='Pivot',qty=1,rate=15,kind='part',taxable=True),
                 dict(code='LABOR',description='Installation',qty=1,rate=100,kind='labor',taxable=False)]
        doc = api.post(base+'/documents/estimate', data=dict(number='RE00806',completed_by='Office Tester',
            terms='Net 30', customer='Review Fixture', work='Repair entry', items=lines, tax_rate=0))
        assert doc.ok, doc.text()

        def saved():
            return api.get(base+'/documents?type=estimate').json()['items'][0]
        initial = saved()
        page = context.new_page()
        page.set_default_timeout(7000)
        errors=[]
        page.on('pageerror',lambda err:errors.append(str(err)))
        page.route('**/data/parts?**',lambda route:route.fulfill(json={'items':[
            dict(id='new',Item='C-4',Description='Closer',Price=50)]}))
        page.goto(base+'/ui')
        assert page.evaluate("""() => {
            const host=document.createElement('section');
            document.body.append(host);
            const before=host.previousElementSibling;
            window.PdsEstimateRevision.attach(host,{locked:true, instruction:'Remove all parts'});
            const unchanged=host.previousElementSibling===before;
            host.remove();
            return unchanged;
        }""")
        page.locator('#navEstimateInvoice').evaluate('b=>b.click()')
        page.locator('#pdsBusinessCards').get_by_text('Estimates',exact=True).click()
        page.get_by_role('button',name='Edit',exact=True).first.click()
        page.locator('summary').filter(has_text='Revise estimate').click()
        request = page.get_by_label('What changed on site?')
        review = page.get_by_role('button',name='Review changes',exact=True)
        preview = page.get_by_role('button',name='Preview revised price',exact=True)
        apply = page.get_by_role('button',name='Apply to estimate draft',exact=True)

        def prepare(message):
            request.fill(message)
            review.click()
            expect(review).to_be_enabled()

        for message in ['Add 2 H-1 and maybe remove P-2.', 'Revise RE00700: remove H-1', 'Double H-1 and send it.']:
            prepare(message)
            expect(preview).to_have_count(0)
        for message in ['Increase H-1 from 2 to 6', 'Remove 5 H-1', 'Increase P-2 to 1', 'Double Pivot']:
            prepare(message)
            preview.click()
            expect(apply).to_have_count(0)
        prepare('Increase H-1 by 2')
        preview.click()
        expect(page.locator('h4').filter(has_text='Current $')).to_contain_text('Revised $215.00')
        request.fill('Set H-1 to 2')
        expect(apply).to_have_count(0)
        review.click()
        preview.click()
        expect(page.locator('h4').filter(has_text='Current $')).to_contain_text('Revised $175.00')

        prepare('Remove a H-1, double P-2, remove P-3, add two C-4 and set labor to 2 hours')
        preview.click()
        expect(page.locator('h4').filter(has_text='Current $')).to_contain_text('Revised $410.00')
        assert saved()==initial
        apply.click()
        expect(page.locator('#doc_total')).to_contain_text('410.00')
        assert saved()==initial, 'Editing a draft must not replace the saved estimate.'
        assert not errors,errors
        browser.close()


if __name__ == '__main__':
    run_fixture(SERVER, check)
