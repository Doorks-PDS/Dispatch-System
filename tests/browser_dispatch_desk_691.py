"""Check phone navigation, tax source drawers, dispatch autofill and saved Desktop matches."""
from browser_quickbooks_batch_680 import ENV, SEED, FIXTURE_SERVER, run_fixture, sync_playwright, expect

EXTRA = """
s.documents_store.create_pdf('estimate',dict(number='RE00691',customer=customer['company_name'],date='2026-12-04',
    service_address='20 Office Rd, Vista, CA 92084',tax_rate=8,items=[dict(code='Hinge',qty=1,rate=100,taxable=True)]))
with directory.connection(req) as db:
    directory.save_link(req,db,record,'suppliers','s1',dict(id='supplierqb',name='Coastal Door Distribution'),'')
    db.execute("INSERT INTO desktop_items VALUES (?,?,?,?,?,?,?,?,?,?,?)",('items','trip2','Alternate Trip','alternate trip','alternate trip','','','line','','',''))
"""


def check(base,chrome,screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':390,'height':844})
        api=ctx.request
        for path,data in [('login',dict(username='officeqa',password='localtest-only-662')),('login-pin',dict(pin='8341'))]:
            assert api.post(base+'/auth/'+path,data=data).ok
        page=ctx.new_page()
        page.set_default_timeout(7500)
        page.goto(base+'/ui')
        page.locator('#navDataCenter').evaluate('b=>b.click()')
        tabs=page.locator('.pds-data-center-tabs')
        for width in [320,390,430,768]:
            page.set_viewport_size(dict(width=width,height=844))
            rects=tabs.locator('button').evaluate_all('bs=>bs.map(b=>b.getBoundingClientRect().top)')
            assert len(rects)>=4 and max(rects)-min(rects)<2,(width,rects)
        page.set_viewport_size(dict(width=390,height=844))
        tabs.get_by_role('button',name='Sales Tax').click()
        page.get_by_label('Office PIN').fill('6910')
        page.get_by_role('button',name='Unlock',exact=True).click()
        page.get_by_label('Period',exact=True).select_option('all')
        tile=page.get_by_role('button',name='Projected tax on estimates',exact=False)
        expect(tile).to_contain_text('$8.00')
        city=page.locator('.pds-tax button.pds-tax-city').filter(has_text='Vista').first
        expect(city).to_be_visible()
        assert city.evaluate("e=>parseFloat(getComputedStyle(e).borderLeftWidth)>=3 && e.getBoundingClientRect().height>=48")
        city.click()
        expect(page.locator('.drawer').last).to_contain_text('RE00691')
        page.locator('.drawer').last.locator('.drawer-close').click()
        tile.click()
        drawer=page.locator('.drawer').last
        expect(drawer).to_contain_text('RE00691')
        expect(drawer).to_contain_text('1 contributing record')
        assert api.get(base+drawer.get_by_role('link',name='View document').get_attribute('href')).body().startswith(b'%PDF')
        drawer.locator('.drawer-close').click()
        page.get_by_role('button',name='Tax on issued Doorks documents',exact=False).click()
        expect(drawer).to_contain_text('No amounts contributed')
        drawer.locator('.drawer-close').click()
        # The extractor is substituted with a deterministic transcription in this fixture.
        page.set_viewport_size(dict(width=1280,height=900))
        page.reload()
        page.get_by_role('button',name='New Intake',exact=True).click()
        page.get_by_role('button',name='New Dispatch',exact=True).click()
        card=page.locator('.pds-office-intake')
        card.locator('.pds-moses-intake > summary').click()
        page.route('**/dispatch-ai/extract',lambda route:route.fulfill(json={'fields':dict(contact='Dana Example',job_notes='Closer jams when opening.')}))
        notes=card.locator('#nj_ai_email')
        notes.fill('Dana Example called. The closer jams when opening.')
        notes.press('Enter')
        expect(card.locator('#nj_customer')).to_have_value('Alexandria Properties')
        expect(card.locator('#nj_address')).to_have_value('9191 Town Center Drive, San Diego, CA')
        expect(card.locator('#nj_contact')).to_have_value('Dana Example')
        assert not card.get_by_role('button',name='Use These Details').count()
        # Select a different recurring charge, then read another document from the same company.
        pos=api.get(base+'/pds-quickbooks/purchase-orders').json()['purchase_orders']
        po=next(r for r in pos if r['number']=='PO-00681')
        scope=api.get(base+'/pds-quickbooks/status').json()['desktop']['company_scope']
        prepared=api.post(base+'/pds-quickbooks/prepare-batch',data=dict(confirm=True,company_scope=scope,
            documents=[dict(kind='supplier_po',number=po['number'],without_email=not po['ready'],fingerprint=po['fingerprint'])]))
        assert prepared.ok and prepared.json()['documents'][0]['result'] in ('Prepared','Already prepared'),prepared.text()
        path=base+'/pds-quickbooks/desktop/posting/supplier_po/PO-00681'
        review=api.get(path).json()
        assert 'lines' in review and review['lines'][0]['can_remember'],review
        data=dict(token=review['token'],item_run=review['item_catalog']['run'],index=0,item_id='trip2',previous='')
        result=api.post(path+'/line-match',data=data)
        assert result.ok,result.text()
        assert api.post(path+'/line-match',data=data).ok
        assert api.post(path+'/line-match',data=dict(data,item_id='fee')).status==409
        updated=api.get(path).json()
        assert updated['lines'][0]['match']==dict(id='trip2',name='Alternate Trip',reason='Saved charge match')
        assert updated['saved_settings']=={}
        # Save a different supplier PO from the Moses editor with the same charge.
        page.goto(base+'/ui')
        page.locator('#workspaceMosesBubble').click()
        chat=page.locator('#workspaceMosesPanel')
        for message in ['Make me a PO for three bronze hinges.', 'QA Door Supply']:
            chat.locator('#mosesChatMessage').fill(message)
            with page.expect_response(lambda r:r.url.endswith('/doorks-assistant/chat')):
                chat.get_by_role('button',name='Send message',exact=True).click()
        chat.get_by_role('button',name='Review purchase order').last.click()
        page.locator('#upoForm [name=work_order_number]').fill(po['job_number'])
        page.locator('#upoLines [data-key=item]').fill('Trip Charge')
        page.locator('#upoLines [data-key=rate]').fill('12.50')
        page.locator('#upoTax').fill('0')
        page.locator('#upoShipping').fill('0')
        page.get_by_text('Shipping & tracking',exact=True).click()
        page.locator('#upoForm [name=ship_to]').fill('Warehouse pickup')
        page.locator('#upoSave').click()
        handoff=page.locator('.drawer').last
        confirm=handoff.get_by_role('button',name='Confirm order placed with supplier')
        expect(confirm).to_be_visible()
        confirm.click()
        expect(handoff).to_contain_text('Queued for Web Connector.')
        receipts=api.get(base+'/pds-quickbooks/status').json()['desktop']['postings']
        assert any(k.startswith('supplier_po:') and k!='supplier_po:PO-00681' and v['state']=='queued' for k,v in receipts.items())
        print('Verified phone navigation, tax sources, dispatch autofill, persistent charge edits and automatic queue after an office PO save.')
        browser.close()


if __name__=='__main__':
    run_fixture(ENV+"os.environ['PDS_OFFICE_REPORT_PIN']='6910'\n"+FIXTURE_SERVER.replace('uvicorn.run(',SEED+EXTRA+'\nuvicorn.run('),check)
