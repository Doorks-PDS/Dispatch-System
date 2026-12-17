"""Regression for a fast session response racing deferred workspace scripts."""
from playwright.sync_api import expect, sync_playwright
from browser_moses_office_662 import run_fixture
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN

DELAY = """
import asyncio
@app.middleware('http')
async def slow_deferred_module(request, call_next):
    if request.url.path == '/static/moses_action_center.js':
        await asyncio.sleep(1.5)
    return await call_next(request)
"""


def check(base, chrome, _):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        ctx = browser.new_context()
        page = ctx.new_page()
        page.route("**/static/moses_action_center.js*", lambda route: route.continue_())
        errors = []
        page.on('pageerror', lambda err: errors.append(str(err)))
        bubble = page.locator('#workspaceMosesBubble')
        page.goto(base+'/ui')
        expect(bubble).to_be_hidden()
        for url, data in [('/auth/login', dict(username='documentqa', password=TEST_PASSWORD)),
                          ('/auth/login-pin', dict(pin=TEST_PIN))]:
            assert ctx.request.post(base+url, data=data).ok
        page.reload()
        expect(page.locator('#navAllJobs')).to_be_visible()
        expect(bubble).to_be_visible()
        bubble.click()
        expect(page.locator('#mosesChatMessage')).to_be_visible()
        assert not errors, errors
        browser.close()
        print('Moses launcher hidden when logged out and ready after fast sign-in with delayed workspace assets.')


if __name__ == '__main__':
    run_fixture(SERVER.replace('uvicorn.run(', DELAY + '\nuvicorn.run('), check)
