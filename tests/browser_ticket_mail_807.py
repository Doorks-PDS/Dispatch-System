"""Walk from a draft to a lead, back to its inquiry and then correct a reference."""
import re
from playwright.sync_api import expect, sync_playwright
from browser_ticket_picker_807 import SERVER, SEED, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture

def check(base,chrome,screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        context=browser.new_context(viewport=dict(width=1280,height=844))
        api=context.request
        for path,data in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+'/auth/'+path,data=data).ok
        api.post(base+'/pds-moses-center/morning-review')
        jobs=api.get(base+'/calendar/jobs').json()['jobs']
        def count(target):
            job=next(x for x in jobs if x['address'].startswith(target))
            return api.get(base+'/pds-moses-center/ticket-mails/'+job['id']).json()['total']
        page=context.new_page()
        errors=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        page.on('dialog',lambda d:d.accept() if d.type=='confirm' else (errors.append(d.message),d.dismiss()))
        page.route('**/send',lambda r:(errors.append('Unexpected send'),r.abort()))
        page.set_default_timeout(16000)
        page.goto(base+'/ui')
        page.locator('#navReceptionist').click()
        page.set_viewport_size(dict(width=390,height=844))
        page.locator('.moses-inquiry-ticket').filter(has_text='Entrance repair').get_by_role(
            'button',name=re.compile('^(Draft reply|Quick reply)$')).click()
        page.locator('.moses-match-picker').get_by_role('button',name=re.compile('Link & draft.*108 Example')).click()
        entry=page.get_by_label('Reply',exact=True).last
        expect(entry).to_be_visible()
        draft=entry.input_value()
        assert count('42')==0 and count('108')==1
        page.get_by_role('button',name='Open matched job').last.click()
        ticket=page.locator('.pds-ticket-mail').last
        expect(ticket.locator('summary')).to_contain_text('Moses Center links')
        expect(ticket.locator('.mail-total')).to_have_text('1')
        ticket.locator('summary').click()
        link=ticket.locator('.ticket-mail-entry')
        expect(link).to_have_count(1)
        expect(link).to_contain_text('Entrance repair')
        expect(link).to_contain_text('Reply ticket')
        if screenshots:
            ticket.scroll_into_view_if_needed()
            page.screenshot(path=screenshots/'linked-390.png')
        link.click()
        review=page.locator('.drawer').last
        expect(review.locator('.drawer-title')).to_have_text('Review email')
        box=review.locator('.ticket-association')
        expect(box).to_contain_text('108 Example')
        box.get_by_role('button',name='Change reference').click()
        search=box.get_by_label('Find ticket to link')
        search.fill('42 Example')
        search.press('Enter')
        new=box.get_by_role('button',name=re.compile('Link this message.*42 Example'))
        expect(new).to_be_visible()
        assert box.evaluate('n=>n.scrollWidth<=n.clientWidth+1')
        new.click()
        expect(box).to_contain_text('42 Example')
        expect(box).to_contain_text('Check the existing reply')
        expect(ticket.locator('.mail-total')).to_have_text('0')
        assert count('42')==1 and count('108')==0
        expect(page.locator('[data-reply-reference]')).to_contain_text('Ticket link changed')
        assert entry.input_value()==draft
        box.get_by_role('button',name='Remove reference').click()
        expect(box).to_contain_text('Ticket reference removed')
        expect(page.locator('[data-reply-reference] button')).to_have_count(0)
        assert count('42')==0 and count('108')==0
        assert api.get(base+'/calendar/jobs').json()['jobs']==jobs
        assert not errors,errors
        print('Saved draft, ticket summary, open source, reassignment and removal passed')
        browser.close()

if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run(',SEED+'\nuvicorn.run('),check)
