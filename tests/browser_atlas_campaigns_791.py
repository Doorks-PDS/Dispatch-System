"""Exercise the workspace and all provider-facing steps with isolated test doubles."""
from playwright.sync_api import expect,sync_playwright
from browser_document_integrity_719 import SERVER,TEST_PASSWORD,TEST_PIN
from browser_moses_office_662 import run_fixture

STUB="""
from app.services import atlas_campaigns as service, atlas_campaign_research as research
from uuid import UUID
from app.services import office_email_writing as writing
def write(workspace,instructions,facts,fields):
    if 'walkthrough' in fields:return dict(walkthrough='Show the first visit and the return repair.',question='How does billing receive the field notes?')
    if facts.get('market_examples'):
        assert facts['market_examples'][0]['fit']=='Runs field crews'
    return dict(subject='Copy for '+facts['offer'],body='Start with a field service ticket.')
writing.generate=write
seg='12345678-1234-4123-8123-123456789012'
def fake(method,path,params=None,data=None,allow_missing=False):
    if path=='/domains': return {'data':[dict(name='saddlebackdesigns.com',status='verified')]}
    if path=='/segments': return {'data':[dict(name='Atlas - Subscribers',id=seg)]}
    if path=='/contacts':return {'data':[dict(email='office@example.test',unsubscribed=False)]}
    if path=='/broadcasts':return {'id':seg}
    if path.endswith('/send'):return {'id':seg}
    raise RuntimeError('Unexpected mock provider route')
service.provider=fake
research.search=lambda query,previous:[dict(company='West Coast Demo',email='office@example.test',fit='Runs field crews',source='https://example.test/contact')]
"""


def check(base,chrome,_):
    with sync_playwright() as pw:
        b=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        ctx=b.new_context()
        for path,data in [('login',{'username':'documentqa','password':TEST_PASSWORD}),('login-pin',{'pin':TEST_PIN})]:
            assert ctx.request.post(base+'/auth/'+path,data=data).ok
        assert ctx.request.post(base+'/platforms/switch',data={'platform':'sdc'}).ok
        p=ctx.new_page(); errors=[]
        p.on('pageerror',lambda exc:errors.append(str(exc)))
        for width in (1360,390):
            p.set_viewport_size({'width':width,'height':850})
            print('Testing viewport',width,flush=True)
            p.goto(base+'/ui')
            if width < 600:
                p.get_by_role('button',name='Open navigation').click()
            p.get_by_role('button',name='Atlas Center',exact=True).click()
            p.get_by_role('button',name='Email campaigns',exact=True).click()
            panel=p.get_by_role('dialog',name='Email campaigns')
            panel.get_by_role('button',name='Research',exact=True).click()
            q='Independent door shops '+str(width)
            panel.get_by_label('Describe the businesses to find').fill(q)
            panel.get_by_label('Report frequency').select_option('Weekly')
            panel.get_by_role('button',name='Save research brief').click()
            card=panel.locator('article').filter(has_text=q)
            card.get_by_role('button',name='Run report').click()
            report=panel.locator('details').filter(has_text=q);report.locator(':scope > summary').click()
            expect(report.get_by_role('link',name='View source')).to_have_attribute('href','https://example.test/contact')
            report.get_by_role('button',name='Prepare demo brief').click()
            expect(report.get_by_text('Show the first visit and the return repair.')).to_be_visible()
            report.get_by_role('button',name='Use demo in a campaign').click()
            assert 'return repair' in panel.get_by_label('Audience and what to highlight').input_value()
            assert 'How does billing receive the field notes?' in panel.get_by_label('Audience and what to highlight').input_value()
            expect(panel.get_by_label('Research to use')).not_to_have_value('')
            expect(panel.get_by_label('Campaign offer')).to_have_value('Door service software')
            expect(panel.get_by_label('Opted-in audience')).to_have_value('')
            p.route('**/sdc/advertising/compose',lambda route:route.fulfill(status=502,content_type='text/html',body='<!DOCTYPE html><html>Gateway</html>'),times=1)
            panel.get_by_role('button',name='Draft with Atlas').click()
            expect(panel.get_by_role('status')).to_contain_text('Your entries are still here')
            expect(panel.get_by_label('Research to use')).not_to_have_value('')
            panel.get_by_role('button',name='Draft with Atlas').click()
            expect(panel.get_by_label('Subject',exact=True)).to_have_value('Copy for Door service software')
            assert '/custom#door-service' in panel.get_by_label('Message',exact=True).input_value()
            panel.get_by_label('Subject',exact=True).fill('Repair demo '+str(width))
            panel.get_by_role('button',name='Save draft').click()
            demo=panel.locator('article').filter(has_text='Repair demo '+str(width))
            demo.get_by_role('button',name='Edit draft').click()
            expect(panel.get_by_label('Opted-in audience')).to_have_value('')
            expect(panel.get_by_label('Research to use')).not_to_have_value('')
            assert 'return repair' in panel.get_by_label('Audience and what to highlight').input_value()
            panel.get_by_role('button',name='Writing settings').click()
            panel.get_by_label('Default campaign offer').select_option('Business integrations')
            panel.get_by_role('button',name='Save writing settings',exact=True).click()
            expect(panel.get_by_text('Writing settings saved.')).to_be_visible()
            panel.get_by_label('Earlier settings').select_option('0')
            panel.get_by_role('button',name='Restore earlier settings').click()
            expect(panel.get_by_label('Default campaign offer')).to_have_value('Door service software')
            panel.get_by_role('button',name='Research',exact=True).click()
            card.get_by_label('Frequency for '+q).select_option('Manual')
            card.get_by_role('button',name='Save frequency').click()
            expect(card.get_by_label('Frequency for '+q)).to_have_value('Manual')
            panel.get_by_role('button',name='Sender & audience').click()
            expect(panel.get_by_text('Sending domain verified.')).to_be_visible()
            panel.get_by_role('button',name='Campaigns',exact=True).click()
            panel.get_by_role('button',name='New campaign').click()
            panel.get_by_label('Campaign offer').select_option('On-site training')
            panel.get_by_role('button',name='Draft with Atlas').click()
            expect(panel.get_by_label('Message',exact=True)).not_to_have_value('')
            panel.get_by_label('Audience and what to highlight').fill('Train a dispatch office')
            panel.get_by_label('Subject',exact=True).fill('Workshop '+str(width))
            panel.get_by_label('Opted-in audience').select_option('12345678-1234-4123-8123-123456789012')
            panel.get_by_label('Business mailing address in footer').fill('PO Box 100, Example, CA')
            panel.get_by_role('button',name='Save draft').click()
            draft=panel.locator('article').filter(has_text='Workshop '+str(width))
            draft.get_by_role('button',name='Edit draft').click()
            expect(panel.get_by_label('Campaign offer')).to_have_value('On-site training')
            expect(panel.get_by_label('Audience and what to highlight')).to_have_value('Train a dispatch office')
            panel.get_by_role('button',name='Campaigns',exact=True).click()
            draft.get_by_role('button',name='Review send').click()
            expect(panel.get_by_text('Review campaign',exact=True)).to_be_visible()
            panel.get_by_role('button',name='Approve and send to 1').click()
            expect(draft).to_contain_text('Submitted')
            assert panel.evaluate('(e)=>e.scrollWidth <= e.clientWidth + 2')
        assert not errors,errors
        b.close()
        print('Desktop and mobile: scheduled research, report, source, sender, saved draft, review and simulated broadcast passed.')

if __name__=='__main__':run_fixture(SERVER.replace('uvicorn.run',STUB+'\nuvicorn.run'),check)
