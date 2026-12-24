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
LOCALES = {item['id']: item['direction'] for item in REG['locales']}
SCENARIOS = dict(AI101='sales', RAI101='people', AI201='sales',
                 AI202='market', AI203='people', AI301='pilot')
BASE = 'https://atlas.test'
API = '/api/atlas-learning/courses/'
STATIC = '/static/atlas_courses/'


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


def switch_language(page, locale):
    page.select_option('#language', locale)
    expect(page.locator('html')).to_have_attribute('lang', locale)
    expect(page.locator('html')).to_have_attribute('dir', LOCALES[locale])
    expect(page.locator('#language')).to_be_enabled()
    expect(page.locator('#language')).to_have_value(locale)
    ui = page.evaluate('id => window.AtlasLanguage.ui(id)', locale)
    assert ui, f'Language pack unavailable for {locale}'
    return ui


def check_width(page):
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1'), page.url


def check_lessons(page, cid, course, visited):
    lab = page.locator('details.transfer-lab')
    meter = page.locator('#progress')
    for locale in LOCALES:
        strings = switch_language(page, locale)['lesson']
        entries = page.evaluate('([id, c]) => window.AtlasLanguage.practice(id)[c]', [locale, cid])
        for index, mid in enumerate(course['moduleIds']):
            page.locator(f'button[data-module="{index}"]').click()
            expect(page.locator('#view-title')).to_have_text('Lesson ' + mid)
            expect(lab).to_be_visible()
            summary = lab.locator(':scope > summary')
            expect(summary).to_contain_text(strings['more'])
            summary.click()
            lab.locator(':scope > details > summary').click()
            expect(lab.locator('details[open]')).to_be_visible()
            # Arabic mathText isolates LTR arithmetic without changing its content.
            rendered = lab.text_content().replace('\u2066', '').replace('\u2069', '')
            entry = entries[mid]
            for key in ('exercise', 'model', 'transfer'):
                assert entry[key].strip() and entry[key] in rendered, (locale, cid, mid, key)
            assert entry['exercise'] not in visited[locale]
            visited[locale].add(entry['exercise'])
            expect(meter).to_have_js_property('value', 1)
        page.click('#resources')
        href = f'/learning/business?locale={locale}#{SCENARIOS[cid]}'
        link = page.locator(f'#view a[href="{href}"]')
        expect(link).to_be_visible()
        expect(link).to_contain_text(strings['relatedTab'])


def check_localized_planner(page):
    page.set_viewport_size(dict(width=320, height=800))
    page.click('[data-reset]')
    page.fill('textarea[name=owner]', 'Edited example')
    status = page.locator('.pilot-result [data-value=status]')
    for locale in LOCALES:
        ui = switch_language(page, locale)
        expect(page.locator('h1')).to_have_text(ui['header']['plan'])
        expect(page.locator('[data-sheet=example]')).to_have_text(ui['tool']['example'])
        expect(page.locator('textarea[name=owner]')).to_have_value('Edited example')
        expect(page.locator('textarea[name=task]')).to_have_value(ui['sample']['task'])
        expect(page.locator('#pilot-print [data-value=task]')).to_have_text(ui['sample']['task'])
        expect(status).to_have_text(ui['math']['revise'])
        delta = ui['math']['saved'].format(120, 25)
        expect(page.locator('.pilot-result [data-value=delta]')).to_have_text(delta)
        check_width(page)

    # Edited numbers and the two scratchpads survive a language change independently.
    ui = switch_language(page, 'ar')
    page.fill('input[name=passed]', '39')
    expect(status).to_have_text(ui['math']['ready'])
    page.click('[data-sheet=own]')
    expect(page.locator('textarea[name=task]')).to_have_attribute('placeholder', ui['hint']['task'])
    page.fill('textarea[name=task]', 'My own pilot')
    switch_language(page, 'en')
    expect(page.locator('textarea[name=task]')).to_have_value('My own pilot')
    expect(page.locator('#pilot-print [data-value=task]')).to_have_text('My own pilot')
    page.click('[data-sheet=example]')
    expect(page.locator('input[name=passed]')).to_have_value('39')
    expect(status).to_have_text('Ready for manager review')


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
        if path.startswith(STATIC) and path.endswith(('.js', '.css')):
            asset = (ASSETS / path[len(STATIC):]).resolve()
            if ASSETS in asset.parents and asset.is_file():
                return route.fulfill(path=asset)
            return route.abort()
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
    assert len(LOCALES) == 11
    visited = {locale: set() for locale in LOCALES}
    for cid, course in COURSES.items():
        progress.clear()
        progress[course['moduleIds'][0]] = dict(completed=True)
        page.goto(f'{BASE}/learning/course/{cid}?locale=en')
        expect(page.locator('#course-code')).to_have_text(cid)
        expect(page.locator('#view-title')).to_have_text('Lesson ' + course['moduleIds'][1])
        check_lessons(page, cid, course, visited)
        assert not posts, posts

    assert all(len(items) == 38 for items in visited.values())
    assert all(visited['en'].isdisjoint(items) for key, items in visited.items() if key != 'en')

    progress.clear()
    progress['a1'] = dict(completed=True)
    page.set_viewport_size(dict(width=390, height=840))
    page.goto(f'{BASE}/learning/course/AI101?locale=en')
    lab.locator(':scope > summary').click()
    lab.locator(':scope > details > summary').click()
    check_width(page)
    switch_language(page, 'ar')
    expect(page.locator('#view-title')).to_have_text('Lesson a2')
    lab.locator(':scope > summary').click()
    lab.locator(':scope > details > summary').click()
    check_width(page)
    switch_language(page, 'en')
    page.click('#next')
    expect(lab).to_have_count(0)
    page.click('#next')
    page.fill('#practice-0', 'Five')
    page.click('#reveal')
    page.check('[data-rubric="0"]')
    for locale in ('ar', 'en'):
        switch_language(page, locale)
        expect(page.locator('#practice-0')).to_have_value('Five')
        expect(page.locator('[data-rubric="0"]')).to_be_checked()
        expect(meter).to_have_js_property('value', 1)
        check_width(page)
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

    page.route('**/locales/fr.js*', lambda route: route.abort(), times=1)
    page.goto(f'{BASE}/learning/course/AI101?locale=fr')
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
    expect(page.locator('#catalog')).to_have_attribute('href', '/software/learning?locale=ar')
    expect(page.locator('html')).to_have_attribute('dir', 'rtl')
    arabic = page.evaluate("() => window.AtlasLanguage.load('ar')")
    expect(page.locator('h1')).to_have_text(arabic['ui']['header']['title'])
    check_width(page)
    page.evaluate("window.print = () => window.sheet = document.querySelector('#handout').innerHTML")
    page.click('#pack')
    expect(page.locator('#handout article')).to_have_count(4)
    for case in arabic['cases'].values():
        expect(page.locator('#handout')).to_contain_text(case['title'])
    page.evaluate("dispatchEvent(new Event('afterprint'))")
    switch_language(page, 'en')
    expect(page.locator('#catalog')).to_have_attribute('href', '/software/learning?locale=en')
    for i, case in enumerate(page.evaluate("window.ATLAS_CASES")):
        page.set_viewport_size(dict(width=(320, 390, 1280, 1440)[i], height=800))
        page.click(f'.case-link[href="#{case["id"]}"]')
        expect(page.locator('h1')).to_have_text(case['title'])
        page.click('#present')
        page.keyboard.press('ArrowRight')
        page.keyboard.press('ArrowRight')
        expect(page.locator('.slide')).to_contain_text(case['question'])
        check_width(page)
        page.keyboard.press('Escape')
        page.click('#decide')
        for j, option in sorted(enumerate(case['options']), key=lambda x: x[1]['correct']):
            page.check(f'input[name="choice"][value="{j}"]')
            page.click('#check')
            expect(page.locator('#feedback')).to_contain_text(option['feedback'])
            assert page.locator('#write').is_visible() == option['correct']
            if i == 0 and option['correct']:
                translated = arabic['cases'][case['id']]
                switch_language(page, 'ar')
                expect(page.locator('h1')).to_have_text(translated['title'])
                expect(page.locator(f'input[name=choice][value="{j}"]')).to_be_checked()
                expect(page.locator('#feedback')).to_contain_text(translated['options'][j]['feedback'])
                expect(page.locator('#write')).to_be_visible()
                check_width(page)
                switch_language(page, 'en')
        page.click('#write')
        page.click('#compare')
        expect(page.locator('#notice')).to_contain_text('Write your response')
        draft = 'Check <em>this</em> fictional recommendation'
        page.fill('#response', draft)
        page.click('#compare')
        expect(page.locator('.model').first).to_have_text(case['example'])
        if i == 0:
            page.check('[data-item="0"]')
            switch_language(page, 'ar')
            expect(page.locator('#response')).to_have_value(draft)
            expect(page.locator('[data-item="0"]')).to_be_checked()
            expect(page.locator('[data-item="1"]')).not_to_be_checked()
            expect(page.locator('.model').first).to_have_text(arabic['cases'][case['id']]['example'])
            check_width(page)
            switch_language(page, 'en')
            expect(page.locator('#response')).to_have_value(draft)
        for box in page.locator('[data-item]').all():
            box.check()
        page.click('#finish')
        expect(page.locator('#takeaway')).to_be_visible()
        page.click('#print')
        assert page.locator('#handout em').count() == 0
        assert case['example'] in page.locator('#handout').text_content()
        page.evaluate("dispatchEvent(new Event('afterprint'))")
        check_width(page)
        page.click('a.back')
    expect(page.locator('.section-line')).to_contain_text('4 of 4')
    for locale in LOCALES:
        ui = switch_language(page, locale)
        expect(page.locator('.section-line')).to_contain_text(ui['home']['reviewed'].format(4, 4))
        expect(page.locator('#catalog')).to_have_attribute('href', '/software/learning?locale=' + locale)
        if locale != 'en':
            cases = page.evaluate('async id => (await window.AtlasLanguage.load(id)).cases', locale)
            for case_id, case in cases.items():
                expect(page.locator(f'.case-link[href="#{case_id}"] h3')).to_have_text(case['title'])
    switch_language(page, 'en')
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
    check_localized_planner(page)
    assert len(posts) == 1 and not errors, (posts, errors)
    print(f'Passed 38 exercises in {len(visited)} languages, mobile save, resume, denied access, '
          'localized cases, worksheets and pilot plans.')


if __name__ == '__main__':
    with sync_playwright() as pw:
        chrome = which('chromium')
        if chrome and run([chrome, '--version'], capture_output=True).returncode:
            chrome = None
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        check(browser.new_page(viewport=dict(width=1280, height=840)))
        browser.close()
