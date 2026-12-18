"""Use the real public pages and a disposable inquiry store. Stub checkout locally."""
from playwright.sync_api import expect, sync_playwright
from browser_moses_office_662 import run_fixture

SERVER = """
import os, sys, uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from app.routers import doorks_storefront, atlas_training
from app.services.atlas_training_policy import LearningError
app = FastAPI()
app.state.data_dir = os.environ['DOORKS_DATA_DIR']
app.include_router(doorks_storefront.router)
app.include_router(atlas_training.router)
app.add_exception_handler(LearningError, atlas_training.training_error)
app.mount('/static', StaticFiles(directory='static'))
@app.get('/health')
def health():
    return {}
uvicorn.run(app, host='127.0.0.1', port=int(sys.argv[1]), log_level='error')
"""


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        errors = []
        for width in (1280, 390, 320):
            page = browser.new_page(viewport={'width':width, 'height':850})
            page.set_default_timeout(5000)
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.route('**/*', lambda route: route.continue_() if route.request.url.startswith(base+'/') else route.abort())
            page.goto(base+'/software/learning')
            expect(page.locator('.course-cta')).to_have_count(9)
            expect(page.locator('.subject-icon svg')).to_have_count(6)
            page.locator('.course-rows summary').first.click()
            expect(page.locator('.course-rows ul').first).to_be_visible()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+1'), width
            page.locator('.course-rows summary').first.click()
            if screenshots:
                page.evaluate('window.scrollTo(0,0)')
                page.screenshot(path=screenshots/f'catalog-{width}.png',full_page=True)
            page.locator('#catalog-locale').select_option('es')
            page.get_by_role('button', name='Apply', exact=True).click()
            page.get_by_role('link', name='Try a free lesson').click()
            expect(page.locator('#language')).to_have_value('es')
            page.locator('#language').select_option('ar')
            page.locator('#sample-back').click()
            expect(page.locator('#catalog-locale')).to_have_value('ar')
            expect(page.locator('.single-copy').first).to_have_attribute('dir','rtl')
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+1')
            page.locator('.course-rows .course-cta').first.click()
            expect(page.locator('.order-summary h2')).to_have_attribute('lang','ar')
            expect(page.locator('#course-list-back')).to_have_attribute('href','/software/learning?locale=ar#course-list')
            expect(page.get_by_role('button',name='Create account')).to_have_count(0)
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth+1')
            page.get_by_role('link',name='Ask about this selection').click()
            expect(page.locator('[name=package]')).to_have_value('Atlas Learning')
            note = page.locator('[name=notes]').input_value()
            assert 'Practical AI' in note and 'العربية' in note, note
            page.get_by_label('Your name').fill('Sample Learner')
            page.get_by_label('Email',exact=True).fill(f'learner{width}@example.test')
            with page.expect_response(base+'/api/software/inquiries') as submitted:
                page.get_by_role('button',name='Send inquiry',exact=True).click()
            assert submitted.value.ok
            data = submitted.value.request.post_data_json
            assert data['company'] == data['contact'] and data['package'] == 'Atlas Learning'
            expect(page.locator('#inquiry-success')).to_be_visible()
            page.goto(base+'/software/learning')
            page.get_by_role('link',name='Ask about a workshop').click()
            expect(page.locator('[name=package]')).to_have_value('On-site AI training')
            assert page.locator('[name=company]').evaluate('el=>el.required')
            page.goto(base+'/software/contact?topic=Atlas+Learning&product=course-rsi')
            expect(page.locator('[name=notes]')).to_have_value('')
            page.goto(base+'/learning?product=missing')
            expect(page.get_by_role('link', name='Browse available courses')).to_be_visible()

            # Test a paid learner, a fresh checkout, and a missing payment link.
            catalog=page.request.get(base+'/api/atlas-learning/catalog').json()
            catalog.update(mode='live',contentEdition='fixture',translatedCourses=True)
            me=dict(mode='live',name='Learner',availableProducts=['foundation'],courses=[],orders=[])
            page.route('**/api/atlas-learning/catalog?*',lambda r:r.fulfill(json=catalog))
            page.route('**/api/atlas-learning/me',lambda r:r.fulfill(json=me))
            page.route('**/api/atlas-learning/checkout',lambda r:r.fulfill(json={'url':base+'/fake-checkout'}))
            page.route(base+'/fake-checkout',lambda r:r.fulfill(body='Fixture only'))
            page.goto(base+'/software/learning')
            page.locator('.path-cards .course-cta').first.click()
            with page.expect_request(base+'/api/atlas-learning/checkout') as payment:
                page.get_by_role('button',name='Continue to Stripe checkout').click()
            assert payment.value.post_data_json['productId']=='foundation'
            page.wait_for_url(base+'/fake-checkout')
            me['courses']=['AI101','RAI101']
            page.goto(base+'/learning?product=foundation')
            expect(page.locator('.order-summary')).to_contain_text('already have access')
            expect(page.locator('.order-summary button')).to_have_count(0)
            page.goto(base+'/learning?product=teams')
            expect(page.locator('.order-summary')).to_contain_text('Online checkout is unavailable')
            page.get_by_role('link', name='Ask about this selection').click()
            assert 'Complete Business AI' in page.locator('[name=notes]').input_value()
            page.close()
            print('Passed Atlas Learning preview, selection, checkout and inquiry flows at',width)
        browser.close()
        assert not errors, errors


if __name__ == '__main__':
    run_fixture(SERVER, check)
