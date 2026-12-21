"""Read and correct a split receipt on a phone, authorize it, and verify the office totals."""
import json
from playwright.sync_api import expect, sync_playwright
from browser_calendar_664 import SERVER, run_fixture

# Only the image reader is simulated. Exercise its real parser, save, approval and report.
VISION = """
import os, httpx
from datetime import datetime
os.environ['DOORKS_ACCOUNTING_PIN']='9660'
os.environ['OPENAI_API_KEY']='local-receipt-fixture'
original_post=httpx.AsyncClient.post
async def fixture_post(self,url,**opts):
 if url != 'https://api.openai.com/v1/responses':
  return await original_post(self,url,**opts)
 fields=dict(vendor='Mixed Supply',date=datetime.now().date().isoformat(),amount='50.00',category='Parts & Materials',
             document_type='Receipt',expense_lines=[dict(description='Closer arm',amount='40.00',category='Parts & Materials'),
             dict(description='Drill bit',amount='10.00',category='Office Supplies')])
 return httpx.Response(200,request=httpx.Request('POST',url),json={'output':[{'content':[{'type':'output_text','text':json.dumps(fields)}]}]})
httpx.AsyncClient.post=fixture_post
"""
def login(ctx,base,name):
    assert ctx.request.post(base+'/auth/login',data={'username':name,'password':'localtest-only-662'}).ok
    assert ctx.request.post(base+'/auth/login-pin',data={'pin':'8341'}).ok

def check(base,chrome,screenshots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        tech=browser.new_context(viewport={'width':1100,'height':900})
        login(tech,base,'techrailqa')
        p=tech.new_page()
        p.goto(base+'/ui')
        p.set_default_timeout(9000)
        for nav,title in [('navFormsTimeCard','Fill time card'),('navTakeoffs','Fill takeoff measurements')]:
            p.locator('#'+nav).click()
            tool=p.get_by_title(title,exact=True)
            expect(tool).to_have_text('Moses')
            tool.focus();tool.press('Enter')
            assert tool.evaluate("e=>e.tagName==='SUMMARY'?e.parentElement.open:e.getAttribute('aria-expanded')==='true'")
            tool.press('Enter')
            assert not tool.evaluate("e=>e.tagName==='SUMMARY'?e.parentElement.open:e.getAttribute('aria-expanded')==='true'")
        p.locator('#navFormsReceipts').click()
        p.set_viewport_size({'width':390,'height':844})
        reader=p.get_by_title('Read a receipt or packing slip')
        expect(reader).to_have_text('Moses')
        reader.click()
        assert reader.evaluate("e=>getComputedStyle(e).backgroundColor!=='rgba(0, 0, 0, 0)'")
        form=p.locator('#receipt_submit_form')
        with p.expect_response(lambda r:r.url.endswith('/receipts/extract')) as scan:
            form.locator('input[name=file]').set_input_files(dict(name='fixture.pdf',mimeType='application/pdf',buffer=b'%PDF-1.4 receipt fixture'))
        assert scan.value.ok
        assert 'expense_lines' not in scan.value.json()['fields']
        expect(form.get_by_label('Item category')).to_have_count(0)
        office=browser.new_context(viewport={'width':1280,'height':900});login(office,base,'officeqa')
        assert office.request.post(base+'/accounting/unlock',data={'pin':'9660'}).ok
        p=office.new_page()
        p.goto(base+'/ui')
        p.locator('#navFormsReceipts').click()
        p.set_viewport_size({'width':390,'height':844})
        p.get_by_title('Read a receipt or packing slip').click()
        form=p.locator('#receipt_submit_form')
        with p.expect_response(lambda r:r.url.endswith('/receipts/extract')) as scan:
            form.locator('input[name=file]').set_input_files(dict(name='fixture.pdf',mimeType='application/pdf',buffer=b'%PDF-1.4 receipt fixture'))
        assert scan.value.ok
        expect(form.get_by_label('Item category')).to_have_count(2)
        form.get_by_label('Item category').nth(1).select_option('Tools & Equipment')
        expect(form.get_by_text('Charges match the receipt total.')).to_be_visible()
        assert form.evaluate('e=>e.scrollWidth<=e.clientWidth+2')
        with p.expect_response(lambda r:r.url.endswith('/receipts') and r.request.method=='POST') as save:
            form.get_by_role('button',name='Save Receipt',exact=True).click()
        assert save.value.ok
        item=save.value.json()['item']
        assert item['authorization_status']=='Pending Authorization'
        assert [(x['category'],x['amount']) for x in item['expense_lines']]==[('Parts & Materials',40),('Tools & Equipment',10)]
        assert tech.request.post(base+'/receipts/'+item['id']+'/authorize').status==403
        assert office.request.post(base+'/receipts/'+item['id']+'/authorize').ok
        q=office.new_page();q.set_default_timeout(9000);q.goto(base+'/ui')
        q.get_by_role('button',name='Accounting Hub',exact=False).first.click()
        q.get_by_label('Office PIN').fill('9660')
        q.get_by_role('button',name='Unlock',exact=True).click()
        q.get_by_role('button',name='Overview & Tax',exact=False).last.click()
        group=q.locator('.pds-expense-section .pds-report-tile').filter(has_text='Tools & Equipment').first
        expect(group).to_contain_text('$10.00')
        expect(q.locator('.pds-expense-section .pds-report-tile').filter(has_text='Parts & Materials').first).to_contain_text('$40.00')
        group.click()
        drawer=q.locator('.drawer').last
        expect(drawer).to_contain_text('Mixed Supply')
        expect(drawer).to_contain_text('$10.00')
        expect(drawer).not_to_contain_text('$50.00')
        drawer.locator('.drawer-close').click()
        q.get_by_role('button',name='Authorized receipt expenses',exact=False).click()
        expect(q.locator('.drawer').last).to_contain_text('Tools & Equipment')
        print('Mobile receipt extraction, category correction, approval and accounting drill-down passed.')
        q.goto(base+'/ui');q.locator('#workspaceMosesBubble').click()
        for question,phrase in [('Who gets copied on overdue invoice reminders?','office@prioritydoors.com'),
                                ('When do automatic invoice reminders go out?','7:00 AM Pacific'),
                                ('Can I make an estimate without a job ticket?','job ticket is optional'),
                                ('How do I split one receipt between fuel and tools?','each charge')]:
            q.locator('#mosesChatMessage').fill(question)
            with q.expect_response(lambda r:'/doorks-assistant/chat' in r.url) as result:
                q.locator('#workspaceMosesPanel').get_by_role('button',name='Send message',exact=True).click()
            answer=result.value.json();assert answer['read_only'] and phrase in answer['answer']
            print(question,'→',answer['answer'])
        browser.close()
if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run(',VISION+'\nuvicorn.run('),check)
