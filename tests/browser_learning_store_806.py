"""Isolated mobile and desktop search, inquiry retries and deferred checkout."""
from playwright.sync_api import expect, sync_playwright
from browser_learning_store_805 import SERVER
from browser_moses_office_662 import run_fixture


def check(base,chrome,screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        errors=[]
        for width in (1280,390,320):
            page=browser.new_page(viewport={'width':width,'height':840})
            page.on('pageerror',lambda error:errors.append(str(error)))
            page.set_default_timeout(6000)
            page.route('**/*',lambda route:route.continue_() if route.request.url.startswith(base+'/') else route.abort())
            page.goto(base+'/software/learning')
            if width <= 720:
                opener=page.locator('.site-header [data-moses-open]')
                expect(opener).to_be_visible()
                opener.click()
                expect(page.locator('[data-moses-panel]')).to_be_visible()
                page.keyboard.press('Escape')
                expect(opener).to_be_focused()
                expect(page.locator('[data-moses-panel]')).to_be_hidden()
            level=page.locator('#course-level')
            search=page.locator('#course-search')
            level.select_option(label='Beginner')
            expect(page.locator('#course-count')).to_have_text('2 of 6 courses')
            search.fill('not-a-real-course')
            expect(page.locator('#no-courses')).to_be_visible()
            page.locator('#course-clear').click()
            expect(search).to_be_focused()
            search.fill('SECURITY')
            expect(page.locator('#course-AI203')).to_be_visible()
            page.locator('.path-cards summary').first.click()
            page.locator('[data-course-link]').first.click()
            expect(page.locator('#course-AI101')).to_be_visible()
            expect(page.locator('#course-count')).to_have_text('6 of 6 courses')
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+1')
            if screenshots:
                page.evaluate("document.getElementById('course-list').scrollIntoView({behavior:'instant'})")
                page.screenshot(path=screenshots/f'finder-{width}.png')

            page.goto(base+'/software/contact?topic=Atlas+Learning&locale=es&product=foundation&discard=example')
            submit=page.get_by_role('button',name='Send inquiry',exact=True)
            name=page.get_by_label('Your name')
            mail=page.get_by_label('Email',exact=True)
            name.fill('Example Student')
            mail.fill(f'test{width}@example.test')
            page.locator('.extra-contact summary').click()
            website=page.locator('[name=company_website]')
            website.fill('example.test/course')
            website.blur()
            expect(website).to_have_value('https://example.test/course')
            # The server saves the first attempt, but the response is lost.
            def offline(route):
                assert route.fetch().ok
                route.abort()
            page.route('**/api/software/inquiries',offline,times=1)
            submit.click()
            expect(page.locator('#result')).to_contain_text('details are still here')
            expect(name).to_have_value('Example Student')
            expect(submit).to_be_enabled()
            with page.expect_response(base+'/api/software/inquiries') as retry:
                submit.click()
            assert retry.value.json()['duplicate']
            assert 'discard' not in retry.value.request.post_data_json['landing_page']
            expect(page.locator('#inquiry-heading')).to_contain_text('already received')
            expect(page.locator('#inquiry-return a')).to_have_attribute('href','/software/learning?locale=es')
            page.locator('#inquiry-another').click()
            expect(page.locator('[name=package]')).to_have_value('Atlas Learning')
            assert 'AI Foundations' in page.locator('[name=notes]').input_value()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+1')

            catalog=page.request.get(base+'/api/atlas-learning/catalog').json()
            catalog.update(mode='live',contentEdition='fixture',translatedCourses=True,availableProducts=['foundation'])
            page.route('**/api/atlas-learning/catalog?*',lambda r:r.fulfill(json=catalog))
            page.goto(base+'/learning?product=teams')
            expect(page.locator('.order-summary')).to_contain_text('Online checkout is unavailable')
            expect(page.get_by_role('button',name='Create account')).to_have_count(0)
            pending=dict(id='fixture-order',productId='foundation',state='checkout_ready',resumeRequestId='fixture-resume')
            me=dict(mode='live',name='Example',courses=[],orders=[pending],availableProducts=['foundation'])
            page.route('**/api/atlas-learning/me',lambda r:r.fulfill(json=me))
            page.route('**/api/atlas-learning/checkout',lambda r:r.fulfill(json={'url':base+'/fake-checkout'}))
            page.route(base+'/fake-checkout',lambda r:r.fulfill(body='Fixture only'))
            page.goto(base+'/learning?product=foundation')
            expect(page.locator('.order-summary')).to_contain_text('previous checkout')
            pay=page.get_by_role('button',name='Continue to Stripe checkout')
            expect(pay).to_be_hidden()
            page.locator('.order-summary summary').click()
            with page.expect_request(base+'/api/atlas-learning/checkout') as payment:
                pay.click()
            assert payment.value.post_data_json['requestId']=='fixture-resume'
            page.wait_for_url(base+'/fake-checkout')
            me['orders']=[dict(id='paid',productId='foundation',state='paid',assigned=1,seats=2,invited=1),pending]
            me['courses']=['AI101','RAI101']
            page.goto(base+'/learning?returned=1')
            expect(page.locator('.learner-order').first).to_contain_text('1 pending invitation')
            expect(page.get_by_role('button',name='Create an invitation')).to_have_count(0)
            expect(page.locator('#status')).to_be_empty()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+1')
            page.close()
            print('Passed Learning search, retry, reserved seats and checkout state at',width)
        browser.close()
        assert not errors,errors


if __name__=='__main__':
    run_fixture(SERVER,check)
