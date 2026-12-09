import json
from uuid import uuid4
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from app.routers import pds_catalog_import as catalog
from app.services import atlas_reference_browser as browser, pds_document_brief as brief
from app.services.jesus_threads import history
from test_business_assistants_710 import office_chat, studio_chat
from test_jesus_studio_697 import req
from test_moses_office_662 import ctx, desk
from test_pds_import_batches_600 import isolated, commit, reviewed


def test_review_follows_thread_and_reports_installed_routes(req):
    from main import app
    req.app.url_path_for = app.url_path_for
    send = studio_chat(req)
    assert "1. Review dispatch" in send("What would you recommend we do to Doorks to improve the PDS office workflow?")["answer"]
    first = send("go ahead with step 1 and lmk")["answer"]
    assert "Dispatch intake saves" in first and "Field paperwork" in first and "Missing route" not in first
    for question, expected in [("check step two", "separate confirmation"), ("go ahead with step three", "incoming quantities")]:
        answer = send(question)["answer"]
        assert expected in answer and "Missing route" not in answer
    assert "installed workflow" not in studio_chat(req)("Step 1")["answer"]


def test_browser_follows_only_displayed_links_in_this_private_thread(req, monkeypatch):
    url = "https://render.com/docs/deploys"
    def read(address):
        page = browser.Page(address)
        page.feed('<title>Deploys</title><p>Changes are available after successful checks.</p>'
                  '<a href="/docs/rollbacks">Rollbacks</a><a href="https://example.org/">Other</a>')
        return page
    reader = Mock(side_effect=read)
    monkeypatch.setattr(browser,"read_page",reader)
    tid = uuid4().hex
    send = studio_chat(req,tid)
    turn = uuid4().hex
    assert "1. Rollbacks" in send("Open "+url,turn)["answer"]
    assert "1. Rollbacks" in send("Open "+url,turn)["answer"] and reader.call_count == 1
    assert "Open a catalog" in studio_chat(req)("Open link 1")["answer"]
    assert "https://render.com/docs/rollbacks" in send("Open link 1")["answer"]
    assert len(history(req,tid)["turns"]) == 2


@pytest.mark.parametrize("url",["http://render.com/docs/deploys","https://render.com:8443/docs/deploys",
    "https://render.com/docs/../../secret","https://user:pw@render.com/docs/deploys",
    "https://render.com/docs/deploys?token=x","https://render.com.evil.example/docs/deploys",
    "https://127.0.0.1/docs/deploys","https://www.trudoor.com/cart/add"])
def test_browser_rejects_nonreference_urls(url):
    assert browser.reference_url(url) == ""


def test_catalog_pack_adds_only_missing_records_and_preserves_unknown_prices(isolated):
    request, path, original = isolated
    original["items"][0].update(manufacturer="Adams-Rite",part_number="31-0265-IP",price="87.00")
    path.write_text(json.dumps(original))
    pack = catalog.preview_service_parts(request)
    assert len(pack["rows"]) >= 35
    assert reviewed(request,pack)["counts"]["invalid"] == 0
    added,_ = commit(request,pack)
    rows = json.loads(path.read_text())["items"]
    assert rows[0] == original["items"][0] and added["added"] == len(pack["rows"])-1
    for item in rows[1:]:
        assert item["store_inquiry_only"] and item["price"] == item["supplier_rate"] == ""
        assert item["starting_quantity"] == 0 and item["source_url"].startswith("https://")
    again = catalog.preview_service_parts(request)
    assert reviewed(request,again)["counts"]["existing"] == len(pack["rows"])
    request.state.auth_role = "tech"
    with pytest.raises(HTTPException) as deny:
        catalog.preview_service_parts(request)
    assert deny.value.status_code == 403


def test_callback_number_can_be_corrected_after_a_readback(desk):
    request, _ = desk
    send = office_chat(request)
    send("Practice a reception call")
    send("Can I speak to a human?")
    send("Yes")
    send("619-555-0100")
    assert "619-555-0100" in send("Can you read it back?")["answer"]
    assert "619-555-0199" in send("Actually use 619-555-0199 instead")["answer"]
    answer = send("yes")["answer"]
    assert "619-555-0199" in answer and "619-555-0100" not in answer and "No request was sent" in answer


def test_clock_comparison_keeps_billed_hours_editable(desk):
    request, _ = desk
    form = dict(technician_name="Field A",form_date="2026-12-08",time_in="23:00",time_out="01:00",
                time_onsite_hours=1.5,form_kind="completion",tech_notes="Adjusted closer.")
    packet = brief.prepare(request,{"completion_forms":[form]})
    assert packet["labor"][0]["hours"] == 1.5
    warning, = [x for x in packet["warnings"] if "clock times" in x]
    assert "Field A" in warning and "Reported 1.5 hr" in warning and "11:00 PM–1:00 AM (2 hr)" in warning


def test_desktop_comparison_requires_current_scope_and_displays_ambiguous_items(isolated, monkeypatch):
    from contextlib import contextmanager
    from xml.etree import ElementTree as ET
    from app.services import pds_desktop_items as items, pds_desktop_directory as directory
    request, path, _ = isolated
    profile = dict(username="fixture", file="Demo.QBW", company="Fixture", verified_at="today")

    @contextmanager
    def current_profile(*_args, **_kwargs):
        yield None, profile

    monkeypatch.setattr(directory, "profile", current_profile)
    assert not catalog.compare_desktop_items(request)["synced"]
    def entry(id_, code):
        node = ET.Element("ItemInventoryRet")
        for key, value in [("ListID", id_), ("Name", id_), ("ManufacturerPartNumber", code)]:
            ET.SubElement(node,key).text = value
        return node
    items.save_page(request, profile, {"run":"fixture-run"}, [
        entry("match", "KEEP-1"), entry("missing", "SENSOR-2"),
        entry("ambiguous-original", "DC1"), entry("ambiguous-other","DC1"), entry("no-code","")], 0)
    before = path.read_bytes()
    result = catalog.compare_desktop_items(request)
    states = {row["name"]:row["match"] for row in result["rows"]}
    assert result["count"] == 5 and states == {"match":"Matching part number","missing":"Missing from PDS",
        "no-code":"No manufacturer number","ambiguous-original":"Multiple QuickBooks items","ambiguous-other":"Multiple QuickBooks items"}
    assert catalog.compare_desktop_items(request, "ambiguous-original")["rows"][0]["match"] == "Multiple QuickBooks items"
    assert path.read_bytes() == before
    profile["file"] = "Different.QBW"
    assert not catalog.compare_desktop_items(request)["synced"]
