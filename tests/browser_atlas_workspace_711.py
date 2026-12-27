"""Check the Atlas identity, SDC navigation and linked business records at both viewport sizes."""
import re
from browser_business_matrix_710 import SERVER
from browser_moses_office_662 import run_fixture
from playwright.sync_api import sync_playwright

EXTRA="""
from app.routers import workspaces as w
from types import SimpleNamespace
r=SimpleNamespace(app=app)
from app.routers.data import _parts_path
_parts_path(r).write_text('{"items":[]}')
for kind, rows in {
 'customers':[dict(id='buyer1',name='Cedar Fixture',contact='Jamie'),dict(id='buyer2',name='Same Name'),dict(id='buyer3',name='Same Name')],
 'vendors':[dict(id='vendor1',name='Hardware Fixture')],
 'products':[dict(id='sku1',name='Cane door',sku='CF01')],
 'orders':[dict(id='order1',customer='Cedar Fixture',item='Cane door',ref='CF-001',status='In Production'),dict(id='order2',customer='Same Name',ref='AMBIGUOUS')],
 'purchase_orders':[dict(id='po1',vendor_id='vendor1',vendor='Hardware Fixture',source_order_id='order1',po_number='PO-127',status='Draft')],
 'estimates_invoices':[dict(id='est1',customer_id='buyer1',customer='Cedar Fixture',source_order_id='order1',document_number='RE00081',document_type='Estimate',status='Draft'),dict(id='inv1',customer_id='buyer1',customer='Cedar Fixture',source_order_id='order1',document_number='JS00081',document_type='Invoice',status='Draft')]
}.items():w.save(w.location(r,'sdc',kind),rows)
"""
def check(base,chrome,screenshots):
    paths=set()
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        for width in (1260,390):
            ctx=browser.new_context(viewport={'width':width,'height':850},has_touch=width==390)
            for path,data in [('/auth/login',{'username':'officeqa','password':'localtest-only-662'}),('/auth/login-pin',{'pin':'8341'}),('/platforms/switch',{'platform':'sdc'})]:
                assert ctx.request.post(base+path,data=data).ok,path
            p=ctx.new_page();p.set_default_timeout(15000);p.set_default_navigation_timeout(60000)
            errors=[];failed=[]
            p.on('pageerror',lambda e:errors.append(str(e)))
            p.on('response',lambda response:failed.append((response.status,response.url)) if response.status>=500 and response.url.startswith(base) else None)
            def mark(name):
                assert not re.search(r'\bJesus\b',p.locator('body').inner_text(),re.I),name
                paths.add(name)
            def home():
                p.goto(base+'/ui');p.locator('body[data-platform=sdc]').wait_for(state='attached')
                p.locator('#sdcOfficeNav button').first.wait_for(state='attached')
            def nav(name):
                button=p.locator('#sdcOfficeNav,#sdcJobNav,#sdcDevelopmentNav').get_by_role('button',name=name,exact=True,include_hidden=True)
                if not button.is_visible():
                    p.get_by_role('button',name='Open navigation',exact=True).click()
                button.click()
            def hub():home();nav('Business Hub');p.locator('#businessHubActions').wait_for()
            def card(host,title):
                p.locator(host).get_by_text(title,exact=True).first.click()
            home()
            launcher=p.get_by_role('button',name='Open Atlas assistant')
            assert 'moses-summit.svg' in launcher.evaluate("(e)=>getComputedStyle(e,'::before').maskImage")
            launcher.click()
            panel=p.locator('#workspaceMosesPanel');panel.get_by_placeholder('Message Atlas').wait_for()
            def ask(text):
                p.locator('#mosesChatMessage').fill(text)
                with p.expect_response(lambda r:r.url.endswith('/doorks-assistant/chat')) as result:
                    panel.get_by_role('button',name='Send message',exact=True).click()
                assert result.value.ok,result.value.text()
                return result.value.json()
            for prompt,button,kind,first,second in [('Log an Atlas inquiry for Cypress Workshop about order tracking','Save Atlas inquiry','software_leads','Cypress Workshop','order tracking'),
                                                    ('Create a production order for Mesa Design about a pair of cane doors','Save SDC order','orders','Mesa Design','a pair of cane doors')]:
                res=ask(prompt)
                form=panel.locator('form.jesus-inline-form').last
                assert form.locator('textarea').nth(0).input_value()==first
                assert form.locator('textarea').nth(1).input_value()==second
                with p.expect_response(lambda r:'/forms/' in r.url) as save:
                    form.get_by_role('button',name=button,exact=True).click()
                assert save.value.ok,save.value.text()
                stored=save.value.json()['studio_form']
                assert form.get_by_role('button',name=stored['saved_label']).is_disabled()
                repeat=ctx.request.post(save.value.url,data={'values':stored['values']})
                assert repeat.ok and repeat.json()['studio_form']['record_id']==stored['record_id']
                rows=ctx.request.get(base+'/workspaces/sdc/'+kind).json()['items']
                assert len([i for i in rows if i['id']==stored['record_id']])==1
                mark(button)
            assert 'Mesa Design' in ask('Show SDC open work')['answer']
            assert 'Open PDS' in ask('Show the PDS open work bin')['answer']
            mark('Atlas chat and scoped handoff');home()
            for dest in ['Dashboard','Orders & Production','Products','Data Import','Accounting Hub','Sales & Inquiry Report']:
                nav(dest);p.locator('#workspaceTitle').wait_for();mark(dest);home()
            for name in ['Accounts receivable','Accounts payable','Supplier bills & payments','Receipts & statements','Inventory & receiving','Suppliers']:
                home();nav('Accounting Hub');card('#sdcAccountTools',name);mark('Accounting / '+name)
            for name in ['Atlas Center','Generator','Document Library','Estimates','Invoices','Purchase Orders','Suppliers','Customers','Settings']:
                hub();card('#businessHubActions',name)
                if name=='Atlas Center':p.get_by_role('dialog').first.wait_for()
                mark(name)
            for role,group,target in [('Customers','Customer Addresses','Customer Addresses'),('Suppliers','Supplier Addresses','Supplier Addresses'),('Customers','Customer Inquiries','Sales')]:
                hub();card('#businessHubActions',role);card('#directoryCards',group)
                assert target.lower() in p.locator('body').inner_text().lower(),group
                mark(group)
            for role,first,subject,related in [('Customers','Customers & Contacts','Cedar Fixture','Order · CF-001'),('Suppliers','Suppliers & Contacts','Hardware Fixture','PO · PO-127')]:
                hub();card('#businessHubActions',role);card('#directoryCards',first)
                p.get_by_role('button',name=subject,exact=True).click()
                drawer=p.get_by_role('dialog',name=subject)
                drawer.get_by_role('button',name=re.compile(re.escape(related))).click()
                if role=='Customers':
                    ticket=p.get_by_role('dialog',name='SDC order ticket')
                    for label in ['Open estimate','Open invoice','Open purchase order']:
                        ticket.get_by_role('button',name=label,exact=True).wait_for()
                    ticket.get_by_role('button',name='Open estimate',exact=True).click()
                    p.locator('#wedDetails:not([hidden])').wait_for()
                    p.locator('#wedDetails').get_by_role('button',name=re.compile('Close|Back',re.I)).first.click()
                    p.get_by_role('dialog',name='SDC order ticket').get_by_role('button',name='Close',exact=True).click()
                    p.get_by_role('dialog',name=subject).get_by_role('button',name='Edit',exact=True).click()
                    p.locator('#businessRecordForm input[name=name]').wait_for()
                    assert p.locator('#businessRecordForm input[name=name]').input_value()==subject
                else:p.locator('#upoDetails:not([hidden])').wait_for()
                mark(role+' linked record')
            assert not ctx.request.get(base+'/workspaces/sdc/customers/buyer2/related').json()['items']
            home();nav('Products')
            p.get_by_role('button',name='Cane door',exact=True).click()
            p.get_by_role('dialog',name='Cane door').get_by_role('button',name=re.compile('CF-001')).click()
            p.get_by_role('dialog',name='SDC order ticket').get_by_role('button',name='Edit order').click()
            status=p.locator('#businessRecordForm [name=status]');status.click()
            options=p.locator('dialog.sdc-record-drawer:modal')
            options.get_by_role('button',name='Shipped',exact=True).click()
            assert status.input_value()=='Shipped'
            mark('Product to order and status choice')
            for url in ['/sdc/sales-reports','/sdc/door-quote-requests','/sdc/software-leads','/sdc/atlas-marketing','/software','/saddleback/doors','/pds-parts']:
                response=p.goto(base+url);assert response.ok,url
                mark(url)
            assert not errors,(width,errors)
            assert not failed,(width,failed)
            ctx.close();print('PASS',width,len(paths),'SDC paths',flush=True)
        browser.close();print('PASS:',sorted(paths),flush=True)
if __name__=='__main__':run_fixture(SERVER.replace('uvicorn.run(',EXTRA+'\nuvicorn.run('),check)
