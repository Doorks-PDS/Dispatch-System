"""Dispatch and sales-lead intake in a disposable PDS office without external services."""
from playwright.sync_api import expect,sync_playwright
from browser_document_integrity_719 import SERVER,TEST_PASSWORD,TEST_PIN,run_fixture

SEED="""
for number,name,contact,last in [
    ('101','Town Electric (North)','Jamie North','0101'),
    ('202','Town Electric (South)','Jamie South','0102'),
    ('303','Other Fixture','Someone Else','0103')]:
    customer=s.crm_store.create_customer(dict(company_name=name,address=number+' Example Road'))
    s.crm_store.create_contact(dict(customer_id=customer['id'],company_name=name,name=contact,
                                    phone_number='555-555-'+last,email=last+'@example.test'))
"""


def check(base,chrome,shots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=browser.new_context(viewport={'width':1280,'height':870})
        api=ctx.request
        for path,data in [('/auth/login',dict(username='documentqa',password=TEST_PASSWORD)),('/auth/login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+path,data=data).ok
        page=ctx.new_page()
        page.set_default_timeout(8500)
        errors=[]
        page.on('pageerror',lambda exc:errors.append(str(exc)))
        page.goto(base+'/ui')
        def start(kind):
            page.get_by_role('button',name='New Intake',exact=True).click()
            page.get_by_role('button',name=kind,exact=True).click()
            card=page.locator('.pds-office-intake')
            card.wait_for()
            return card
        def drop(card,body,eml=True):
            card.evaluate("""(element,{body,eml})=>{
              const data=new DataTransfer();
              if(eml)data.items.add(new File(['From: Service <desk@example.test>\\r\\nSubject: Repair needed\\r\\n\\r\\n'+body],'service.eml',{type:'message/rfc822'}));
              else data.setData('text/plain',body);
              element.dispatchEvent(new DragEvent('drop',{dataTransfer:data,bubbles:true,cancelable:true}));
            }""",dict(body=body,eml=eml))
        def cancel(card):
            card.get_by_role('button',name='Cancel',exact=True).click()
            expect(card).to_have_count(0)
        def current(field):
            return card.locator('#nj_'+field)
        card=start('New Dispatch')
        # A contact with the same name at another account must not silently choose that company.
        with page.expect_response(lambda r:r.url.endswith('/dispatch-ai/extract')) as first:
            drop(card,'Customer: Sunrise School\nSite contact: Someone Else\nWork requested: Check north lobby.')
        assert first.value.ok and first.value.json()['directory']['status']=='new'
        expect(current('customer')).to_have_value('Sunrise School')
        expect(current('phone')).to_have_value('')
        expect(current('email')).to_have_value('')
        expect(current('contact')).to_have_value('Someone Else')
        cancel(card)
        card=start('New Dispatch')
        with page.expect_response(lambda r:r.url.endswith('/dispatch-ai/extract')) as response:
            drop(card,'Customer: Town Electric\nService address: 555 New Street\nWork requested: Repair front door.')
        data=response.value.json()
        print('Directory review:',data.get('directory',{}).get('status'),data.get('fields',{}).keys(),flush=True)
        assert response.value.ok and data['directory']['status']=='suggest',data
        picker=card.locator('[data-moses-identity-review]')
        expect(picker).to_contain_text('Town Electric (North)')
        expect(picker).to_contain_text('Town Electric (South)')
        expect(current('contact')).to_have_value('')
        page.set_viewport_size({'width':390,'height':844})
        assert picker.evaluate('e=>e.scrollWidth<=e.clientWidth+2')
        picker.get_by_role('button',name='Town Electric (South)',exact=False).click()
        expect(current('customer')).to_have_value('Town Electric (South)')
        expect(picker).to_contain_text('Jamie South')
        expect(picker).not_to_contain_text('Jamie North')
        if shots:picker.screenshot(path=str(shots/'intake-pick-contact.png'))
        picker.get_by_role('button',name='Jamie South',exact=False).click()
        expect(current('email')).to_have_value('0102@example.test')
        expect(current('phone')).to_have_value('555-555-0102')
        current('phone').fill('555-555-0188')
        current('customer').fill('Other Fixture')
        expect(current('contact')).to_have_value('')
        expect(current('email')).to_have_value('')
        expect(current('phone')).to_have_value('555-555-0188')
        page.set_viewport_size({'width':1280,'height':860})
        cancel(card)
        card=start('New Sales Lead')
        input_text='Customer: New School\nService address: 99 Main Street\nSite contact: Casey Example\nWork requested: Replace a closer.'
        with page.expect_response(lambda r:r.url.endswith('/dispatch-ai/extract')) as response:
            drop(card,input_text,False)
        assert response.value.ok,response.value.text()[:300]
        expect(current('customer')).to_have_value('New School')
        expect(current('contact')).to_have_value('Casey Example')
        expect(current('address')).to_have_value('99 Main Street')
        expect(current('date')).to_have_value('')
        with page.expect_response(lambda r:r.url.endswith('/calendar/jobs') and r.request.method=='POST') as sent:
            card.get_by_role('button',name='Save',exact=True).click()
            card.get_by_role('button',name='Save to Open Work',exact=True).click()
        assert sent.value.ok,sent.value.text()[:350]
        job=sent.value.json()['job']
        assert job['kind']=='sales_lead' and job['customer']=='New School' and job['contact']=='Casey Example'
        expect(card).to_have_count(0)
        card=start('New Dispatch')
        current('customer').fill('Keep my account')
        current('contact').fill('Keep my contact')
        current('phone').fill('555-555-0111')
        with page.expect_response(lambda r:r.url.endswith('/dispatch-ai/extract')) as response:
            drop(card,'Customer: Town Electric (North)\nService address: 101 Example Road\nSite contact: Jamie North\nWork requested: Diagnose latch.')
        expect(current('ai_read')).to_be_enabled()
        for key,value in [('customer','Keep my account'),('contact','Keep my contact'),('phone','555-555-0111'),('email','')]:
            expect(current(key)).to_have_value(value)
        assert not errors,errors
        browser.close()
        print('Intake ownership, text and email drops, typed details and new sales lead save passed.')


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run(',SEED+'\nuvicorn.run('),check)
