"""Owner-approved weekly publishing schedules, processed independently of chat."""
from app.services.atlas_settings import setting
import hashlib
import json
import logging
import os
import re
import threading
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException

from app.services.file_transaction import atomic_write_text, file_transaction
from app.services.jesus_reels import ZONE, connection
from app.services.jesus_studio import require_studio

DAYS = ("Mon","Tue","Wed","Thu","Fri","Sat","Sun")
FIELDS = ["Brand alias","Network (Instagram or Facebook)","Days (Mon, Wed, Fri)","Pacific time (HH:MM)",
          "Approved MP4 URL","Caption to repeat"]
API = "https://app.metricool.com/api"


def verify(alias,directory=None):
    from app.services.jesus_connections import verify_target
    params,headers=connection(alias,directory)
    verify_target(params,headers)
    return params


def store(directory):
    return Path(directory)/"jesus_schedules"/"weekly.json"


def load(path):
    return json.loads(path.read_text()) if path.exists() else {}


def prepare(request,brand,network,days,time,url,caption):
    require_studio(request)
    brand,network=brand.strip().lower(),network.strip().lower()
    tokens=[s.strip().title() for s in days.split(",")]
    if not tokens or any(s not in DAYS for s in tokens) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d",time):
        raise HTTPException(422,"Choose weekdays such as Mon, Wed and a Pacific time such as 07:00.")
    media=urlsplit(url)
    if network not in {"facebook","instagram"} or media.scheme!="https" or not media.hostname or media.username or media.password or not media.path.lower().endswith(".mp4") or len(url)>2000 or not 1<=len(caption.strip())<=2000:
        raise HTTPException(422,"Supply a final public HTTPS MP4, caption and either Instagram or Facebook.")
    target=verify(brand,request.app.state.data_dir)
    owner=request.state.auth_user["id"]
    spec=dict(owner=owner,brand=brand,network=network,days=sorted(set(DAYS.index(s) for s in tokens)),
              time=time,url=url,caption=caption,target=target)
    key=hashlib.sha256(json.dumps(spec,sort_keys=True).encode()).hexdigest()[:16]
    path=store(request.app.state.data_dir)
    with file_transaction(path):
        data=load(path)
        row=data.setdefault(key,dict(spec=spec,state="draft",receipts={}))
        if row["state"]=="active":
            return f"Weekly series {key} is already active."
        if row["state"]=="uncertain":
            return f"Delivery uncertain for {key}. Check Metricool before preparing another series."
        atomic_write_text(path,json.dumps(data))
    request.state.assistant_review={"label":"Start weekly series","approve":"Start series "+key,"decline":"Pause series "+key}
    return (f"Review weekly series {key}\n{brand} · brand {target['blogId']} · {network}\n"
            +", ".join(DAYS[i] for i in spec["days"])+f" at {time} Pacific, every week until paused.\n"
            +url+"\n"+caption+"\nThe same approved reel and caption repeat at each slot.")


def control(request,text):
    require_studio(request)
    match=re.fullmatch(r"(Start|Pause) series ([a-f0-9]{16})",text,re.I)
    listing=text.casefold().rstrip("?.!")=="show posting schedules"
    if not match and not listing:
        return None
    uid=request.state.auth_user["id"]
    path=store(request.app.state.data_dir)
    with file_transaction(path):
        data=load(path)
        if listing:
            lines=[]
            for key,row in data.items():
                s=row["spec"]
                if s["owner"]!=uid:continue
                history=list(row["receipts"].items())
                latest=" · latest slot "+str(history[-1]) if history else ""
                lines.append(f"{key} · {row['state']} · {s['brand']} {s['network']} · "+", ".join(DAYS[i] for i in s["days"])+" "+s["time"]+" Pacific"+latest)
            return "\n".join(lines) or "No weekly schedules yet."
        verb,key=match.groups()
        row=data.get(key)
        if not row or row["spec"]["owner"]!=uid:
            raise HTTPException(404,"Series unavailable.")
        if verb.lower()=="start" and any(v=="unconfirmed" for v in row["receipts"].values()):
            raise HTTPException(409,"An earlier submission needs reconciliation in Metricool.")
        row["state"]="active" if verb.lower()=="start" else "paused"
        atomic_write_text(path,json.dumps(data))
        return f"Series {key} is {row['state']}. Existing Metricool posts remain in its planner."


def process(directory,now=None):
    path=store(directory)
    if not path.exists():return
    now=now or datetime.now(ZONE)
    for key in load(path):
        with file_transaction(path):
            data=load(path);row=data[key];s=row["spec"]
            if row["state"]!="active" or s["owner"]!=os.getenv("DOORKS_ASSISTANT_OWNER_ID"):continue
            for day in (now.date(),now.date()+timedelta(days=1)):
                if day.weekday() not in s["days"]:continue
                slot=datetime.fromisoformat(f"{day}T{s['time']}").replace(tzinfo=ZONE)
                if slot.utcoffset()!=slot.replace(fold=1).utcoffset() or not now<slot<=now+timedelta(hours=24):continue
                stamp=slot.isoformat()
                if stamp in row["receipts"]:continue
                try:
                    params,headers=connection(s["brand"],directory)
                except HTTPException:
                    continue
                if params!=s["target"]:
                    row["state"]="connection changed";atomic_write_text(path,json.dumps(data));break
                row["receipts"][stamp]="unconfirmed";row["state"]="uncertain"
                atomic_write_text(path,json.dumps(data))
                body=dict(publicationDate={"dateTime":slot.replace(tzinfo=None).isoformat(),"timezone":ZONE.key},
                          text=s["caption"],media=[s["url"]],saveExternalMediaFiles=True,autoPublish=True,
                          providers=[{"network":s["network"]}])
                body[s["network"]+"Data"]={"type":"REEL"}
                try:
                    res=httpx.post(API+"/v2/scheduler/posts",headers=headers,params=params,json=body,timeout=15)
                    res.raise_for_status();result=res.json()
                    external=str((result.get("data") or result)["id"])
                    if not external.isdigit():raise ValueError()
                except (httpx.HTTPError,KeyError,TypeError,ValueError,AttributeError):
                    break
                row["receipts"][stamp]=external;row["state"]="active"
                atomic_write_text(path,json.dumps(data))


class Publisher:
    def __init__(self,directory):
        self.directory=directory
        self.stop_event=threading.Event()

    def start(self):
        self.thread=threading.Thread(target=self.run,daemon=True,name="sdc-series")
        self.thread.start()

    def run(self):
        while not self.stop_event.is_set():
            try:
                process(self.directory)
                if setting("ATLAS_DAILY_RESEARCH",os.getenv("RENDER","false")).lower()=="true" and os.getenv("DOORKS_ASSISTANT_OWNER_ID"):
                    from app.services.jesus_radar import refresh
                    refresh(self.directory)
            except Exception:
                logging.getLogger(__name__).exception("Weekly schedule check failed")
            try:
                from app.services.atlas_campaign_research import process_due
                process_due(self.directory)
            except Exception:
                logging.getLogger(__name__).exception("Atlas campaign research schedule failed")
            self.stop_event.wait(60)

    def stop(self):
        self.stop_event.set()
