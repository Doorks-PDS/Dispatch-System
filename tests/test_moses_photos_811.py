"""Real bytes and local mail fixtures. No hosted photo lookups or live delivery."""
from io import BytesIO
from uuid import uuid4

import pytest
from fastapi import HTTPException
from PIL import Image

from app.routers import pds_moses_center as center
from test_pds_conversation_615 import ctx


def picture(fmt="JPEG"):
    source=Image.new("RGB",(1800,1200),"green")
    stream=BytesIO()
    meta=Image.Exif()
    meta[274]=6
    meta[270]="private camera description"
    source.save(stream,format=fmt,exif=meta)
    return stream.getvalue()


def save(req,raw):
    with center.database(req) as db:
        db.execute("INSERT INTO files VALUES (?,?,?,?)",("file","request","photo.jpg",raw))


@pytest.mark.parametrize("fmt",["JPEG","PNG","WEBP","GIF"])
def test_private_preview_does_not_change_a_photo(ctx,fmt):
    req,_=ctx
    raw=picture(fmt)
    save(req,raw)
    preview=center.attachment(req,"file",thumbnail=True)
    assert preview.media_type=='image/jpeg'
    assert preview.headers["Cache-Control"]=="private, no-store"
    assert preview.headers["X-Content-Type-Options"]=="nosniff"
    with Image.open(BytesIO(preview.body)) as image:
        assert max(image.size)<=320
        if fmt=='JPEG':
            assert image.height>image.width
        assert not image.getexif()
    assert center.attachment(req,"file").body==center.attachment(req,"file",preview=True).body==raw


@pytest.mark.parametrize("role,company",[("tech","pds"),("office","pds"),("office_admin","sdc")])
def test_thumbnail_uses_same_office_guard(ctx,role,company):
    req,_=ctx
    save(req,picture())
    req.state.auth_role=role
    req.session["active_platform"]=company
    with pytest.raises(HTTPException) as exc:
        center.attachment(req,"file",thumbnail=True)
    assert exc.value.status_code==403


@pytest.mark.parametrize("raw",[b"<svg/>",b"%PDF-1.4",b"GIF89a",b"\xff\xd8\xff\x00",b"\x89PNG\r\n\x1a\n"])
def test_bad_image_download_still_available(ctx,raw):
    req,_=ctx
    save(req,raw)
    with pytest.raises(HTTPException) as exc:
        center.attachment(req,"file",thumbnail=True)
    assert exc.value.status_code==415
    assert center.attachment(req,"file").body==raw


def test_forwarded_inline_image_distinct_from_logo(ctx,monkeypatch):
    req,_=ctx
    monkeypatch.setenv("PDS_INBOUND_MOSES","photos@example.test")
    email={"from":"dispatch@example.test","to":["photos@example.test"],"cc":["reviewer@example.test"],
           "subject":"FW: Service question","attachments":[{},{}],
           "text":"From: Buyer <buyer@example.test>\nWhat is wrong with this latch?\n[cid:entry.jpg@a]\nThanks\n[cid:logo.jpg@b] <https://example.test>",
           "html":'<img src="https://example.test/track"><img src="cid:entry.jpg@a">'}
    listing={"data":[{"filename":name,"content_disposition":"inline","download_url":"https://cdn.resend.app/"+name}
                     for name in ("entry.jpg","logo.jpg")]}
    monkeypatch.setattr(center,"provider",lambda path:listing if path.endswith("/attachments") else email)
    calls=[]
    class Download:
        status_code=200
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def iter_content(self,size):yield picture()
    def download(url,**kwargs):
        calls.append(url)
        return Download()
    monkeypatch.setattr(center.requests,"get",download)
    source={"type":"email.received","data":{"email_id":str(uuid4()),"to":email["to"]}}
    item=center.receive(req,source)
    assert center.receive(req,source)["tracked"]
    assert calls==[a["download_url"] for a in listing["data"]]
    message,=center.conversation(req,item["id"])["messages"]
    assert message["cc"]==email["cc"] and "buyer@example.test" in message["original_sender"]
    assert [f["name"] for f in message["files"] if not f.get("signature_image")]==["entry.jpg"]
    assert len(message["files"])==2
