import json
from types import SimpleNamespace
import pytest
from fastapi import HTTPException

from app.services import pds_field_parts as parts, pds_technical_library as library

def req(tmp,role="office",platform="pds"):
    return SimpleNamespace(session={"active_platform":platform},state=SimpleNamespace(auth_role=role,auth_user={"id":"tester"}),
        app=SimpleNamespace(state=SimpleNamespace(data_dir=tmp,project_root=tmp)))

def catalog(tmp):
    rows=[dict(id=key,part_number=sku,manufacturer=maker,description=description,price=price) for key,sku,maker,description,price in [
        ("body","4040XP","LCN","Surface mounted door closer",150),("body2","CL-320","Other","Surface mount door closer",82),
        ("hidden","OHC-1","LCN","Concealed closer body",35),("a","MLRK1-AR","Command Access","Exit device kit",300),
        ("v","MLRK1-VD","Command Access","Exit device kit",305)]]
    (tmp/"parts_catalog.json").write_text(json.dumps({"items":rows+[dict(rows[0],id="obsolete",catalog_archived=True)]}))
    return rows

@pytest.mark.parametrize("note,intent,expected,qty",[
 ("2x 4040XP","invoice",["body"],2),("two surface-mounted closers","estimate",["body","body2"],2),
 ("Installed (2) MLRK1-AR","used",["a"],2),("4 × MLRK1-VD","used",["v"],4),
 ("replace MLRK1-AR-Q2","estimate",[],1),("ABC-999 surface mounted closer","estimate",[],1),
 ("surface mount door closure","required",["body","body2"],1),("adjusted the surface-mounted closer","invoice",[],0),
 ("recommend a surface-mounted closer","invoice",[],0),("no parts used","used",[],0),
 ("Replace surface-mounted closer · Catalog: CL-320 [body2]","estimate",["body2"],1),
 ("replace surface closer · Catalog: CL-320 [obsolete]","estimate",[],1)])
def test_matching(tmp_path,note,intent,expected,qty):
    catalog(tmp_path)
    groups=parts.suggestions(req(tmp_path),note,intent)["groups"]
    assert [p["id"] for g in groups for p in g["options"]]==expected
    assert (groups[0]["quantity"] if groups else 0)==qty

def test_protected_prices_alias_and_assist(tmp_path,monkeypatch):
    catalog(tmp_path)
    aliases={"a":[dict(name="QB-KIT-AB",part_number="QB-0199")]}
    monkeypatch.setattr(parts.pds_desktop_references,"catalog_aliases",lambda *a:aliases)
    g=parts.suggestions(req(tmp_path),"2x QB-0199","estimate")["groups"][0]
    assert g["match"]=="QuickBooks item" and g["options"][0]["price"]==300
    assert "price" not in parts.suggestions(req(tmp_path,"tech"),"4040XP","used")["groups"][0]["options"][0]
    monkeypatch.setenv("OPENAI_API_KEY","test-only")
    monkeypatch.setattr(parts,"language_fields",lambda *a:{"0":["body2","body"]})
    result=parts.suggestions(req(tmp_path),"surface mount closer","estimate",True)
    assert result["refined"] and result["groups"][0]["options"][0]["id"]=="body2"
    monkeypatch.setattr(parts,"language_fields",lambda *a:{"0":["invented"]})
    result=parts.suggestions(req(tmp_path),"surface mount closer","estimate",True)
    assert not result["refined"] and all(p["id"]!="invented" for p in result["groups"][0]["options"])
    with pytest.raises(HTTPException):parts.suggestions(req(tmp_path,platform="sdc"),"4040XP","used")
    assert "MLRK1-AR" in parts.chat_reply(req(tmp_path),"Match these parts: MLRK1-AR")
    assert parts.chat_reply(req(tmp_path),"Make an invoice") is None

def test_manufacturer_library(tmp_path,monkeypatch):
    catalog(tmp_path);request=req(tmp_path)
    docs=library.manufacturer_references()
    assert len({d["id"] for d in docs})==len(docs)
    assert {"AADSS1061584","AADSS1057476","28102","80.0411.01","75.5871.07"} <= {d["document_number"] for d in docs}
    result=library.part_documents(request,"body")
    assert any(d["document_number"]=="28102" and d["file_url"].startswith("https://") for d in result["items"])
    assert "80.0411.01" in library.reference_reply(request,"Find the BEA BR3-X wiring diagram")
    found=library.search_for_moses(request,"BEA","10BR3X","wiring")
    manual=next(d for d in found["items"] if d["document_number"]=="75.5871.07")
    monkeypatch.setattr(library,"manufacturer_pages",lambda _: [{"page":1,"text":"Fixture page"}])
    assert library.page_text(request,manual["id"],[1],for_moses=True)["pages"][0]["text"]=="Fixture page"


def test_spoken_generic_description_and_unknown_model(tmp_path,monkeypatch):
    catalog(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY","test")
    monkeypatch.setattr(parts,"language_fields",lambda *args:{"term":"surface mounted closer"})
    g=parts.suggestions(req(tmp_path),"the thing that pulls the door shut","required",True)
    assert g["refined"] and [o["id"] for o in g["groups"][0]["options"]]==["body","body2"]
    unknown=parts.suggestions(req(tmp_path),"model ABC-910","required",True)
    assert not unknown["groups"][0]["options"]
