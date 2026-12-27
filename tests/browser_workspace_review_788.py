"""Check the public paths and touch-width dispatch grid on a disposable fixture."""
from playwright.sync_api import expect, sync_playwright
from browser_moses_office_662 import run_fixture
from browser_week_planner_775 import seed
from network_office_review_773 import server, TEST_PASSWORD, TEST_PIN

def check(base, chrome, _):
    with sync_playwright() as w:
        browser=w.chromium.launch(executable_path=chrome,args=['--no-sandbox','--disable-gpu'])
        ctx=browser.new_context(viewport={'width':1280,'height':850})
        ctx.route('**/*',lambda r: r.continue_() if r.request.url.startswith(base+'/') else r.abort())
        page=ctx.new_page();errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
        for width in [1280,390]:
            page.set_viewport_size({'width':width,'height':820})
            page.goto(base+'/software')
            expect(page.locator('.entry-choices a')).to_have_count(2)
            expect(page.locator('.entry-choices img').first).to_be_visible()
            page.locator('.entry-choices a').first.click()
            expect(page.locator('#on-site-training')).to_be_attached()
            page.get_by_role('link',name='Ask about a workshop').click()
            expect(page.locator('select[name=package]')).to_have_value('On-site AI training')
            page.goto(base+'/software#course-list')
            expect(page.locator('#course-list h2')).to_be_visible()
            expect(page.locator('#course-list .course-rows a')).to_have_count(6)
            expect(page.locator('#no-courses')).to_be_hidden()
            page.goto(base+'/software/custom')
            for tab in page.locator('[data-demo]').all():
                tab.click()
                video=page.locator('#atlas-demo-video')
                assert video.evaluate("e=>{e.preload='auto';e.load();return true}")
                assert video.evaluate("""v => v.readyState >= 1 || new Promise(resolve => {
                    v.addEventListener('loadedmetadata',()=>resolve(true),{once:true});
                    v.addEventListener('error',()=>resolve(false),{once:true});
                    setTimeout(()=>resolve(false),10000);
                })""")
                assert video.evaluate('e=>e.duration>10 && e.videoHeight>e.videoWidth')
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+1')
        page.set_viewport_size({'width':1280,'height':850})
        for path,data in [('/auth/login',dict(username='documentqa',password=TEST_PASSWORD)),('/auth/login-pin',dict(pin=TEST_PIN)),('/platforms/switch',dict(platform='pds'))]:
            assert ctx.request.post(base+path,data=data).ok
        page.goto(base+'/ui')
        page.get_by_role('button',name='To-Do List My Scheduled Tasks',exact=False).click()
        expect(page.locator('.pds-week-column')).to_have_count(5)
        assert page.locator('.pds-week-day').first.inner_text().startswith('Mon')
        start=page.locator('.pds-week-day').first.inner_text()
        page.get_by_role('button',name='Week →',exact=True).click()
        assert page.locator('.pds-week-day').first.inner_text()!=start
        page.get_by_label('Weekends',exact=True).check();expect(page.locator('.pds-week-column')).to_have_count(7)
        assert page.locator('.pds-week-day').first.inner_text().startswith('Sun')
        expect(page.get_by_text('Purchase Orders To Review',exact=False)).to_have_count(0)
        page.get_by_role('button',name='Weekly Dispatch Scheduler').click()
        page.set_viewport_size({'width':390,'height':844})
        scroller=page.get_by_label('Weekly dispatch days')
        expect(scroller).to_be_visible()
        assert scroller.evaluate('e=>{e.scrollLeft=e.scrollWidth;return e.clientWidth<390 && e.scrollLeft>0 && e.lastElementChild.lastElementChild.getBoundingClientRect().right<=innerWidth+1}')
        page.get_by_role('button',name='Moses Scheduler').click()
        expect(page.locator('.pds-proposal-calendar>section')).to_have_count(5)
        assert page.locator('.pds-proposal-calendar').evaluate('e=>{e.scrollLeft=e.scrollWidth;return e.scrollLeft>0}')
        page.get_by_role('button',name='Close',exact=True).last.click()
        page.set_viewport_size({'width':1280,'height':850})
        from network_office_review_773 import CENTER_PIN
        assert ctx.request.post(base+'/pds-moses-center/unlock',data={'pin':CENTER_PIN}).ok
        case=ctx.request.post(base+'/pds-moses-center/cases',data=dict(subject='Fixture review round trip',sender='office@example.test',body='Please confirm your office hours.'))
        assert case.ok
        page.goto(base+'/ui')
        page.locator('#navReceptionist').click()
        ticket=page.locator('.moses-inquiry-ticket').filter(has_text='Fixture review round trip').last
        ticket.get_by_role('button',name='Mark reviewed',exact=True).click()
        page.get_by_role('button',name='Open Reviewed',exact=True).click()
        ticket.get_by_role('button',name='Return to inbox',exact=True).click()
        page.get_by_role('button',name='Open Inbox',exact=True).click()
        expect(ticket).to_be_visible()
        assert not errors, errors
        browser.close()
        print('Atlas desktop and mobile pages, four portrait videos, workshop topic, weekly navigation and touch-width dispatch passed.')

if __name__=='__main__':
    run_fixture(server.replace('uvicorn.run(',seed+'\nuvicorn.run('),check)
