"""Offline player regression. Run with python tests/browser_atlas_practice.py."""
import json
from pathlib import Path
from shutil import which
from subprocess import run
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / 'static/atlas_courses'
REG = json.loads((ROOT / 'app/assets/atlas_training/registry.json').read_text(encoding='utf-8'))
COURSES = {c['id']: c for c in REG['courses'] if c['salesChannel'] == 'self_service'}
BASE = 'https://atlas.test'
API = '/api/atlas-learning/courses/'


def fixture(course, locale, progress):
    """Use real public identifiers with synthetic lesson and question content."""
    modules = [
        dict(id=mid, title=f'Lesson {mid}', summary='A fictional example.', minutes=5,
             objectives=['Review a draft.'], sources=[], sections=[], takeaways=['Check the source.'],
             worked=dict(title='Review', source='Five items', result='Five',
                         steps=[dict(title='Count', body='Check the quantity.')]),
             practice=dict(title='Count', instructions='Enter the quantity.',
                           fields=[dict(label='Quantity', placeholder='Items')],
                           modelAnswer='Five', rubric=['Checked the count']),
             check=dict(question='How many?', explanation='The list has five items.',
                        transfer='Check your list.', options=[
                            dict(text='Two', feedback='Count again.'),
                            dict(text='Five', feedback='Correct.')]))
        for mid in course['moduleIds']
    ]
    model = dict(id=course['id'], title=course['title'], version=course['version'],
                 locale=locale, modules=modules, sources=[], outcomes=[], final=[dict(id='mock')])
    return dict(course=model, locale=locale, progress=dict(modules=progress))


def check(page):
    posts, errors, progress = [], [], {}
    page.set_default_timeout(5000)
    page.on('pageerror', lambda error: errors.append(str(error)))

    # Fulfill every request locally, including the real course shell and scripts.
    def handle(route):
        req = route.request
        url = urlsplit(req.url)
        path = url.path
        if req.method != 'GET':
            posts.append((path, req.post_data_json, req.headers.get('x-atlas-learning')))
            if path == API + 'AI101/modules/a2':
                progress['a2'] = dict(completed=True)
                return route.fulfill(json=dict(correct=True, completed=True))
            return route.abort()
        if not req.url.startswith(BASE + '/'):
            return route.abort()
        if path == '/learning/business':
            return route.fulfill(path=ASSETS / 'business.html')
        if path.startswith('/learning/course/'):
            return route.fulfill(path=ASSETS / 'course.i18n.html')
        if path.startswith('/static/atlas_courses/') and path.endswith(('.js', '.css')):
            return route.fulfill(path=ASSETS / Path(path).name)
        if path.startswith(API):
            cid = path[len(API):]
            if cid not in COURSES:
                return route.fulfill(status=403, json={})
            locale = parse_qs(url.query)['locale'][0]
            return route.fulfill(json=fixture(COURSES[cid], locale, progress))
        return route.abort()

    page.route('**/*', handle)
    lab = page.locator('details.transfer-lab')
    meter = page.locator('#progress')
    visited = set()
    for cid, course in COURSES.items():
        progress.clear()
        progress[course['moduleIds'][0]] = dict(completed=True)
        page.goto(f'{BASE}/learning/course/{cid}?locale=en')
        expect(page.locator('#course-code')).to_have_text(cid)
        expect(page.locator('#view-title')).to_have_text('Lesson ' + course['moduleIds'][1])
        for index, mid in enumerate(course['moduleIds']):
            page.locator(f'button[data-module="{index}"]').click()
            expect(page.locator('#view-title')).to_have_text('Lesson ' + mid)
            expect(lab).to_be_visible()
            lab.locator(':scope > summary').click()
            lab.locator(':scope > details > summary').click()
            expect(lab.locator('details[open]')).to_be_visible()
            entry = page.evaluate('([c, m]) => window.ATLAS_PRACTICE[c][m]', [cid, mid])
            for key in ('exercise', 'model', 'transfer'):
                assert entry[key].strip()
                expect(lab).to_contain_text(entry[key])
            assert entry['exercise'] not in visited
            visited.add(entry['exercise'])
            expect(meter).to_have_js_property('value', 1)
            assert not posts, posts

        page.click('#resources')
        expect(page.locator('#view a[href^="/learning/business#"]')).to_be_visible()

    assert len(visited) == 38
    page.click('button[data-module="0"]')
    # Exercise locale switching, including RTL, with the same progress.
    for locale in [item['id'] for item in REG['locales'] if item['id'] != 'en'] + ['en']:
        page.select_option('#language', locale)
        expect(page.locator('html')).to_have_attribute('lang', locale)
        expect(lab).to_have_count(int(locale == 'en'))
        expect(meter).to_have_js_property('value', 1)

    progress.clear()
    progress['a1'] = dict(completed=True)
    page.set_viewport_size(dict(width=390, height=840))
    page.goto(f'{BASE}/learning/course/AI101?locale=en')
    lab.locator(':scope > summary').click()
    lab.locator(':scope > details > summary').click()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
    page.click('#next')
    expect(lab).to_have_count(0)
    page.click('#next')
    page.fill('#practice-0', 'Five')
    page.click('#reveal')
    page.check('[data-rubric="0"]')
    page.click('#practice-done')
    assert not posts
    page.check('input[name="check"][value="1"]')
    page.click('#check-answer')
    expect(meter).to_have_js_property('value', 2)
    assert posts == [(API + 'AI101/modules/a2', dict(
        version=COURSES['AI101']['version'], answer=1, practiceReviewed=True), '1')]
    page.reload()
    expect(page.locator('#view-title')).to_have_text('Lesson a3')
    expect(meter).to_have_js_property('value', 2)

    # A missing optional supplement cannot block the original lessons.
    page.route('**/lesson-practice.js*', lambda route: route.abort(), times=1)
    page.reload()
    expect(page.locator('#view-title')).to_have_text('Lesson a3')
    expect(meter).to_have_js_property('value', 2)
    expect(lab).to_have_count(0)

    page.goto(f'{BASE}/learning/course/denied?locale=en')
    expect(page.locator('#view a[href="/learning"]')).to_be_visible()
    expect(lab).to_have_count(0)
    expect(page.locator('#activity')).to_have_count(0)
    # Run the public workshop apart from learner progress. Use the real data,
    # including each distractor, without accessing a live account.
    page.goto(BASE + '/learning/business?locale=ar')
    expect(page.locator('#catalog')).to_have_attribute('href','/software/learning?locale=ar')
    page.evaluate("window.print = () => window.sheet = document.querySelector('#handout').innerHTML")
    page.click('#pack')
    assert page.locator('#handout article').count() == 4
    page.evaluate("dispatchEvent(new Event('afterprint'))")
    for i, case in enumerate(page.evaluate("window.ATLAS_CASES")):
        page.set_viewport_size(dict(width=(320, 390, 1280, 1440)[i], height=800))
        page.click(f'.case-link[href="#{case["id"]}"]')
        expect(page.locator('h1')).to_have_text(case['title'])
        page.click('#present')
        page.keyboard.press('ArrowRight')
        page.keyboard.press('ArrowRight')
        expect(page.locator('.slide')).to_contain_text(case['question'])
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
        page.keyboard.press('Escape')
        page.click('#decide')
        for j, option in sorted(enumerate(case['options']), key=lambda x:x[1]['correct']):
            page.check(f'input[name="choice"][value="{j}"]')
            page.click('#check')
            expect(page.locator('#feedback')).to_contain_text(option['feedback'])
            assert page.locator('#write').is_visible() == option['correct']
        page.click('#write')
        page.click('#compare')
        expect(page.locator('#notice')).to_contain_text('Write your response')
        page.fill('#response', 'Check <em>this</em> fictional recommendation')
        page.click('#compare')
        expect(page.locator('.model').first).to_have_text(case['example'])
        for box in page.locator('[data-item]').all():
            box.check()
        page.click('#finish')
        expect(page.locator('#takeaway')).to_be_visible()
        page.click('#print')
        assert page.locator('#handout em').count() == 0
        assert case['example'] in page.locator('#handout').text_content()
        page.evaluate("dispatchEvent(new Event('afterprint'))")
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
        page.click('a.back')
    expect(page.locator('.section-line')).to_contain_text('4 of 4')
    page.click('.opening a[href="#plan"]')
    result = page.locator('.pilot-result')
    expect(result).to_contain_text('120 min saved (25%)')
    expect(result).to_contain_text('Revise and retest')
    page.fill('input[name=passed]', '39')
    expect(result).to_contain_text('Ready for manager review')
    page.fill('input[name=passed]', '41')
    expect(result).to_contain_text('Check your figures')
    page.select_option('[name=stopped]', 'yes')
    expect(result).to_contain_text('Pause the pilot')
    assert len(posts) == 1 and not errors, (posts, errors)
    print(f'Passed {len(visited)} practice exercises, language switching, mobile save, resume and denied access.')


if __name__ == '__main__':
    with sync_playwright() as pw:
        chrome = which('chromium')
        if chrome and run([chrome, '--version'], capture_output=True).returncode:
            chrome = None
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        check(browser.new_page(viewport=dict(width=1280, height=840)))
        browser.close()
