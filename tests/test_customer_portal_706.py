"""Exercise document delivery using the project CRM, PDF store and API routers."""
import io
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi import FastAPI, Request
from pypdf import PdfReader

from app.routers import crm, documents
from app.services import assistant_document_intent as intent, customer_delivery
from app.services.crm_store import CRMStore
from app.services.documents_store import DocumentsStore


class PortalTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        env = patch.dict(os.environ, {"DOORKS_DATA_DIR": str(root / "data")})
        env.start()
        self.addCleanup(env.stop)
        self.app = app = FastAPI()
        app.state.data_dir = root / "data"
        app.state.crm_store = CRMStore(root)
        app.state.documents_store = DocumentsStore(root)
        app.state.require_key = lambda key, request: request.state.auth_role
        app.include_router(crm.router)
        app.include_router(documents.router)

        @app.middleware("http")
        async def staff_session(request: Request, call_next):
            request.scope["session"] = {"active_platform": request.headers.get("workspace", "pds")}
            request.state.auth_user = {"id": "test-office"}
            request.state.auth_role = request.headers.get("role", "office")
            return await call_next(request)

        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)
        self.customer = app.state.crm_store.create_customer({"company_name": "The Irvine Company"})
        self.route = "/crm/document-delivery/" + self.customer["id"]

    async def test_separate_routes_and_first_url(self):
        rows = (await self.client.get("/crm/document-delivery")).json()["items"]
        self.assertEqual([(row["estimate"], row["invoice"], row["url"]) for row in rows], [(False, True, "")])
        url = "https://portal.example.test/login"
        first = self.route + "?first_url=true"
        for role in ("lead","tech","hybrid"):
            for endpoint, changes in ((first,{"url":url}),(self.route,{"estimate":True}),(self.route,{"url":url})):
                self.assertEqual((await self.client.patch(endpoint,json=changes,headers={"role":role})).status_code,403)
        for role in ("office","office_admin"):
            self.assertEqual((await self.client.patch(first,json={"url":url},headers={"role":role})).status_code,200)
            self.assertEqual((await self.client.patch(self.route,json={"invoice":True},headers={"role":role})).status_code,200)
        self.assertEqual((await self.client.patch(first, json={"url":url+"/other"})).status_code, 409)
        self.assertEqual((await self.client.patch(self.route, json={"invoice":False}, headers={"role":"lead"})).status_code, 403)
        self.assertEqual((await self.client.patch(self.route, json={"url":"javascript:void(0)"})).status_code, 422)
        self.assertEqual((await self.client.get("/crm/document-delivery", headers={"workspace":"sdc"})).status_code, 403)
        changed = (await self.client.patch(self.route, json={"estimate":True})).json()
        self.assertEqual((changed["estimate"],changed["invoice"],changed["url"]), (True,True,url))

    async def test_saved_invoice_download_is_the_previewed_document(self):
        payload = {"customer":self.customer["company_name"],"customer_id":self.customer["id"],"work":"Adjusted entrance closer.","po_number":"PO-421","date":"2026-12-06"}
        saved = await self.client.post("/documents/invoice", json=payload)
        self.assertEqual(saved.status_code, 200, saved.text)
        doc = saved.json()["doc"]
        download = await self.client.get(doc["download_url"])
        preview = await self.client.get(doc["open_url"])
        self.assertEqual(download.status_code, 200, download.text[:80])
        self.assertEqual(download.content, preview.content)
        self.assertTrue(download.headers["content-disposition"].startswith("attachment"))
        self.assertTrue(preview.headers["content-disposition"].startswith("inline"))
        self.assertIn("Adjusted entrance closer", PdfReader(io.BytesIO(download.content)).pages[0].extract_text())
        self.assertEqual(len((await self.client.get("/documents")).json()["items"]), 1)


class PresetsAndDrafts(unittest.TestCase):
    def test_all_presets(self):
        for name, both, inv in [("The Cheesecake Factory #144", True, True), ("North Italia",True,True),("Board & Brew",True,True),("Viasat, Inc.",False,True),("Irvine Company",False,True),("CBRE",False,True),("CBRE Tools",False,False), ("Board & Brew Pacific Beach",True,True), ("CBRE/Cornerstone Business Center",False,True)]:
            with self.subTest(name=name):
                self.assertEqual(customer_delivery.defaults(name), {"estimate":both, "invoice":inv, "url":""})

    def test_chat_uses_existing_notes_and_respects_active_tasks(self):
        notes = "Replace the closer on the main entrance door."
        with patch.object(intent.shortcuts, "location", return_value=Path("no-such-shortcut")), patch.dict(os.environ, {"OPENAI_API_KEY":""}):
            for scope in ("pds","sdc"):
                request = SimpleNamespace(session={"active_platform":scope},
                    state=SimpleNamespace(auth_role="office_admin", auth_user={"id":"reviewer","role":"office_admin"}))
                message = SimpleNamespace(message="Turn this into a proposal",history=[{"role":"user","content":notes},{"role":"assistant","content":"Understood."}])
                self.assertIn(notes, intent.handle(request,message)["answer"])
                message.message="invoice: Adjusted the closer."
                self.assertIn("Invoice Includes -", intent.handle(request,message)["answer"])
                message.task_context=SimpleNamespace(version=1)
                self.assertIsNone(intent.handle(request,message))

    def test_pds_field_accounts_cannot_draft_from_previous_notes(self):
        notes = "Replace the closer on the main entrance door."
        for role in ("tech", "lead", "hybrid"):
            request = SimpleNamespace(session={"active_platform":"pds"},
                state=SimpleNamespace(auth_role=role, auth_user={"id":"field","role":role}))
            message = SimpleNamespace(message="Turn this into a proposal", history=[
                {"role":"user","content":notes}, {"role":"assistant","content":"Understood."}])
            for prompt in ("Turn this into a proposal", "invoice: Adjusted the closer."):
                message.message = prompt
                response = intent.handle(request, message)
                self.assertTrue(response["read_only"])
                self.assertIn("office", response["answer"].lower())
                self.assertNotIn(notes, response["answer"])
                self.assertNotIn("Invoice Includes", response["answer"])


if __name__ == "__main__":
    unittest.main()
