"""Exercise PDS office changes at phone widths and open each hub destination."""
import re
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_quickbooks_batch_680 import ENV, SEED, run_fixture, sync_playwright, expect

EXTRA = """
s.users_store.create_user(username='taylorqa',name='Taylor Fixture',role='office',email='taylor@example.test',password=fixture_password,pin=fixture_pin,active=True)
s.employees_store.create(dict(name='Taylor Fixture',role='office',active=True))
j=s.calendar_store.create_job(dict(customer='Fixture Coast',address='939 Sample Street',description='Repair the lobby closer',date='2026-12-07',status='Complete/Quote'))
f=s.calendar_store.add_completion_form(j['id'],dict(date='2026-12-07',time_in='07:00',time_out='08:00',technician_name='Taylor Fixture',tech_notes='Replaced the closer spring.',door_location='Main entrance',door_type='Man Door'))
s.calendar_store.update_job(j['id'],dict(status='Complete/Quote'))
s.door_logs_store.create(dict(customer='Fixture Coast',address=j['address'],door_location='Main entrance',history=[dict(job_id=j['id'],job_number=j['job_number'],source_type='completion_form',completion_form_id=f['id'],summary='Replaced the closer spring.')]))
with directory.connection(req) as db:
    directory.save_link(req,db,record,'suppliers','s1',dict(id='supplierqb',name='Coastal Door Distribution'),'')
"""


def check(base,chrome,screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport=dict(width=390,height=844))
        api=ctx.request
        for path,data in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+'/auth/'+path,data=data).ok
        p=ctx.new_page()
        p.set_default_timeout(20000)
        p.set_default_navigation_timeout(60000)
        expect.set_options(timeout=20000)
        errors=[];p.on('pageerror',lambda e:errors.append(str(e)))
        p.goto(base+'/ui')
        p.wait_for_function("document.body.dataset.platform==='pds'")
        def nav(selector):
            p.locator(selector).evaluate('b=>b.click()')
        drawer=p.locator('.drawer').last
        nav('#navDataCenter')
        bar=p.locator('.pds-data-center-month:visible')
        expect(bar.locator('div')).to_have_text(re.compile(r'\w+ 20\d\d'))
        for width in (320,390,430,768):
            p.set_viewport_size(dict(width=width,height=844))
            assert bar.evaluate("""el=>{const a=el.getBoundingClientRect(),b=el.children[1].getBoundingClientRect();
              return Math.abs((a.x+a.width/2)-(b.x+b.width/2))<1.5 && el.scrollWidth<=el.clientWidth+1}"""),(width,bar.evaluate("e=>[innerWidth,e.parentElement.dataset.tab,getComputedStyle(e).display,getComputedStyle(e).gridTemplateColumns,e.clientWidth,e.scrollWidth,...[...e.children].map(c=>[c.offsetLeft,c.offsetWidth])]"))
        p.set_viewport_size(dict(width=390,height=844))
        p.locator('[data-tab=payroll]').click()
        expect(p.get_by_label('Office PIN')).to_be_visible()
        p.get_by_role('button',name='Cancel',exact=True).click()
        nav('#navFormsTimeOff')
        actions=p.locator('.pds-timecard-actions .holiday-actions')
        rects=actions.get_by_role('button').evaluate_all('bs=>bs.map(b=>b.getBoundingClientRect().top)')
        assert len(rects)==3 and max(rects)-min(rects)<2
        actions.get_by_role('button',name='Moses').click()
        p.get_by_label('Time off dictation').fill('Taylor Fixture needs December 7 through December 9, use eight hours of PTO because family is visiting')
        p.get_by_role('button',name='Fill request').click()
        expect(p.locator('#tor_employee')).to_have_value('Taylor Fixture')
        expect(p.locator('#tor_pto_hours')).to_have_value('8')
        expect(p.locator('#tor_notes')).to_have_value('family is visiting')
        nav('#navDoorLogs')
        p.get_by_role('button',name='Moses opening intake').click()
        expect(p.get_by_label('Door intake notes')).to_be_visible()
        p.get_by_role('button',name='Fixture Coast 1 opening').click()
        expect(drawer).to_contain_text('939 Sample Street')
        drawer.get_by_role('button',name='Open completion form').click()
        expect(drawer).to_contain_text('Replaced the closer spring.')
        drawer.locator('.drawer-close').click()
        drawer.get_by_role('button',name='Open source job').click()
        source=p.locator('.drawer').filter(has=p.get_by_role('button',name=re.compile('Close Door History')))
        expect(source).to_contain_text('Fixture Coast')
        source.locator('.drawer-close').click()
        expect(drawer).to_contain_text('Main entrance')
        drawer.locator('.drawer-close').click()
        nav('#navDataCenter')
        p.locator('.pds-data-center-tabs').get_by_role('button',name='Employee Activity',exact=False).click()
        p.get_by_role('button',name='Pending team To-Dos',exact=False).click()
        drawer.get_by_role('button',name='Office estimates to review',exact=False).click()
        card=drawer.locator('article').filter(has=p.locator('.pds-work-kind.estimate')).filter(has_text='Fixture Coast')
        expect(card).to_contain_text('Repair the lobby closer')
        card.get_by_label('Assign Estimate').select_option(label='Taylor Fixture')
        card.get_by_role('button',name='Save changes').click()
        expect(card).to_have_count(0)
        drawer.locator('.drawer-close').click()
        drawer.get_by_role('button',name='Office invoices to review',exact=False).click()
        invoice=drawer.locator('article').filter(has=p.locator('.pds-work-kind.invoice')).filter(has_text='Fixture Coast')
        invoice.get_by_label('Job status').select_option('Done')
        invoice.get_by_role('button',name='Save changes').click()
        expect(invoice).to_have_count(0)
        drawer.locator('.drawer-close').click();drawer.locator('.drawer-close').click()
        p.set_viewport_size(dict(width=1280,height=900))
        for nav_id, cards in [('#navEstimateInvoice','#pdsBusinessCards'),('#navAccounting','#pdsAcctHubCards')]:
            nav(nav_id)
            if nav_id=='#navAccounting':
                p.get_by_label('Office PIN').fill(TEST_PIN);p.get_by_role('button',name='Unlock',exact=True).click()
            host=p.locator(cards);expect(host).to_be_visible()
            labels=host.locator('button>span:first-child>span:last-child').all_text_contents()
            assert len(labels)>=10,(cards,labels)
            for label in labels:
                host.get_by_text(label,exact=True).click()
                if label=='Draft Board':
                    panel=p.locator('#pdsMosesWorkQueue')
                    expect(panel).to_be_visible()
                    panel.get_by_role('button',name='Close ×').click()
                    continue
                if label=='Moses knowledge':
                    dialog=p.locator('dialog.assistant-center-sheet:modal')
                    expect(dialog).to_be_visible()
                    expect(dialog.get_by_label('Search bins and examples')).to_be_visible()
                    dialog.get_by_role('button',name='Close Moses Center').click()
                    expect(dialog).to_be_hidden()
                    continue
                if label=='Moses Center':
                    expect(p.locator('#workspaceTitle')).to_have_text('Moses Center')
                    expect(p.get_by_role('searchbox',name='Search this queue')).to_be_visible()
                    expect(p.get_by_role('button',name='Refresh inbox')).to_be_visible()
                expect(host).to_be_hidden()
                expect(p.locator('#workspaceBody')).not_to_contain_text('Loading accounting data…',timeout=15000)
                p.wait_for_load_state('networkidle')
                body=p.locator('#workspaceBody').inner_text().strip()
                assert len(body)>10 and not re.search(r'Loading accounting data…$|Internal Server Error|Traceback',body), (label,body)
                nav(nav_id)
                if nav_id=='#navAccounting':
                    p.get_by_label('Office PIN').fill(TEST_PIN);p.get_by_role('button',name='Unlock',exact=True).click()
                expect(host).to_be_visible()
            print('Opened:', ', '.join(labels),flush=True)
        po=next(r for r in api.get(base+'/pds-quickbooks/purchase-orders').json()['purchase_orders'] if r['number']=='PO-00681')
        scope=api.get(base+'/pds-quickbooks/status').json()['desktop']['company_scope']
        outcome=api.post(base+'/pds-quickbooks/prepare-batch',data=dict(confirm=True,company_scope=scope,documents=[
            dict(kind='supplier_po',number=po['number'],fingerprint=po['fingerprint'],without_email=not po['ready'])]))
        assert outcome.ok,outcome.text()
        nav('#navQuickBooks')
        p.locator('[data-qbh-tab=purchase-orders]').click()
        p.locator('#qbhPORows').get_by_role('button',name='Review for QuickBooks').click()
        p.get_by_role('button',name='Create item in QuickBooks').click()
        p.get_by_label('Doorks item type').select_option('quote')
        expect(p.get_by_text('QuickBooks type · Non-inventory Part')).to_be_visible()
        p.get_by_label('QuickBooks item name',exact=True).fill('Test quoted hinge')
        p.get_by_label('Sales income account',exact=True).filter(visible=True).fill('Sales')
        p.get_by_label('Purchase expense account',exact=True).filter(visible=True).fill('COGS')
        with p.expect_response(lambda r:r.request.method=='POST' and r.url.endswith('/create-item')) as created:
            p.get_by_role('button',name='Approve item for next sync').click()
        assert created.value.ok and created.value.json().get('request_id')
        expect(p.locator('#qbhPORows')).to_contain_text('Saved in Doorks · Waiting for QuickBooks to confirm Test quoted hinge')
        assert not errors,errors
        browser.close()


if __name__=='__main__':
    run_fixture(ENV+f"fixture_password={TEST_PASSWORD!r}\nfixture_pin={TEST_PIN!r}\nos.environ.update(DOORKS_ACCOUNTING_PIN=fixture_pin,PDS_OFFICE_REPORT_PIN=fixture_pin)\n"+SERVER.replace('uvicorn.run',SEED.replace("dict(item='Trip Charge',rate=50","dict(item='Q-692',rate=50")+EXTRA+'\nuvicorn.run'),check)
