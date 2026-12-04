"""Submit queue questions through the signed-in chat UI and record the answers."""
import json
import os
from pathlib import Path
from playwright.sync_api import sync_playwright
from browser_moses_office_662 import FIXTURE_SERVER, run_fixture

SERVER = FIXTURE_SERVER.replace('uvicorn.run', """s.calendar_store.create_job({'customer':'Alder Parts Fixture','status':'Parts on Order','date':'2026-12-09','address':'20 QA Way'})
uvicorn.run""")
CASES = [
    ('What parts are we waiting on?', 'Alder Parts Fixture'),
    ("What's left to schedule in the open work queue?", 'Futuristics Machine'),
    ('Show me the parts on order', 'Alder Parts Fixture'),
    ('List the dispatch queue', 'Futuristics Machine'),
    ('Are there any jobs waiting for parts?', 'Alder Parts Fixture'),
    ('Show me the scheduling bin', 'Futuristics Machine'),
]

def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        context = browser.new_context()
        for path, data in [('login',dict(username='officeqa',password='localtest-only-662')),('login-pin',dict(pin='8341'))]:
            assert context.request.post(base+'/auth/'+path,data=data).ok
        page = context.new_page()
        page.goto(base+'/ui')
        page.locator('#workspaceMosesBubble').click()
        failed = 0
        count = int(os.environ.get('QA_TURNS', len(CASES)))
        with Path(os.environ.get('QA_LOG','moses-667.jsonl')).open('w') as log:
            for i in range(count):
                prompt, expected = CASES[i % len(CASES)]
                if count > len(CASES):
                    prefixes = ('', 'Hey Moses, ', 'Okay, ', 'Quick question. ', 'Um, ', 'Hey, ', 'One thing, ', 'Actually, ', 'Office here. ', 'Can you check? ', 'Sorry, ', 'Hi Moses. ')
                    suffixes = ('', ' Please.', ' Thanks.', ' For the office.', ' Just checking.', ' On the planner.', ' In PDS.', ' If you can.', ' Today, please.', ' For our team.', ' On my screen.', ' In the office planner.', ' Show me here.', ' A quick list is fine.', ' In chat.', ' Before we plan the day.', ' For dispatch.', ' Thanks Moses.', ' Just the list.', ' Real quick.', ' For this workspace.', ' Without changing anything.', ' To review.', ' In Open work.', ' With the sites.', ' Just curious.', ' For my review.', ' Just looking.')
                    variant = i // len(CASES)
                    prompt = prefixes[variant % len(prefixes)] + prompt + suffixes[(variant // len(prefixes)) % len(suffixes)]
                field = page.locator('#mosesChatMessage')
                field.fill(prompt)
                with page.expect_response(lambda r:r.url.endswith('/doorks-assistant/chat')) as response:
                    page.locator('#workspaceMosesPanel').get_by_role('button',name='Send message',exact=True).evaluate('(b)=>b.click()')
                answer = response.value.json()['answer']
                passed = expected in answer
                if 'Alder' in expected:
                    passed = passed and 'Futuristics' not in answer
                log.write(json.dumps(dict(prompt=prompt,answer=answer,passed=passed))+'\n')
                log.flush()
                failed += not passed
                if (i+1)%40 == 0:
                    page.reload()
                    if not page.locator('#mosesChatMessage').is_visible():
                        page.locator('#workspaceMosesBubble').click()
            print(f'{count-failed}/{count} browser turns passed',flush=True)
        browser.close()
        assert not failed

if __name__ == '__main__':
    run_fixture(SERVER, check)
