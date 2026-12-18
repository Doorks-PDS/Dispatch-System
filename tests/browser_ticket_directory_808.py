"""Exercise dispatch shortcuts without launching a mail, telephone or maps app."""
from urllib.parse import parse_qs, urlsplit
from playwright.sync_api import expect, sync_playwright

from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture

SEED="""
company=s.crm_store.create_customer(dict(company_name="Example Projects",address="20 Example Way",city="Sample City"))
for index,name in enumerate(["Taylor One","Avery Two"]):
    contact=s.crm_store.create_contact(dict(customer_id=company["id"],name=name,company_name=company["company_name"],
        email=f"contact{index}@site.test",phone_number="619-555-0100",cell_phone="619-555-0199"))
    s.calendar_store.create_job(dict(kind="dispatch",customer=company["company_name"],customer_id=company["id"],
        contact=name,contact_id=contact["id"],email=contact["email"],phone=contact["phone_number"],cell_phone=contact["cell_phone"],
        address=["18 West & 2nd #103","65 Sample Avenue"][index],date="2026-12-10",status="Dispatch",job_notes="Test the operator."))
"""


def check(base,chrome,screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        auth=browser.new_context()
        api=auth.request
        assert api.post(base+'/auth/login',data=dict(username='documentqa',password=TEST_PASSWORD)).ok
        assert api.post(base+'/auth/login-pin',data=dict(pin=TEST_PIN)).ok
        api.post(base+'/pds-moses-center/morning-review')
        original=api.get(base+'/calendar/jobs').json()['jobs']
        errors=[]
        for width,touch in [(1300,False),(1180,True),(390,True)]:
            ctx=browser.new_context(viewport=dict(width=width,height=900),has_touch=touch,storage_state=auth.storage_state())
            page=ctx.new_page()
            page.set_default_timeout(16000)
            page.on('pageerror',lambda e:errors.append(str(e)))
            page.on('dialog',lambda d:(errors.append(d.message),d.dismiss()))
            page.goto(base+'/ui')
            page.locator('#navAllJobs').evaluate('item=>item.click()')
            page.locator('.jobrow').filter(has_text='18 West').first.click()
            grid=page.locator('.pds-ticket-reference-grid').first
            expect(grid.locator('a[href="mailto:contact0@site.test"]')).to_have_count(int(touch))
            expect(grid.locator('a[href^="tel:"]')).to_have_count(2 if touch else 0)
            expect(grid).to_contain_text("contact0@site.test")
            grid.get_by_role('button',name='Open in maps').click()
            for domain,query in [('maps.apple.com','q'), ('www.google.com','query')]:
                link=page.locator(f'.ticket-directory a[href^="https://{domain}"]')
                expect(link).to_be_visible()
                target=urlsplit(link.get_attribute('href'))
                assert target.hostname==domain and parse_qs(target.query)[query]==["18 West & 2nd #103"]
                assert 'noreferrer' in link.get_attribute('rel')
            close=page.locator('.drawer-close').last
            close.click()
            grid.get_by_role('button',name="Taylor One").click()
            profile=page.locator('.ticket-directory')
            expect(profile).to_contain_text('Related tickets (1)')
            expect(profile).not_to_contain_text('65 Sample Avenue')
            if width==1300:
                profile.get_by_role('button',name='Edit contact').click()
                form=page.locator('.directory-edit-form')
                form.locator('[name=title]').fill('Operations')
                form.get_by_role('button',name='Save changes').click()
                expect(profile).to_contain_text('Operations')
            profile.get_by_role('button',name='Example Projects').click()
            expect(profile).to_contain_text('Contacts (2)')
            expect(profile).to_contain_text('Related tickets (2)')
            assert profile.evaluate('p=>p.scrollWidth<=p.clientWidth+1')
            if screenshots:
                page.wait_for_timeout(2400)
                page.screenshot(path=screenshots/f'ticket-directory-{width}.png')
            profile.get_by_role('button',name='65 Sample Avenue').click()
            expect(page.locator('.pds-ticket-reference-grid').last).to_contain_text('65 Sample Avenue')
            close.click()
            profile.get_by_role('button',name='Edit customer').click()
            form=page.locator('.directory-edit-form')
            expect(form.locator('[name=company_name]')).to_have_value('Example Projects')
            form.get_by_role('button',name='Cancel').click()
            close.click()
            page.locator('.pds-office-ticket h3').get_by_role('button',name='Example Projects').click()
            profile.get_by_role('button',name='Search customers & contacts').click()
            expect(page.locator('#pdsGroupedSearch')).to_be_visible()
            close.click()
            close.click()
            expect(grid).to_be_visible()
            ctx.close()
        assert api.get(base+'/calendar/jobs').json()['jobs']==original
        assert not errors,errors
        print('Desktop, landscape touch tablet and phone shortcuts passed. Saved jobs unchanged.')
        browser.close()


if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run(',SEED+'\nuvicorn.run('),check)
