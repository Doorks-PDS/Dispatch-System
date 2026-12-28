"""Check Moses and Atlas saved turns and evidence buttons against synthetic mail."""

from playwright.sync_api import expect, sync_playwright

from browser_atlas_navigation_809 import OWNER, SERVER, TEST_PASSWORD, TEST_PIN, run_fixture
from test_meta_ad_receipts_813 import BODY, SENDER, SUBJECT


SEED = f"""
from app.routers import pds_moses_center as center
from app.services import sdc_mail_intake as inbox, mail_finance
from types import SimpleNamespace
req=SimpleNamespace(app=app,state=SimpleNamespace(auth_user=s.users_store.get_by_username('documentqa'),
    auth_role='office_admin'),session={{'active_platform':'sdc'}})
for name, body in (('paid', {BODY!r}), ('held', {BODY!r}.replace('54321-12345','').replace('Dec 24','Dec 23'))):
    email=center.Input(subject={SUBJECT!r},sender={SENDER!r},body=body)
    inbox.ingest(req,name,email,[],[],automatic='direct')
    mail_finance.process(req,'sdc',name)
from app.services import pds_moses_batch as board
req.session['active_platform']='pds'
job=s.calendar_store.create_job(dict(customer='Test properties', date='2026-12-20',
    status='Complete', address='1 Example Way', email='buyer@example.test', po_number='OLD-111', customer_id='c-822'))
doc=s.documents_store.create_pdf('invoice',dict(customer=job['customer'],customer_id='c-822',
    job_number=job['job_number'],job_id=job['id'],po_number='OLD-111',date='2026-12-20',
    work='Adjusted the main entry closer.', terms='Net 30', tax_rate=0,
    items=[dict(code='LABOR',description='Service',qty=2,rate=275,taxable=False)]))
board.record_upload(req,'invoice',doc['number'],board.signature(doc),True)
msg=center.Input(sender='Buyer <buyer@example.test>',subject='Re: PO update requested · Invoice #'+doc['number']+' · PO #OLD-111',
    body='Please use the revised PO #NEW-421 and reupload the invoice.')
center.store(req,msg,'chat-822-invoice',mail=dict(received_at='2026-12-28T19:00:00+00:00'))
"""


def check(base, chrome, shots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
        ctx = browser.new_context(viewport={"width": 1260, "height": 900})
        for path, data in [
            ("/auth/login", dict(username="documentqa", password=TEST_PASSWORD)),
            ("/auth/login-pin", dict(pin=TEST_PIN)),
            ("/platforms/switch", dict(platform="pds")),
        ]:
            assert ctx.request.post(base + path, data=data).ok
        ctx.route(
            "**/*",
            lambda route: route.continue_() if route.request.url.startswith(base + "/") else route.abort(),
        )
        page = ctx.new_page()
        page.set_default_timeout(8000)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(base + "/ui")
        panel = page.locator("#workspaceMosesPanel")
        if not panel.is_visible():
            page.locator("#workspaceMosesBubble").click()

        def ask(text):
            panel.locator("#mosesChatMessage").fill(text)
            send = panel.get_by_role("button", name="Send message", exact=True)
            with page.expect_response(lambda r: r.url.endswith("/doorks-assistant/chat")) as sent:
                send.click()
            assert sent.value.ok, sent.value.text()[:200]
            expect(send).to_be_enabled()
            return sent.value.json()

        reply = ask("Moses, any updated POs?")
        assert "Proposed PO NEW-421" in reply["answer"], reply
        panel.get_by_role("button", name=reply["navigation"][0]["label"], exact=True).last.click()
        board = page.get_by_label("Customer PO replies", exact=True)
        expect(board).to_contain_text("NEW-421")
        expect(board.get_by_role("button", name="Review PO", exact=True)).to_be_visible()

        assert ctx.request.post(base + "/platforms/switch", data=dict(platform="sdc")).ok
        page.set_viewport_size(dict(width=390, height=844))
        page.goto(base + "/ui")
        if not panel.is_visible():
            page.get_by_role("button", name="Open Atlas assistant").click()

        summary = ask("Did my Meta bills get uploaded to expenses?")
        assert "1 filed" in summary["answer"] and "1 to review" in summary["answer"], summary
        held = ask("Which ones still need review?")
        assert "1 to review" in held["answer"] and "Filed in Expenses" not in held["answer"], held
        detail = ask("Why is it stuck?")
        link = detail["navigation"][0]
        assert link["target"] == "atlas_ticket" and link["case_id"] == held["navigation"][0]["case_id"]
        assert "transaction ID" in detail["answer"], detail
        panel.get_by_role("button", name=link["label"], exact=True).last.click()
        ticket = page.get_by_role("dialog", name="Atlas ticket")
        expect(ticket).to_contain_text("Dec 23")
        assert not errors, errors
        browser.close()


if __name__ == "__main__":
    run_fixture(SERVER.replace("uvicorn.run(", OWNER + SEED + "\nuvicorn.run("), check)
