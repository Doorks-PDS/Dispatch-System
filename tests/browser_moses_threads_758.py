"""Route two related purchase-order questions and approve a reply in the mobile UI."""
from playwright.sync_api import expect, sync_playwright

from browser_document_integrity_719 import CENTER_PIN, SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


SEED = '''
import os
from types import SimpleNamespace
from uuid import uuid4
from app.routers import pds_moses_center as center
from app.services import moses_email_transport as transport, moses_po_delivery as orders
os.environ.update(PDS_INBOUND_MOSES='desk@example.test', MOSES_EMAIL_PROVIDER='resend', RESEND_API_KEY='re_fixture')
req = SimpleNamespace(app=app)
orders._write(orders._path(req,'pds'),[dict(state='sent',completed_at='2020-01-01T09:00:00Z',snapshot={
    'number':'PO-00006','subject':'Purchase order PO-00006','to':'vendor@example.test',
    'from':'desk@example.test','text':'Attached is our purchase order.'})])
for i,body in enumerate(['Can you confirm quantity?', 'Which loading dock should we use?']):
    message={'subject':'Re: Purchase order PO-00006','text':body+'\\n-----Original Message-----\\nPrior quoted text',
             'from':'vendor@example.test','to':['desk@example.test'],'message_id':f'<reply{i}@example.test>',
             'headers':{'In-Reply-To':'<order@example.test>'}}
    center.provider=lambda ident:message
    center.receive(req,{'type':'email.received','data':{'email_id':str(uuid4()),'to':message['to']}})
def stub_send(outgoing, **options):
    assert outgoing['to']==['vendor@example.test'] and outgoing['thread_headers']['In-Reply-To']=='<reply1@example.test>'
    return 'accepted-fixture'
transport.send_resend=stub_send
'''


def check(base, chrome, _):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=['--no-sandbox'])
        context = browser.new_context(viewport={'width':390,'height':844})
        api = context.request
        assert api.post(base+'/auth/login', data=dict(username='documentqa',password=TEST_PASSWORD)).ok
        assert api.post(base+'/auth/login-pin', data=dict(pin=TEST_PIN)).ok
        assert api.post(base+'/pds-moses-center/unlock',data={'pin':CENTER_PIN}).ok
        page = context.new_page()
        errors = []
        page.on('pageerror', lambda err:errors.append(str(err)))
        page.goto(base+'/ui')
        page.locator('#navReceptionist').evaluate('b=>b.click()')
        expect(page.locator('.moses-inquiry-ticket')).to_have_count(1)
        expect(page.get_by_text('2 open messages',exact=False)).to_be_visible()
        page.locator('.moses-inquiry-ticket .moses-case').click()
        page.locator('.drawer').last.get_by_text('Edit intake details',exact=True).click()
        approve=page.locator('.drawer').last.get_by_role('button',name='Approve routing to Purchase orders')
        approve.click()
        expect(approve).to_be_hidden()
        page.get_by_text('Original email',exact=True).click()
        thread = page.locator('.drawer').last.get_by_role('region',name='Email conversation')
        expect(thread.locator('.moses-mail')).to_have_count(3)
        expect(thread.get_by_text('Which loading dock should we use?',exact=True)).to_be_visible()
        expect(thread.get_by_text('Prior quoted text',exact=False).last).to_be_hidden()
        thread.get_by_text('Quoted message',exact=True).last.click()
        expect(thread.get_by_text('Prior quoted text',exact=False).last).to_be_visible()
        thread.locator('.moses-mail>summary').first.click()
        expect(thread.get_by_text('Attached is our purchase order.')).to_be_visible()
        expect(thread.get_by_text('PO-00006.pdf')).to_be_visible()
        assert thread.evaluate('el=>el.scrollWidth<=el.clientWidth+2')
        page.locator('.drawer').last.get_by_role('button',name='Draft reply',exact=True).click()
        page.get_by_label('Reply',exact=True).fill('Please use the south loading dock.')
        page.get_by_role('button',name='Save for approval').click()
        page.get_by_role('button',name='Approve and send').click()
        panel = page.locator('.drawer').last
        expect(panel.get_by_text('Accepted by the email provider.',exact=True)).to_be_visible()
        expect(panel.locator('.moses-mail')).to_have_count(4)
        expect(panel.locator('.moses-mail').last).to_contain_text('Please use the south loading dock.')
        assert not errors, errors
        browser.close()


if __name__ == '__main__':
    run_fixture(SERVER.replace('uvicorn.run', SEED+'\nuvicorn.run'), check)
