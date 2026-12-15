from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from app.routers.pricing import DocumentFlags,update_document_flags
from app.services.pricing_store import PricingStore


def test_persist_flags_and_preserve_existing_pricing(tmp_path,monkeypatch):
    monkeypatch.setenv('DOORKS_DATA_DIR',str(tmp_path))
    store=PricingStore(tmp_path)
    store.save({'trip':251})
    req=SimpleNamespace(state=SimpleNamespace(auth_user={'id':'staff'},auth_role='office_admin'),session={'active_platform':'pds'},app=SimpleNamespace(state=SimpleNamespace(pricing_store=store)))
    assert store.load()['document_flags']['estimate_threshold']==5000
    update_document_flags(DocumentFlags(freight=False,estimate_threshold=None),req)
    store.save({'labor':233})
    data=PricingStore(tmp_path).load()
    assert data['trip']==251 and data['document_flags']=={'freight':False,'estimate_threshold':None}
    for role in ('office','tech'):
        req.state.auth_role=role
        with pytest.raises(HTTPException) as caught:update_document_flags(DocumentFlags(freight=True,estimate_threshold=10),req)
        assert caught.value.status_code==403
    with pytest.raises(ValidationError):DocumentFlags(freight=True,estimate_threshold=-1)
