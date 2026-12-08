"""Exercise the shared absence buttons and billing sources against a disposable PDS server."""
from playwright.sync_api import sync_playwright, expect
from browser_document_flags_668 import SERVER
from browser_moses_office_662 import run_fixture

SEED = """
import json
from pathlib import Path
people=[]
for n in ['Sam Service','Ali Service']:
    people.append(s.employees_store.create(dict(name=n,role='tech')))
s.users_store.create_user(username='field678',name='Sam Service',role='tech',email='tech678@example.test',
    password='localtest-only-678',pin='4378',active=True)
s.users_store.create_user(username='peer678',name='Ali Service',role='tech',email='peer678@example.test',password='fixture-pass-678',pin='2768',active=True)
j=s.calendar_store.create_job(dict(kind='dispatch',customer='Billing 678 Fixture',date='2026-12-07',
    address='7067 Friars Road San Diego California',status='Dispatch'))
forms=[dict(id='f1',technician_name='Sam Service',form_date='2026-12-04',door_location='Front entry',
    door_type='Storefront door',tech_notes='Removed the damaged closer arm. Installed the new closer arm.',
    time_in='09:00',time_out='11:00',form_kind='completion'),
    dict(id='f2',technician_name='Ali Service',form_date='2026-12-04',door_location='Rear exit',
    door_type='Man door',tech_notes='Replaced the threshold.',time_in='09:00',time_out='10:30',form_kind='completion')]
s.calendar_store.update_job(j['id'],dict(completion_forms=forms))
folder=Path(s.data_dir)/'pds_purchase_orders';folder.mkdir(exist_ok=True)
(folder/'records.json').write_text(json.dumps([dict(id='po678',vendor='Hardware Supply',po_number='PO-00678',
    job_id=j['id'],work_order=j['job_number'],customer=j['customer'],status='Draft',total='100',quantity='1',
    unit_cost='100',description='Closer arm',notes='Private office',date='2026-12-04',created_by='Office Tester')]))
"""

def check(base,chrome,shots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        office=browser.new_context(viewport=dict(width=1200,height=900),timezone_id='America/Los_Angeles')
        staff=browser.new_context(viewport=dict(width=390,height=844),timezone_id='America/Los_Angeles')
        for ctx,user,password,pin in [(office,'officeqa','localtest-only-662','8341'),(staff,'field678','localtest-only-678','4378')]:
            assert ctx.request.post(base+'/auth/login',data=dict(username=user,password=password)).ok
            assert ctx.request.post(base+'/auth/login-pin',data={'pin':pin}).ok
        p=office.new_page();p.set_default_timeout(8000)
        p.on('dialog',lambda d:d.accept())
        p.on('pageerror',lambda e:print('Browser error',str(e),flush=True))
        p.goto(base+'/ui');rail=p.locator('.pds-calendar-rail')
        rail.get_by_role('button',name='Billing 678 Fixture').first.click()
        ticket=p.locator('.drawer').last
        ticket.get_by_label('Status for PO-00678').select_option('Ordered')
        expect(ticket.get_by_role('button',name='Move to Open Work')).to_be_visible()
        item=lambda:office.request.get(base+'/pds-scheduling/calendar-queue?q=Billing+678').json()['items'][0]
        expect(p.get_by_label('Status for PO-00678')).to_have_value('Ordered')
        assert item()['status']=='Parts on Order'
        with p.expect_response(lambda r:r.url.endswith('/unplace')) as result:
            p.get_by_role('button',name='Move to Open Work').click()
        assert result.value.ok and item()['previous']==''
        print('Online PO ordered, job moved to Parts on Order, explicit unplacement cleared its date.',flush=True)
        p.get_by_label('Update PDS job status').select_option('Complete')
        p.get_by_role('button',name='Invoice',exact=True).filter(visible=True).last.click()
        with p.expect_response(lambda r:r.url.endswith('/documents/auto-description') and len(r.request.post_data_json['completion_forms'])==1) as description:
            p.locator('#doc_source_form').select_option('idx:0')
        crew_qty=p.locator('#doc_items input[data-k="qty"]').last
        expect(crew_qty).to_have_value('2')
        p.get_by_role('button',name='Reported labor & parts').click()
        expect(p.locator('.drawer').last).to_contain_text('Crew · 2 hr')
        p.locator('.drawer-close').last.click()
        p.get_by_title('Review field paperwork',exact=True).click()
        expect(p.locator('.drawer').last).to_contain_text('Sam Service')
        expect(p.locator('.drawer').last).not_to_contain_text('threshold')
        p.locator('.drawer-close').last.click()
        crew_qty.fill('2.5')
        chosen=description.value.request.post_data_json['completion_forms']
        assert [f['id'] for f in chosen]==['f1']
        expect(p.locator('#doc_work')).to_be_visible()
        text=p.locator('#doc_work').input_value().lower()
        assert 'closer arm' in text and 'threshold' not in text
        assert p.locator('#doc_items tr').evaluate_all("""rows=>rows.some(tr=>tr.querySelector('[data-k=description]')?.value.includes('Crew') && tr.querySelector('[data-k=qty]').value==='2.5')""")
        field=p.locator('#doc_items input[data-k="code"]').last
        field.fill('TEST6')
        p.get_by_role('option',name='TEST668',exact=False).last.click()
        assert p.locator('#doc_items input[data-k="description"]').last.input_value()=='Commercial door closer'
        print('Selected description excluded the second worker’s repair; crew hours stayed editable; inline SKU selection worked.',flush=True)
        p.goto(base+'/ui');p.locator('#navFormsTimeCard').click()
        p.get_by_role('button',name='Out sick',exact=False).click()
        leave=p.locator('.pds-sick-review')
        leave.get_by_role('combobox').select_option(label='Sam Service')
        leave.locator('summary').click();leave.get_by_role('checkbox',name='Ali Service').check()
        leave.get_by_label('Start date').fill('2026-12-09')
        leave.get_by_role('button',name='Record out sick').click()
        expect(leave).to_contain_text('appears in Time Off and Time Card')
        rows=office.request.get(base+'/timecards?month=2026-12').json()['items']
        assert {r['technician_name'] for r in rows if r.get('is_sick')}=={'Ali Service','Sam Service'}
        rows=staff.request.get(base+'/timecards?month=2026-12').json()['items']
        assert {r['technician_name'] for r in rows if r.get('is_sick')}=={'Sam Service'}
        p.goto(base+'/ui');p.locator('#workspaceMosesBubble').click()
        chat=p.locator('#workspaceMosesPanel')
        chat.locator('#mosesChatMessage').fill('Record holiday pay for Sam Service on 2026-12-25, four hours for Christmas.')
        with p.expect_response(lambda r:r.url.endswith('/doorks-assistant/chat')) as reply:
            chat.get_by_role('button',name='Send message',exact=True).click()
        assert reply.value.json()['holiday_draft']['hours']==4,reply.value.text()
        expect(chat.get_by_role('checkbox',name='Sam Service',exact=True)).to_be_checked()
        chat.get_by_role('button',name='Review holiday time').click()
        chat.get_by_role('button',name='Record holiday timecards').click()
        expect(chat.locator('.holiday-entry')).to_contain_text('Recorded.')
        leaves=staff.request.get(base+'/timeoff').json()['items']
        assert any(x.get('reason')=='holiday' and x['holiday_hours']==4 for x in leaves)
        print('Two-person sick entry, field privacy, and an office holiday requested in Moses and confirmed in chat passed.',flush=True)
        p.goto(base+'/ui');p.locator('#navDataCenter').click()
        p.get_by_role('button',name='Employee Activity',exact=True).click()
        p.locator('.pds-activity-tools').get_by_role('button',name='Supporting activity',exact=False).click()
        p.locator('.drawer').last.get_by_role('button',name='Time card',exact=False).click()
        expect(p.locator('.drawer').last).to_contain_text('Sam Service')
        expect(p.locator('.drawer').last).to_contain_text('Ali Service')
        print('Employee Activity opened the timecard records in a side panel.',flush=True)
        browser.close()

if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run',SEED+'\nuvicorn.run'),check)
