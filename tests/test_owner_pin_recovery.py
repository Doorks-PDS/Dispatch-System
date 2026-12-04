import re
import secrets
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware
from app.routers import auth, owner_pin_recovery as recovery
from app.services import login_guard
from app.services.user_store import UsersStore


class OwnerPinTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)
        self.enterContext(patch.dict("os.environ", {"DOORKS_DATA_DIR": str(folder)}))
        app = FastAPI()
        app.add_middleware(SessionMiddleware, secret_key=secrets.token_hex(32))
        app.include_router(auth.router)
        app.include_router(recovery.router)
        state = app.state
        state.data_dir = folder
        state.users_store = UsersStore(folder)
        state.pin_recovery_owner = {"username": "Original Owner", "email": "owner@example.invalid"}
        self.store = state.users_store
        self.password = secrets.token_urlsafe(20)
        self.old = "1234"
        self.new = "0572"
        self.owner = self.store.create_user(username="Original Owner", name="Test", email="owner@example.invalid", role="office_admin", password=self.password, pin=self.old)
        self.other = self.store.create_user(username="Another Admin", name="Test", email="another@example.invalid", role="office_admin", password=self.password, pin=self.old)
        self.deliver = self.enterContext(patch.object(recovery.moses_email_transport, "send_resend", return_value="provider-test"))
        self.app = app
        self.browser = TestClient(app)
        self.headers = {"X-Doorks-Recovery": "1", "Origin":"http://testserver"}
        self.state_path = folder / "owner-pin-recovery.json"

    def login(self, client=None, name="Original Owner"):
        c = client or self.browser
        response = c.post("/auth/login", json={"username": name, "password": self.password})
        self.assertTrue(response.json()["requires_pin"])

    def send(self, client=None):
        return (client or self.browser).post("/auth/owner-pin/send", headers=self.headers, json={})

    def code(self):
        msg = self.deliver.call_args.args[0]
        self.assertEqual(msg["to"], "owner@example.invalid")
        return re.search(r"code is ([0-9a-f]{16})", msg["text"]).group(1)

    def reset(self, code, client=None, pin=None):
        return (client or self.browser).post("/auth/owner-pin/reset", headers=self.headers, json={"code":code,"pin":self.new if pin is None else pin})

    def test_locked_upgrade_account_recovers_then_signs_in(self):
        self.login()
        other_hash = self.store.get_by_id(self.other["id"])["pin_hash"]
        for _ in range(login_guard.LIMIT):
            self.assertEqual(self.browser.post("/auth/login-pin", json={"pin":"4321"}).json()["detail"], "Invalid PIN")
        self.assertEqual(self.browser.post("/auth/login-pin", json={"pin":self.old}).status_code, 429)
        self.assertEqual(self.send().status_code, 200)
        code = self.code()
        self.assertNotIn(code, self.state_path.read_text())
        self.assertEqual(self.reset(code).status_code, 200)
        self.assertEqual(self.reset(code).status_code, 401)
        self.login()
        self.assertEqual(self.browser.post("/auth/login-pin",json={"pin":self.old}).status_code,401)
        self.assertEqual(self.browser.post("/auth/login-pin",json={"pin":self.new}).status_code,200)
        self.assertEqual(other_hash,self.store.get_by_id(self.other["id"])["pin_hash"])

    def test_password_owner_and_origin_required(self):
        self.assertEqual(self.send().status_code,401)
        self.login(name="Another Admin")
        self.assertEqual(self.send().status_code,403)
        self.login()
        self.assertEqual(self.browser.post("/auth/owner-pin/send").status_code,403)
        self.assertEqual(self.browser.post("/auth/owner-pin/send",headers={**self.headers,"Origin":"https://elsewhere.invalid"}).status_code,403)
        self.deliver.assert_not_called()

    def test_wrong_code_browser_retries_and_resends(self):
        self.login()
        self.assertEqual(self.send().status_code,200)
        code = self.code()
        self.assertEqual(self.send().status_code,429)
        second = TestClient(self.app)
        self.login(second)
        self.assertEqual(self.reset(code,second).status_code,400)
        for _ in range(5):
            self.assertEqual(self.reset("f"*16).status_code,400)
        self.assertEqual(self.reset(code).status_code,400)

    def test_invalid_pin_and_expired_and_rotated_credentials(self):
        self.login()
        self.assertEqual(self.send().status_code,200)
        code = self.code()
        self.assertEqual(self.reset(code, pin="abcd").status_code,422)
        with patch.object(recovery.time,"time",return_value=recovery.time.time()+330):
            self.assertEqual(self.reset(code).status_code,401)
        self.store.set_password(self.owner["id"], secrets.token_urlsafe(20))
        self.assertEqual(self.reset(code).status_code,401)

    def test_delivery_failure_preserves_current_pin(self):
        self.login()
        self.deliver.side_effect = RuntimeError("Offline")
        self.assertEqual(self.send().status_code,503)
        self.assertEqual(self.browser.post("/auth/login-pin",json={"pin":self.old}).status_code,200)

    def test_double_submit_only_one_succeeds(self):
        self.login()
        self.send()
        code = self.code()
        clients = [TestClient(self.app),TestClient(self.app)]
        for c in clients:
            c.cookies.update(self.browser.cookies)
        with ThreadPoolExecutor(max_workers=2) as threads:
            statuses = sorted(threads.map(lambda c: self.reset(code,c).status_code,clients))
        self.assertEqual(statuses,[200,401])

    def test_recovery_page_accessible(self):
        res=self.browser.get("/auth/owner-pin")
        self.assertEqual(res.status_code,200)
        self.assertIn("Email my code",res.text)
        self.assertIn("no-store",res.headers["Cache-Control"])
