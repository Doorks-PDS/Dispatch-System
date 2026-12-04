"""Exercise spontaneous follow-ups through the signed-in chat with a disposable user."""
from playwright.sync_api import sync_playwright
from browser_moses_office_662 import FIXTURE_SERVER, run_fixture

SERVER = FIXTURE_SERVER.replace("uvicorn.run(", """
from datetime import date
from app.services import moses_schedule_lookup
moses_schedule_lookup.office_today=lambda: date(2026,12,4)
s.calendar_store.create_job({'customer':'Juniper Medical','job_number':'1126-54','date':'2026-11-11'})
uvicorn.run(""")

CASES = [
    [('Um, could you move job number 1126–54 to tomorrow?', 'Juniper Medical'),
     ('Actually, make that next Friday instead.', '2026-12-11'),
     ('Actually, scratch that.', 'Canceled')],
    [('Create a task to collect door samples, leave it unscheduled', 'collect door samples'),
     ('Before I confirm, what are you going to change?', 'collect door samples'),
     ('Scratch that request Mozza send message', 'Canceled')],
    [('Create a new job for Alexandria Properties at 9191 Town Center Drive. Lobby door sticks.', 'Alexandria Properties'),
     ('Never mind, cancel that.', 'Canceled')],
    [('Move job #1126-54 to 12/10/26', '2026-12-10'),
     ('No, I meant 12/09/26.', '2026-12-09'),
     ('yes confirm Mozza send message', 'Moved Juniper Medical'),
     ('Show me the daily schedule for December 9, 2026', 'Juniper Medical')],
]


def check(base, chrome, screenshots):
    errors = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        for turns in CASES:
            ctx = browser.new_context()
            for path, data in [('login', dict(username='officeqa', password='localtest-only-662')), ('login-pin', dict(pin='8341'))]:
                assert ctx.request.post(base+'/auth/'+path, data=data).ok
            page = ctx.new_page()
            page.goto(base+'/ui')
            page.locator('#workspaceMosesBubble').click()
            panel = page.locator('#workspaceMosesPanel')
            for prompt, expected in turns:
                panel.locator('#mosesChatMessage').fill(prompt)
                with page.expect_response(lambda r:r.url.endswith('/doorks-assistant/chat')) as reply:
                    panel.get_by_role('button',name='Send message',exact=True).click()
                answer = reply.value.json()['answer']
                print(prompt, '→', answer, flush=True)
                if expected.casefold() not in answer.casefold():
                    errors.append((prompt, expected, answer))
            ctx.close()
        browser.close()
    assert not errors, errors

if __name__=='__main__':
    run_fixture(SERVER, check)
