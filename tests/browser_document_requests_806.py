"""Check both inboxes and both chat surfaces using disposable customer records."""
from playwright.sync_api import expect,sync_playwright
from browser_moses_office_662 import run_fixture
from browser_office_review_765 import SERVER, TEST_PASSWORD, TEST_PIN

SEED="""
from app.routers import pds_moses_center as center, workspaces
from app.services import sdc_mail_intake as inbox
from types import SimpleNamespace
os.environ.update(PDS_INBOUND_MOSES='moses@office.test',SDC_INBOUND_ATLAS='atlas@office.test',SDC_ATLAS_FROM='atlas@example.test')
req=SimpleNamespace(app=app,state=SimpleNamespace())
customer=dict(email='buyer@store.test',billing_address='Account billing',payment_terms='Net 30')
app.state.crm_store.create_customer(dict(company_name='Example Office',**customer))
workspaces.save(workspaces.location(req,'sdc','customers'),[dict(id='a1',name='Example Office',**customer)])
doc=dict(customer='Example Office',date='2026-12-08',tax_rate=0,terms='Net 30',po_number='X-11')
app.state.documents_store.create_pdf('invoice',dict(number='JS00806',address='Work site',ship_to='Sent address',work='Adjusted pivot.',items=[dict(code='P-2',description='Pivot',qty=2,rate=20,kind='part',taxable=True)],**doc))
workspaces.save(workspaces.location(req,'sdc','estimates_invoices'),[dict(document_number='EST-00806',document_type='Estimate',id='est-demo',updated_at='2026-12-08',address='Sent address',ship_to='Work site',line_items=json.dumps([dict(item='P-2',description='Pivot',quantity=2,rate=20,taxable=True)]),status='Draft',amount=40,**doc)])
center.store(req,center.Input(subject='Re: Invoice JS00806',sender=customer['email'],body='Please update the bill-to address to 42 Example Way, Suite 5, Irvine, CA 92618.'),'demo-invoice',auto_route=True)
inbox.ingest(req,'demo-proposal',center.Input(subject='Re: Estimate EST-00806',sender=customer['email'],body='Could you double the P-2?'),[],[])
"""
def check(base,chrome,_):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport=dict(width=1280,height=900))
        api=ctx.request
        for path,data in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+'/auth/'+path,data=data).ok
        page=ctx.new_page()
        page.set_default_timeout(18000)
        errors=[]
        prompts=[]
        def handle(d):
            if d.type=='confirm' and d.message.startswith('Open the saved copy'):
                prompts.append(d.message)
                if len(prompts)==1:
                    d.dismiss()
                    return
            elif d.type!='beforeunload':
                errors.append((d.type,d.message))
            d.accept()
        page.on('dialog',handle)
        page.on('pageerror',lambda e:errors.append(str(e)))
        def ask(message,label):
            panel=page.locator('#workspaceMosesPanel')
            if not panel.is_visible():
                page.locator('#workspaceMosesBubble').click()
            page.locator('#mosesChatMessage').fill(message)
            action=panel.get_by_role('button',name=label,exact=True)
            count=action.count()
            page.get_by_role('button',name='Send message',exact=True).click()
            expect(action).to_have_count(count+1)
            action.last.click()
        try:
            for p in ('pds','sdc'):
                assert api.post(base+'/platforms/switch',data=dict(platform=p)).ok
                if p=='pds':api.post(base+'/pds-moses-center/morning-review')
                page.goto(base+'/ui')
                if p=='pds':
                    page.locator('#navReceptionist').click()
                    page.get_by_role('button',name='Re: Invoice JS00806').first.click()
                    page.get_by_role('button',name='Review invoice changes',exact=True).last.click()
                    expect(page.locator('#doc_ship')).to_have_value('Sent address')
                    page.get_by_role('button',name='Apply to draft').click()
                    expect(page.locator('#doc_ship')).to_have_value('42 Example Way, Suite 5, Irvine, CA 92618')
                    expect(page.locator('#doc_address')).to_have_value('Work site')
                    page.goto(base+'/ui')
                    ask('Please add PO #A-224 on invoice JS00806','Review invoice changes')
                    expect(page.locator('#doc_po')).to_have_value('X-11')
                    page.get_by_role('button',name='Apply to draft').click()
                    expect(page.locator('#doc_po')).to_have_value('A-224')
                    stored=api.get(base+'/documents?type=invoice').json()['items'][0]
                    assert stored['po_number']=='X-11' and stored['ship_to']=='Sent address'
                    with page.expect_response(lambda r:r.request.method=='PUT' and '/documents/' in r.url) as saved:
                        page.locator('#doc_generate').click()
                    assert saved.value.ok,saved.value.text()
                    assert saved.value.request.headers.get('x-doorks-review')
                    changed=api.get(base+'/documents?type=invoice').json()['items'][0]
                    assert changed['po_number']=='A-224' and changed['ship_to']=='Sent address' and changed['address']=='Work site'
                    old=api.put(saved.value.url,headers={'X-Doorks-Review':saved.value.request.headers['x-doorks-review']},data=saved.value.request.post_data_json)
                    assert old.status==409
                else:
                    page.locator('#sdcOfficeNav').get_by_role('button',name='Atlas Center',exact=True).click()
                    page.get_by_role('article').filter(has_text='EST-00806').get_by_role('button',name='Draft reply').click()
                    page.get_by_role('button',name='Review estimate changes',exact=True).last.click()
                    def preview(qty):
                        page.get_by_role('button',name='Preview revised price').click()
                        page.get_by_role('button',name='Apply to estimate draft').click()
                        expect(page.locator('#wedLines [data-k=quantity]')).to_have_value(qty)
                    preview('4')
                    page.goto(base+'/ui')
                    ask('Triple P-2 on estimate EST-00806','Review estimate changes')
                    preview('6')
                    with page.expect_event('dialog'):
                        ask('Actually, double P-2','Review estimate changes')
                    expect(page.locator('#wedLines [data-k=quantity]')).to_have_value('6')
                    with page.expect_event('dialog'):
                        if not page.locator('#workspaceMosesPanel').is_visible():page.locator('#workspaceMosesBubble').click()
                        page.locator('#workspaceMosesPanel').get_by_role('button',name='Review estimate changes',exact=True).last.click()
                    preview('4')
                    assert len(prompts)==2
                    stored=api.get(base+'/workspaces/sdc/estimates_invoices').json()['items'][0]
                    assert stored['amount']==40
                    with page.expect_response(lambda r:r.request.method=='PATCH' and '/estimates_invoices/' in r.url) as saved:
                        page.locator('#wedForm [type=submit]').click()
                    assert saved.value.ok,saved.value.text()
                    updated=api.get(base+'/workspaces/sdc/estimates_invoices').json()['items'][0]
                    assert float(updated['amount'])==80 and updated['ship_to']=='Work site'
                assert not errors,errors
                print(p,'passed')
        except Exception:
            print(errors,page.locator('body').inner_text()[-1000:])
            raise
        finally:
            browser.close()

if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run(',SEED+'\nuvicorn.run('),check)
