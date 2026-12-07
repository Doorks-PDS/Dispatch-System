"""Verified Metricool grants for the configured SDC owner."""
from app.services.atlas_settings import required
import hashlib
import json
import os
import re
from pathlib import Path

import httpx
from cryptography.fernet import Fernet,InvalidToken
from fastapi import HTTPException

from app.services.file_transaction import atomic_write_text,file_transaction
from app.services.jesus_studio import require_studio


def vault(directory):
    try:
        return Fernet(required("ATLAS_CONNECTION_ENCRYPTION_KEY").encode())
    except (KeyError,ValueError):
        raise HTTPException(503,"Configure a stable Fernet key in ATLAS_CONNECTION_ENCRYPTION_KEY on Render before saving a connection.") from None


def path_for(directory):
    owner=os.getenv("DOORKS_ASSISTANT_OWNER_ID","")
    return Path(directory)/"jesus_connections"/(hashlib.sha256(owner.encode()).hexdigest()+".json")


def read(path):
    return json.loads(path.read_text()) if path.exists() else {}


def credential(directory,alias):
    if directory is None:return None
    record=read(path_for(directory)).get(alias)
    if not record:return None
    try:
        return json.loads(vault(directory).decrypt(record.encode()))
    except (InvalidToken,ValueError,KeyError):
        raise HTTPException(503,"Saved Metricool connection could not be opened. Check the encryption key.") from None


def verify_target(params,headers):
    try:
        response=httpx.get("https://app.metricool.com/api/admin/simpleProfiles",params={"userId":params["userId"]},headers=headers,timeout=8)
        response.raise_for_status()
        result=response.json()
        profiles=result if isinstance(result,list) else result["data"]
        if not any(str(row.get("blogId",row.get("id","")))==params["blogId"] for row in profiles):
            raise HTTPException(409,"Metricool did not return that brand for this account.")
    except (httpx.HTTPError,KeyError,TypeError,ValueError,AttributeError):
        raise HTTPException(502,"Metricool could not verify account and brand access.") from None


def connect(request,alias,user,brand,token):
    require_studio(request)
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}",alias) or not user.isdigit() or not brand.isdigit() or not token.strip():
        raise HTTPException(422,"Check the alias, numeric account IDs and API token.")
    directory=request.app.state.data_dir
    key=vault(directory)
    params={"userId":user,"blogId":brand}
    verify_target(params,{"X-Mc-Auth":token})
    path=path_for(directory)
    with file_transaction(path):
        data=read(path)
        data[alias]=key.encrypt(json.dumps(dict(params=params,token=token)).encode()).decode()
        atomic_write_text(path,json.dumps(data))
    return {"brand":alias,"blogId":brand,"verified":True}
