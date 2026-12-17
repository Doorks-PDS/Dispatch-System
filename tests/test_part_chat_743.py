import io
import json
from types import SimpleNamespace as NS

import pytest
from PIL import Image, ImageDraw, ImageFont
from fastapi import HTTPException

from app.routers import doorks_assistant as chat, moses
from app.services import pds_part_chat as parts


@pytest.fixture
def request_context(tmp_path):
    (tmp_path / "parts_catalog.json").write_text(json.dumps({"items":[
        {"id":"one","part_number":"MC521-PRO","manufacturer":"Stanley"}]}))
    return NS(app=NS(state=NS(data_dir=tmp_path)),state=NS(auth_role="office_admin",auth_user="tester"),
              session={"active_platform":"pds"})


@pytest.mark.parametrize("question", ["Help me with a part", "Can we stock this controller?",
                         "Get this into our catalog", "Add this one", "Could you look up this model?"])
def test_link_in_regular_chat(request_context,monkeypatch,question):
    async def read(req,payload):
        return {"fields":{"part_number":"MC521","manufacturer":"Stanley","description":"Controller"}}
    monkeypatch.setattr(moses,"part_from_url",read)
    url="https://supplier.example/part?variant=4"
    reply=chat._reviewed_chat(chat.Message(message=question+" "+url),request_context)
    assert reply["navigation"][0]["part"] == {"part_number":"MC521","manufacturer":"Stanley",
                                             "description":"Controller","product_url":url}


def test_pending_link_and_duplicate(request_context,monkeypatch):
    async def read(req,payload):
        return {"fields":{"part_number":"mc521-pro"}}
    monkeypatch.setattr(moses,"part_from_url",read)
    first=parts.handle(request_context,chat.Message(message="Help me with a part"))
    reply=parts.handle(request_context,chat.Message(message="https://supplier.example/test",
        history=[{"role":"assistant","content":first["answer"]}]))
    assert not reply["navigation"] and "Already in" in reply["answer"]


def test_denied_page(request_context,monkeypatch):
    async def read(*_):
        raise HTTPException(422,"Page needs interaction")
    monkeypatch.setattr(moses,"part_from_url",read)
    result=parts.handle(request_context,chat.Message(message="Add this part https://supplier.example/test"))
    assert not result["navigation"] and "photo" in result["answer"]


def test_negative_and_role(request_context):
    assert parts.handle(request_context,chat.Message(message="Make me a PO for three bronze hinges.")) is None
    assert parts.handle(request_context,chat.Message(message="Add this part to an invoice https://supplier.example")) is None
    request_context.state.auth_role="tech"
    assert parts.handle(request_context,chat.Message(message="Create a part https://supplier.example")) is None


def test_label_photo_and_variant(request_context,monkeypatch):
    import shutil
    if not shutil.which("tesseract"):
        pytest.skip("local image reader unavailable")
    monkeypatch.delenv("OPENAI_API_KEY",raising=False)
    img=Image.new("RGB",(780,200),"white")
    font=ImageFont.truetype("DejaVuSans.ttf",40)
    ImageDraw.Draw(img).multiline_text((20,20),"Manufacturer: Stanley\nModel: MC521",fill="black",font=font)
    buf=io.BytesIO()
    img.save(buf,"PNG")
    buf.seek(0)
    result=chat.pds_image_reading(request_context,"Help me with this part",NS(file=buf))
    assert result["navigation"][0]["part"]=={"part_number":"MC521","manufacturer":"Stanley"}
    assert not parts.label(request_context,"Model: MC521\nModel: MC521-PRO")["navigation"]


@pytest.mark.parametrize("message", ["Could we set up a controller?", "Moses, build me a catalog item",
                                      "I want to add another closer", "Add part", "Help me identify this motor"])
def test_request_then_photo_or_link(request_context, message):
    assert parts.handle(request_context, chat.Message(message=message))["part_input_requested"]


def test_label_and_existing_brand(request_context):
    result = parts.label(request_context, "Manufacturer: Another Maker\nModel No.: MC521-PRO")
    assert result["navigation"][0]["part"]["manufacturer"] == "Another Maker"
    assert not parts.label(request_context, "Model: Unknown")["navigation"]
    assert not parts.label(request_context, "Model: MC521\nModel: MC521-PRO")["navigation"]
    confirmed = parts.handle(request_context, chat.Message(message="Model: MC521",
        history=[{"role":"assistant","content":parts.CONFIRM}]))
    assert confirmed["navigation"][0]["part"]["part_number"] == "MC521"


def test_reader_selects_embedded_variant_and_never_promotes_model(request_context, monkeypatch):
    import asyncio
    import httpx
    import socket
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("8.8.8.8", 443))])
    product = {"handle":"mc521", "title":"Automatic door controller", "vendor":"Stanley",
               "variants":[{"id":1,"sku":"MC521"},{"id":2,"sku":"MC521-PRO"}]}
    body = '<script type="application/json" id="ProductJson-details">'+json.dumps(product)+'</script>'
    original = httpx.AsyncClient
    def reader(html):
        transport = httpx.MockTransport(lambda req: httpx.Response(200, headers={"content-type":"text/html"}, text=html))
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=transport, **kw))
    def fetch(suffix):
        url = "https://www.doorcontrolsusa.com/products/mc521" + suffix
        return asyncio.run(moses.part_from_url(request_context, {"url":url}))["fields"]
    reader(body)
    assert fetch("?variant=1")["part_number"] == "MC521"
    assert fetch("")["part_number"] == fetch("?variant=3")["part_number"] == ""
    reader('<h1>Stanley MC521 automatic door control</h1>')
    assert fetch("")["part_number"] == ""
    reader('<title>Just a moment</title><noscript>Enable JavaScript</noscript>')
    with pytest.raises(HTTPException, match="screenshot"):
        fetch("")


def test_seclock_public_app_product_matches_requested_page():
    from app.services.pds_product_metadata import extract
    doc = {"component":"Catalog/Products/Show","props":{"summary":{
        "slug":"ex-101","sku":"EX-101","vendor":{"display_name":"Example Maker"},
        "descriptions":{"product-description":[{"short":"Heavy-duty door closer"}]},
        "price_units":[{"example":"not a catalog field"}]}}}
    html = '<script type="application/json" id="inertia-page">' + json.dumps(doc) + '</script>'
    url = "https://www.seclock.com/catalog/products/ex-101"
    fields = extract(html, url)
    assert (fields["part_number"], fields["manufacturer"], fields["description"]) == (
        "EX-101", "Example Maker", "Heavy-duty door closer")
    for other in (url+"2", "https://example.test/catalog/products/ex-101"):
        assert not extract(html, other)["part_number"]
