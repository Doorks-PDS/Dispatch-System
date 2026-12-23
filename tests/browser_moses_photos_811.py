"""Follow a private conversation without losing a reply or sending a stale one."""
from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import TEST_PIN, TEST_PASSWORD, SERVER
from browser_moses_office_662 import run_fixture

SEED = r"""
from app.routers import pds_moses_center as center
from app.services import moses_email_transport as delivery
from types import SimpleNamespace
import os
from io import BytesIO
from PIL import Image
os.environ.update(PDS_INBOUND_MOSES='office@example.test',MOSES_EMAIL_PROVIDER='resend',RESEND_API_KEY='re_fixture')
req=SimpleNamespace(app=app,state=SimpleNamespace())
def photo(colour):
    stream=BytesIO()
    Image.new('RGB',(1280,960),colour).save(stream,'JPEG')
    return stream.getvalue()
def incoming(i,body,files=()):
    item=center.Input(sender='customer@example.test',subject='Re: Entry hardware',body=body)
    return center.store(req,item,'in-'+str(i),files=files,auto_route=True,mail=dict(
        received_at=f'2026-11-0{i}T14:00:00Z',mail_id=f'<entry{i}@example.test>',
        mail_to=['office@example.test'],mail_cc=['reviewer@example.test'],mail_refs=['<thread@example.test>']))
incoming(1,'Here is the old door.\nThanks\n[cid:logo.jpg@x] <https://example.test/track>',
         [('old.jpg',photo('green')),('logo.jpg',photo('red'))])
incoming(2,'Can we schedule the return visit for Friday morning?\n[cid:latch.jpg@x]\nOn Tuesday someone wrote:\nOld instructions',
         [('latch.jpg',photo('tan')),('corrupt.jpg',b'\xff\xd8\xffbad')])
@app.post('/fixture-incoming')
def followup():
    return incoming(3,'Please hold off until we call you.')
def fixture_delivery(outgoing,**options):
    assert outgoing['to']==['customer@example.test']
    assert outgoing['thread_headers']['In-Reply-To']=='<entry2@example.test>'
    assert outgoing['attachments']==[]
    return 'accepted-by-fixture'
delivery.send_resend=fixture_delivery
"""


def check(base,chrome,shots):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=chrome,args=['--no-sandbox'])
        context=browser.new_context(viewport=dict(width=1280,height=900))
        api=context.request
        for path,values in [('login',dict(username='documentqa',password=TEST_PASSWORD)),('login-pin',dict(pin=TEST_PIN))]:
            assert api.post(base+'/auth/'+path,data=values).ok
        api.post(base+'/pds-moses-center/morning-review')
        cases=base+'/pds-moses-center/cases'
        latest,prior=api.get(cases).json()['items']
        assert latest['thread_key']==prior['thread_key']
        page=context.new_page()
        errors=[];sends=[];photos=[]
        page.on('pageerror',lambda e:errors.append(str(e)))
        def observe(request):
            if request.url.endswith('/send'): sends.append(request.url)
            if '/pds-moses-center/files/' in request.url:photos.append(request.url)
            if request.url.startswith('https://example.test/'):errors.append(request.url)
        page.on('request',observe)
        page.set_default_timeout(8000)
        def click(scope,title):scope.get_by_role('button',name=title,exact=True).click()
        def fits(item,width):
            page.set_viewport_size(dict(width=width,height=830))
            assert item.evaluate("e=>e.scrollWidth<=e.clientWidth+1"),width
        page.goto(base+'/ui',wait_until="networkidle")
        page.locator('#navReceptionist').evaluate('b=>b.click()')
        inbox=page.locator('.moses-intake[data-moses-inbox]').last
        card=inbox.locator('.moses-inquiry-ticket')
        expect(card).to_have_count(1)
        expect(card.get_by_role('button',name='3 photos')).to_be_visible()
        page.wait_for_function("document.querySelector('.moses-photo-tile img')?.naturalWidth===320")
        assert photos and all('?thumbnail=true' in url for url in photos)
        for width in [1280,390,320]:
            fits(card,width)
            if shots:page.screenshot(path=str(shots/f'mail-{width}.png'))
            click(card,'3 photos')
            viewer=page.get_by_role('dialog',name='Email photo viewer')
            expect(viewer).to_contain_text('latch.jpg')
            fits(viewer,width)
            click(viewer,'Zoom in')
            click(viewer,'Fit photo')
            click(viewer,'Next')
            expect(viewer).to_contain_text('Preview unavailable')
            click(viewer,'Next')
            expect(viewer).to_contain_text('old.jpg')
            page.keyboard.press('ArrowRight')
            expect(viewer).to_contain_text('1 of 3')
            page.keyboard.press('Escape')
            expect(viewer).to_have_count(0)
        query=inbox.get_by_role('searchbox')
        query.fill('latch.jpg')
        expect(card).to_be_visible()
        query.fill('')
        click(card,'Read conversation')
        box=page.locator('.drawer').last
        expect(box.locator('.moses-mail')).to_have_count(2)
        expect(box).to_contain_text('CC reviewer@example.test')
        expect(box.locator('.moses-thread-photos')).to_contain_text('3 photos')
        assert not box.locator('.moses-photos img[alt="logo.jpg"]').count()
        fits(box,width)
        if shots:page.screenshot(path=str(shots/'conversation.png'))
        click(box,'Close Review email')
        assert api.post(cases+'/'+latest['id'],data={**latest,'action':'Draft reply'}).ok
        click(inbox,'Refresh inbox')
        click(inbox,'My replies (1)')
        inbox.locator('.moses-case').click()
        body=box.get_by_label('Reply',exact=True)
        body.fill('We will check the route with our crew.')
        click(box,'3 photos')
        click(page.get_by_role('dialog',name='Email photo viewer'),'Close')
        page.once('dialog',lambda prompt:prompt.dismiss())
        click(box,'Close Review Moses reply')
        expect(body).to_have_value('We will check the route with our crew.')
        click(box,'Save for approval')
        expect(box.get_by_role('button',name='Approve and send')).to_be_enabled()
        expect(box).to_contain_text('Ready for customer@example.test')
        assert api.post(base+'/fixture-incoming').ok
        click(box,'Approve and send')
        expect(box).to_contain_text('Nothing sent. Review the refreshed conversation')
        assert not sends
        click(box,'Read latest message')
        expect(box.get_by_text('Please hold off until we call you.',exact=True)).to_be_visible()
        assert 'check the route' in body.input_value()
        body.fill('Thanks for the update. We will wait for your call.')
        click(box,'Save for approval')
        def drop_after_acceptance(route):
            assert route.fetch().ok
            route.abort()
        page.route('**/send',drop_after_acceptance)
        click(box,'Approve and send')
        expect(box).to_contain_text('Accepted by the email provider.')
        expect(box.get_by_role('button',name='Approve and send')).to_be_disabled()
        expect(box.locator('.moses-mail')).to_have_count(4)
        assert len(sends)==1 and not errors,(sends,errors)
        browser.close()
        print("Photo strip, three widths, timeline, draft recovery, late mail and interrupted simulated submission passed.")

if __name__=='__main__':
    run_fixture(SERVER.replace('uvicorn.run',SEED+'\nuvicorn.run'),check)
