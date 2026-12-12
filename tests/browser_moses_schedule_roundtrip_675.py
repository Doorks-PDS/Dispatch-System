"""Type rescheduling conversations into the signed-in PDS UI and verify each stored visit."""
import json
import os
from datetime import date, timedelta

from playwright.sync_api import sync_playwright
from browser_moses_office_662 import FIXTURE_SERVER, run_fixture

START = int(os.environ.get('CASE_START', '0'))
COUNT = int(os.environ.get('CASE_COUNT', '3'))
ROWS = [
    dict(customer=f"{['Harbor', 'Mesa', 'Summit', 'Canyon'][i%4]} Service Site {i+1}", status="Scheduled",
         job_number=f'1126-{1000+i}', date=(date(2026,11,1)+timedelta(days=i%28)).isoformat())
    for i in range(START, START+COUNT)
]
SERVER = FIXTURE_SERVER.replace('uvicorn.run(', f"for row in {ROWS!r}: s.calendar_store.create_job(row)\nuvicorn.run(")


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx = browser.new_context()
        for path, data in [('login', dict(username='officeqa',password='localtest-only-662')), ('login-pin',dict(pin='8341'))]:
            assert ctx.request.post(base+'/auth/'+path,data=data).ok
        page = ctx.new_page()
        page.set_default_timeout(10000)
        for offset,row in enumerate(ROWS):
            if offset % 5 == 0:
                page.goto(base+'/ui')
                if not page.locator('#mosesChatMessage').is_visible():
                    page.locator('#workspaceMosesBubble').click()
            def turn(prompt, expected):
                page.locator('#mosesChatMessage').fill(prompt)
                with page.expect_response(lambda r:r.url.endswith('/doorks-assistant/chat')) as resp:
                    page.locator('#workspaceMosesPanel').get_by_role('button',name='Send message',exact=True).evaluate('(b)=>b.click()')
                answer=resp.value.json()['answer']
                print(json.dumps([prompt,answer]),flush=True)
                assert expected.casefold() in answer.casefold(), (prompt,answer,expected)
            i = START+offset
            number = row['job_number'].replace('-', ['-', '–', '—', '‑'][i%4])
            job = f"{row['customer']} job number {number}"
            dest = 1+i%12
            prefix = ['Please move','Could you reschedule','Um, move','Hey Moses, move'][i%4]
            turn(f'{prefix} {job} to 12/{dest}/26',row['date']+' → '+f'2026-12-{dest:02}')
            corrected = f'12/{dest+14}/26'
            correction = ['Actually, make that {} instead.', 'No, I meant {}.', 'Change it to {}.', 'Sorry, {} please.'][i%4]
            turn(correction.format(corrected),row['date']+' → '+f'2026-12-{dest+14:02}')
            turn('Before I confirm, what are you going to change?', row['customer'])
            cancel = (i//4+i)%2 == 0
            turn('Scratch that request' if cancel else 'Yes confirm Mozza send message',
                 'Canceled' if cancel else 'Moved '+row['customer'])
            actual = row['date'] if cancel else f'2026-12-{dest+14:02}'
            turn('Show me the daily schedule for '+actual,row['customer'])
        browser.close()

if __name__=='__main__':
    run_fixture(SERVER,check)
