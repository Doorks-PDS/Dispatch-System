"""Owner-reviewed creative generation and Meta campaign reporting."""
from app.services.atlas_settings import setting
import json
import os
import re
import uuid
from pathlib import Path

import httpx
from fastapi import HTTPException

from app.services.file_transaction import atomic_write_text,file_transaction
from app.services.jesus_studio import require_studio


def meta_account():
    account=setting("ATLAS_META_AD_ACCOUNT","").removeprefix("act_")
    version=setting("ATLAS_META_GRAPH_VERSION","")
    token=setting("ATLAS_META_TOKEN","")
    if not re.fullmatch(r"\d+",account) or not re.fullmatch(r"v\d+\.\d+",version) or not token:
        raise HTTPException(503,"Configure the Meta token, ad account and Graph API version.")
    return account,f"https://graph.facebook.com/{version}/act_{account}",{"Authorization":"Bearer "+token}


def insights(request):
    require_studio(request)
    _,url,headers=meta_account()
    try:
        response=httpx.get(url+"/insights",headers=headers,timeout=10,params=dict(level="campaign",date_preset="last_7d",fields="campaign_name,spend,impressions,clicks,account_currency",limit=20))
        response.raise_for_status()
        rows=response.json()["data"]
        return "Meta campaigns · last 7 days (up to 20)\n"+("\n".join(f"{r['campaign_name']} · {r['spend']} {r['account_currency']} · {r['impressions']} impressions · {r['clicks']} clicks" for r in rows) or "No campaign results for this period.")
    except (httpx.HTTPError,ValueError,KeyError,TypeError):
        raise HTTPException(502,"Meta did not return campaign results. Check ad-account access.") from None


def marketing(request, text):
    approve=re.fullmatch(r"(approve|reject|check) marketing ([0-9a-f]{12})",text,re.I)
    draft=re.fullmatch(r"(generate (?:an? )?(?:image|photo) (?:of |for )?|(?:create|draft) (?:a )?paused meta campaign[: ]+)(.{1,1200})",text,re.I|re.S)
    report=re.fullmatch(r"(?:show|check|review)(?: me)? (?:my |our |the )?meta (?:ads|campaigns|ad performance)[?.! ]*",text,re.I)
    if not (approve or draft or report):
        return None
    require_studio(request)
    if report:
        return insights(request)
    path=Path(request.app.state.data_dir)/"assistant_teaching"/"marketing.json"
    with file_transaction(path):
        items=json.loads(path.read_text()) if path.exists() else {}
        if draft:
            kind="image" if draft[1].lower().startswith("generate") else "campaign"
            title=draft[2].strip()
            if not title:
                raise HTTPException(422,"Enter a creative brief or campaign name.")
            account=meta_account()[0] if kind=="campaign" else ""
            prior=next((k for k,v in items.items() if v["kind"]==kind and v["text"]==title and v["state"]=="pending" and v["account"]==account),None)
            key=prior or uuid.uuid4().hex[:12]
            items[key]=dict(kind=kind,text=title,state="pending",account=account)
            atomic_write_text(path,json.dumps(items))
            action="Generate one image" if kind=="image" else "Create paused campaign"
            request.state.assistant_review={"label":action,"approve":"Approve marketing "+key,"decline":"Reject marketing "+key}
            detail=("Higgsfield Soul Standard · one square image · billed to your Higgsfield API account." if kind=="image" else
                    f"Meta account {account} · traffic objective · ordinary product marketing · paused · no ad set or spend.")
            return f"{detail}\n{title}\nApprove marketing {key} or reject marketing {key}."
        verb,key=approve[1].lower(),approve[2].lower()
        row=items.get(key)
        if not row:
            raise HTTPException(404,"Marketing request unavailable.")
        if verb=="check" and row["kind"]=="image" and row["state"]=="submitted":
            response=fetch_image_status(row["external_id"])
            if image_url := next((line for line in response.splitlines()[1:] if line.startswith("https://")),None):
                request.state.studio_image_url=image_url
            return response
        if verb=="check" or row["state"]!="pending":
            return f"Marketing {key}: {row['state']}"+(" · "+row["external_id"] if row.get("external_id") else "")
        if verb=="reject":
            row["state"]="rejected"
            atomic_write_text(path,json.dumps(items))
            return "Marketing request dismissed."
        if row["kind"]=="campaign":
            account, url, headers=meta_account()
            if account!=row["account"]:
                raise HTTPException(409,"The Meta ad account changed. Dismiss this proposal and prepare a new one.")
            url+="/campaigns"
            payload={"name":row["text"],"status":"PAUSED","objective":"OUTCOME_TRAFFIC","special_ad_categories":[],"is_adset_budget_sharing_enabled":False}
        else:
            headers=image_headers()
            url="https://api.higgsfield.ai/higgsfield-ai/soul/standard"
            payload={"prompt":row["text"],"aspect_ratio":"1:1","batch_size":1}
        row["state"]="submission unconfirmed"
        atomic_write_text(path,json.dumps(items))
        try:
            result=httpx.post(url,headers=headers,json=payload,timeout=15)
            result.raise_for_status()
            external=str(result.json()["id" if row["kind"]=="campaign" else "request_id"])
            if not re.fullmatch(r"[a-zA-Z0-9_-]{1,160}",external):
                raise ValueError()
        except (httpx.HTTPError,KeyError,ValueError,TypeError):
            raise HTTPException(502,"Provider receipt unavailable. Check the provider before submitting another request.") from None
        row.update(state="submitted",external_id=external)
        atomic_write_text(path,json.dumps(items))
        return f"Provider accepted {row['kind']} {external}. Check marketing {key}."


def image_headers():
    token=os.getenv("HF_KEY","")
    if not token:
        raise HTTPException(503,"Configure the Higgsfield API credential on Render.")
    return {"Authorization":"Key "+token}


def fetch_image_status(external):
    try:
        res=httpx.get(f"https://api.higgsfield.ai/requests/{external}/status",headers=image_headers(),timeout=12)
        res.raise_for_status()
        data=res.json()
        urls=[image["url"] for image in data.get("images",[]) if str(image.get("url","")).startswith("https://")]
        return "Higgsfield · "+str(data["status"])+("\n"+"\n".join(urls[:1]) if urls else "")
    except (httpx.HTTPError,KeyError,TypeError,ValueError):
        raise HTTPException(502,"Higgsfield did not return a generation status.") from None
