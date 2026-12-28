"""Confirm an authenticated SDC forwarder from a held receipt, then revoke without deleting records."""

from playwright.sync_api import expect, sync_playwright
from browser_atlas_navigation_809 import OWNER, SERVER, TEST_PASSWORD, TEST_PIN, run_fixture
from test_atlas_receipts_822 import FORWARD, SUBJECT, SUMMARY

FORWARDER = "office-bookkeeper@example.test"
SEED = f"""
from app.routers import pds_moses_center as center
from types import SimpleNamespace
from uuid import uuid4
os.environ.update(SDC_INBOUND_ATLAS='atlas@team.resend.app',SDC_ATLAS_FROM='atlas@example.test')
os.environ.pop('SDC_ATLAS_RECEIPT_FORWARDERS',None)
req=SimpleNamespace(app=app,state=SimpleNamespace(auth_user=s.users_store.get_by_username('documentqa'),
    auth_role='office_admin'),session={{'active_platform':'sdc'}})
for body in ({(FORWARD + SUMMARY)!r},{(FORWARD + SUMMARY.replace("88773333", "99773333"))!r}):
    email={{'from':'Office <{FORWARDER}>','authentication':{{'dmarc':'pass'}},'text':body,
            'subject':'FW: '+{SUBJECT!r},'headers':{{'date':'Sun, 27 Dec 2026 08:00:00 -0800'}}}}
    center.provider=lambda ident:email
    event=dict(type='email.received',data=dict(email_id=str(uuid4()),received_for=['atlas@team.resend.app']))
    assert center.receive(req,event)['id']
"""


def check(base, chrome, shots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
        ctx = browser.new_context(viewport={"width": 1260, "height": 900})
        for path, data in [
            ("/auth/login", dict(username="documentqa", password=TEST_PASSWORD)),
            ("/auth/login-pin", dict(pin=TEST_PIN)),
            ("/platforms/switch", dict(platform="sdc")),
        ]:
            assert ctx.request.post(base + path, data=data).ok
        ctx.route(
            "**/*",
            lambda route: route.continue_() if route.request.url.startswith(base + "/") else route.abort(),
        )
        api = base + "/sdc/accounting/inbox"
        rows = ctx.request.get(api).json()["items"]
        assert len(rows) == 2 and all(row["state"] == "Review" for row in rows), rows
        page = ctx.new_page()
        page.set_default_timeout(8000)
        errors, posts, prompts = [], [], []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("request", lambda req: posts.append(req) if req.url.endswith("-forwarder") else None)
        page.goto(base + "/ui")
        page.locator("#sdcOfficeNav").get_by_role("button", name="Atlas Center", exact=True).click()
        page.set_viewport_size(dict(width=390, height=844))
        inbox = page.get_by_role("dialog", name="Atlas Center")
        inbox.locator(".atlas-mail-ticket").first.click()
        ticket = page.get_by_role("dialog", name="Atlas ticket")
        trust = ticket.get_by_role("button", name="Trust this forwarder", exact=True)
        revoke = ticket.get_by_role("button", name="Stop trusting this forwarder", exact=True)
        expect(trust).to_be_visible()
        expect(ticket).to_contain_text(FORWARDER)
        assert ticket.evaluate("n=>n.scrollWidth<=n.clientWidth+1")

        def answer(dialog):
            prompts.append(dialog.message)
            if len(prompts) == 1:
                dialog.dismiss()
            else:
                dialog.accept()

        page.on("dialog", answer)
        trust.click()
        assert FORWARDER in prompts[0] and "payments" in prompts[0] and "mailbox access" in prompts[0]
        assert not posts
        with page.expect_response(lambda r: r.url.endswith("/trust-forwarder")) as sent:
            trust.click()
        assert sent.value.ok, sent.value.text()[:500]
        result = sent.value.json()
        assert result["state"] == "Filed", result
        assert posts[0].post_data_json == dict(version=rows[0]["version"], sender=FORWARDER)
        expect(revoke).to_be_visible()
        expect(ticket).to_contain_text("Automatically filed in expenses")
        assert [r["state"] for r in ctx.request.get(api).json()["items"]] == ["Filed", "Filed"]
        with page.expect_response(lambda r: r.url.endswith("/untrust-forwarder")) as revoked:
            revoke.click()
        assert revoked.value.ok, revoked.value.text()[:500]
        assert len(posts) == 2 and posts[-1].post_data_json == dict(version=result["version"], sender=FORWARDER)
        expect(revoke).to_have_count(0)
        expect(trust).to_have_count(0)
        expect(ticket).to_contain_text("Existing records are unchanged")
        assert [r["state"] for r in ctx.request.get(api).json()["items"]] == ["Filed", "Filed"]
        assert not errors, errors
        browser.close()


if __name__ == "__main__":
    run_fixture(SERVER.replace("uvicorn.run(", OWNER + SEED + "\nuvicorn.run("), check)
