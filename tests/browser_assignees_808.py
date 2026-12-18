"""Search active office names without overriding existing assignment rules."""
from playwright.sync_api import sync_playwright, expect
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture

SEED = """
for i,(name,role,active) in enumerate([('Jamie West','office',True), ('Jamie North','office_admin',True),
        ('Jamie Field','tech',True),('Jamie Away','office',False)]):
    s.users_store.create_user(username='fixture'+str(i),name=name,role=role,active=active,
                              email=f'user{i}@office.test',password=%r,pin=%r)
""" % (TEST_PASSWORD, TEST_PIN)


def check(base,chrome,screens):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1250,'height':860},has_touch=True)
        api=ctx.request
        for path,body in [('login',{'username':'documentqa','password':TEST_PASSWORD}),('login-pin',{'pin':TEST_PIN})]:
            assert api.post(base+'/auth/'+path,data=body).ok
        errors=[]
        page=ctx.new_page()
        page.on('pageerror',lambda err:errors.append(str(err)))
        page.set_default_timeout(14000)
        for kind,width in [('dispatch',1250),('sales_lead',390)]:
            name='Example office '+kind
            response=api.post(base+'/calendar/jobs',data=dict(customer=name,address='12 Test St',kind=kind,date='2026-12-18'))
            assert response.ok
            key=response.json()['job']['id']
            url=base+'/calendar/jobs/'+key
            assert api.put(url,data=dict(quote_assigned_to='Document QA',invoice_assigned_to='Jamie West')).ok
            page.goto(base+'/ui')
            page.locator('#navAllJobs').evaluate('b=>b.click()')
            page.locator('.jobrow').filter(has_text=name).first.click()
            page.set_viewport_size(dict(width=width,height=860))
            ticket=page.locator('.drawer').last
            for label,field,expected in [('Quote Assigned To','quote_assigned_to','Document QA'),
                ('Invoice Assigned To','invoice_assigned_to','Jamie West')]:
                inp=ticket.get_by_role('combobox',name=label,exact=True)
                expect(inp).to_have_value(expected)
                inp.fill('jam')
                menu=ticket.get_by_role('listbox',name='Office staff')
                expect(menu.get_by_role('option')).to_have_text(['Jamie North','Jamie West'])
                assert api.get(url).json()['job'][field]==expected
                inp.press('Escape')
                expect(inp).to_have_value(expected)
                inp.fill('nor')
                choice=menu.get_by_role('option',name='Jamie North')
                expect(choice).to_be_visible()
                if screens and label.startswith('Quote'):
                    inp.evaluate("e=>e.scrollIntoView({block:'center'})")
                    page.screenshot(path=screens/f'staff-{width}.png')
                with page.expect_response(lambda r:r.url==url and r.request.method in ('PATCH','PUT')) as saved:
                    if width<500:choice.tap()
                    elif label.startswith('Quote'):choice.click()
                    else:inp.press('ArrowDown');inp.press('Enter')
                assert saved.value.ok
                expect(inp).to_have_value('Jamie North')
                assert api.get(url).json()['job'][field]=='Jamie North'
            ticket.get_by_role('button',name='Edit',exact=True).click()
            for f in ['ej_quote_assigned','ej_invoice_assigned']:
                control=page.locator('#'+f)
                control.fill('JW')
                page.get_by_role('option',name='Jamie West').click()
                expect(control).to_have_value('Jamie West')
            assert api.get(url).json()['job']['invoice_assigned_to']=='Jamie North'
        assert not errors,errors
        print('Assignment desktop, mobile taps, edit, undo, search and active role checks passed')
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run(',SEED+'\nuvicorn.run('),check)
