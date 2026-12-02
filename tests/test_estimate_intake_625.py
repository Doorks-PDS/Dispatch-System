from io import BytesIO
import json
from types import SimpleNamespace

import pytest

from app.routers import doorks_assistant as chat
from app.services import pds_address_tax as tax, pds_estimate_intake as intake
from app.services.crm_store import CRMStore
from test_moses_schedule_lookup_620 import dispatch
from test_pds_conversation_615 import Conversation, ctx


def part(code, identifier):
    return dict(part_number=code, id=identifier, description="Overhead concealed door closer", price=140)


def test_estimate_resolves_account_and_parts_before_open(dispatch, tmp_path, monkeypatch):
    req, _, _ = dispatch
    store = CRMStore(tmp_path)
    c = store.create_customer(dict(company_name="Saddleback Design Co.", payment_terms="Net 30"))
    store.update_customer(c["id"], dict(city="San Diego"))
    assert store.list_customers()[0]["payment_terms"] == "Net 30"
    monkeypatch.setattr(req.app.state, "crm_store", store, raising=False)
    monkeypatch.setattr(intake, "_read_parts_catalog", lambda path: {"items":[part("311S","part-1")]})
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    conversation = Conversation(req)
    reply = chat.chat(conversation.payload("Help me with an estimate to furnish and install a new 311 overhead concealed door closer for Saddleback Design Company."), req)
    review = reply["estimate_review"]
    assert review["customer_id"] == c["id"] and review["terms"] == "Net 30"
    assert review["parts"][0]["options"][0]["id"] == "part-1" and not review["parts"][0]["exact"]
    assert all(w in review["proposal"].lower() for w in ("311", "adjust", "opening and closing"))
    assert "saddleback" not in reply["standalone_estimate"]["scope"].lower()
    conversation.version = reply["task_version"]
    revised = chat.chat(conversation.payload("Change the terms to 100% upfront"), req)
    assert revised["estimate_review"]["terms"] == "100% upfront"
    assert store.list_customers()[0]["payment_terms"] == "Net 30"


def test_customer_first_exact_part_and_terms(dispatch,monkeypatch):
    req,_,_ = dispatch
    monkeypatch.setattr(intake, "_read_parts_catalog", lambda path: {"items":[part("311S","part-1")]})
    reply = chat.chat(Conversation(req).payload("Create an estimate for Coastal Doors to install two new 311S closers at 450 N St, Sacramento, CA 95814, net 15."), req)
    card, review = reply['standalone_estimate'], reply['estimate_review']
    assert card["customer"] == "Coastal Doors" and card["terms"]=="Net 15"
    assert card["address"] == "450 N St, Sacramento, CA 95814" and "Sacramento" not in card["scope"]
    assert review["parts"][0]["exact"] and review["parts"][0]["qty"] == 2


def test_ambiguous_catalog_and_customer(monkeypatch):
    req=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(crm_store=SimpleNamespace(list_customers=lambda:[
        {"id":"a","company_name":"Coastal Doors LLC"}, {"id":"b","company_name":"Coastal Doors Inc."}]))))
    monkeypatch.setattr(intake,"_parts_path",lambda req:None)
    monkeypatch.setattr(intake,"_read_parts_catalog",lambda path:{"items":[part("311S","a"),part("311S","b")]})
    r=intake.review_details(req,{"customer":"Coastal Doors","scope":"Install a 311S"})
    assert not r["customer_id"] and len(r["customers"])==2 and not r["parts"][0]["exact"]
    assert len(r["parts"][0]["options"])==2


@pytest.mark.parametrize("case",["verified","mismatch","ambiguous","low","offline","bad_rate","outside","partial"])
def test_address_rate_requires_exact_official_result(case,monkeypatch):
    received=[]
    def lookup(req,timeout):
        received.append(req.full_url)
        if case=="offline":
            raise OSError()
        data={"geocodeInfo":{"confidence":"Medium" if case=="low" else "High","matchCodes":["Good"],
                             "formattedAddress":("440" if case=="mismatch" else "450")+" N St, Sacramento, CA 95814"},
              "taxRateInfo":[{"rate":"NaN" if case=="bad_rate" else .0875,"jurisdiction":"Sacramento"}]}
        if case=="ambiguous":
            data["taxRateInfo"]*=2
        return BytesIO(json.dumps(data).encode())
    monkeypatch.setattr(tax,"urlopen",lookup)
    address={"outside":"450 N St, Phoenix, AZ 85001","partial":"Sacramento, CA"}.get(case,"450 N St, Sacramento, CA 95814")
    result=tax.lookup(address)
    assert (result.get("percent")==8.75) == (case=="verified")
    assert bool(received) == (case not in ("partial","outside"))
