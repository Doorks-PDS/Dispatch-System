"""Approved brand publishing and a local, caption-led reel preview."""
from app.services.atlas_settings import required
import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx
from fastapi import HTTPException
from PIL import Image, ImageDraw, ImageFont

from app.services.file_transaction import atomic_write_text, file_transaction
from app.services.jesus_studio import require_studio
from app.services.jesus_threads import history, root

PLANNER = ["Brand", "Audience and goal", "Opening hook", "Middle beat", "Closing line", "Caption and CTA"]
PUBLISH = ["Brand alias", "Network (Instagram or Facebook)", "Final public MP4 URL", "Caption", "Pacific date and time (YYYY-MM-DD HH:MM)"]
ZONE = ZoneInfo("America/Los_Angeles")


def answers(request, thread, turn, fields):
    require_studio(request)
    entry = next((r for r in history(request,thread)["turns"] if r["id"]==turn), {})
    form = entry.get("studio_form") or {}
    if form.get("fields") != fields or not all(form.get("values") or []) or len(form["values"]) != len(fields):
        raise HTTPException(422,"Complete all fields and save this form first.")
    return form["values"]


def preview(request, thread, turn):
    brand, _, hook, middle, close, _ = answers(request,thread,turn,PLANNER)
    if any(len(line)>150 for line in (hook,middle,close)) or len(brand)>60:
        raise HTTPException(422,"Use a brand name up to 60 characters and on-screen lines up to 150 characters.")
    destination = root(request)/"reels"/(thread+"-"+turn+".mp4")
    with file_transaction(destination):
        if destination.exists():
            return destination
        binary = shutil.which("ffmpeg")
        if not binary:
            raise HTTPException(503,"Install FFmpeg on the application host to render reel previews.")
        with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
            folder = Path(tmp)
            for index,line in enumerate((hook,middle,close)):
                img=Image.new("RGB",(720,1280),("#142b29","#252e3b","#322b25")[index])
                draw=ImageDraw.Draw(img)
                font=ImageFont.load_default(size=46)
                small=ImageFont.load_default(size=26)
                draw.text((58,140),brand,fill="#e8bd91",font=small)
                draw.rectangle((58,218,160,224),fill="#e8bd91")
                lines=[]
                current=""
                for char in line:
                    if char=="\n" or draw.textlength(current+char,font=font)>580:
                        split=current.rfind(" ") if char!="\n" else -1
                        if split>0:
                            lines.append(current[:split]);current=current[split+1:]
                        else:
                            lines.append(current);current=""
                    if char!="\n":
                        current+=char
                lines.append(current)
                draw.multiline_text((58,418),"\n".join(lines),font=font,fill="#fff6e9",spacing=12)
                img.save(folder/f"frame{index}.png")
            try:
                subprocess.run([binary,"-nostdin","-loglevel","error","-framerate","1/4","-i",str(folder/"frame%d.png"),
                                "-r","24","-c:v","libx264","-threads","2","-pix_fmt","yuv420p","-movflags","+faststart",
                                str(folder/"reel.mp4")],check=True,timeout=45,capture_output=True)
            except (OSError,subprocess.SubprocessError):
                raise HTTPException(503,"The reel encoder could not finish this preview.") from None
            os.replace(folder/"reel.mp4",destination)
    return destination


def connection(alias,directory=None):
    from app.services.jesus_connections import credential
    saved=credential(directory,alias)
    if saved:
        return saved["params"],{"X-Mc-Auth":saved["token"]}
    try:
        brands=json.loads(required("ATLAS_METRICOOL_BRANDS"))
        brand=str(brands[alias])
        user=required("ATLAS_METRICOOL_USER_ID")
        token=required("ATLAS_METRICOOL_TOKEN")
        if not (brand.isdigit() and user.isdigit() and token):
            raise ValueError()
    except (KeyError,ValueError,TypeError):
        raise HTTPException(503,"Configure the Metricool brand alias, user ID and API token for scheduling.") from None
    return {"userId":user,"blogId":brand},{"X-Mc-Auth":token}


def future_time(text):
    try:
        local=datetime.strptime(text,"%Y-%m-%d %H:%M").replace(tzinfo=ZONE)
        if local.utcoffset()!=local.replace(fold=1).utcoffset() or local<=datetime.now(ZONE):
            raise ValueError()
    except ValueError:
        raise HTTPException(422,"Choose a future, unambiguous Pacific date and time.") from None
    return local.replace(tzinfo=None).isoformat()


def publish(request, text):
    match=re.fullmatch(r"(Review|Schedule|Check|Dismiss) reel ([a-f0-9-]{32,36}) ([a-f0-9-]{32,36})",text,re.I)
    if not match:
        return None
    verb,thread,turn=match.groups()
    if getattr(request.state,"jesus_thread",None)!=thread:
        raise HTTPException(409,"Open the original reel conversation.")
    alias,network,url,caption,when=answers(request,thread,turn,PUBLISH)
    network=network.strip().lower()
    address=urlsplit(url)
    if network not in {"instagram","facebook"} or address.scheme!="https" or not address.hostname or address.username or address.password or not address.path.lower().endswith(".mp4"):
        raise HTTPException(422,"Use Instagram or Facebook and the public HTTPS link to the final MP4.")
    params,headers=connection(alias.strip().lower(),request.app.state.data_dir)
    path=root(request)/"publishing"/(thread+"-"+turn+".json")
    endpoint="https://app.metricool.com/api/v2/scheduler/posts"
    with file_transaction(path):
        row=json.loads(path.read_text()) if path.exists() else {}
        target=[params["userId"],params["blogId"]]
        if row and row["target"]!=target:
            raise HTTPException(409,"The connected brand changed. Prepare a new review.")
        if verb.lower()=="check" and row.get("id"):
            try:
                response=httpx.get(endpoint+"/"+row["id"],params=params,headers=headers,timeout=12)
                response.raise_for_status()
                result=response.json()
                providers=(result.get("data") or result)["providers"]
                return "\n".join(str(p.get("network"))+" · "+str(p.get("status","unknown")) for p in providers)
            except (ValueError,TypeError,KeyError,httpx.HTTPError):
                raise HTTPException(502,"Metricool publication status could not be verified.") from None
        if row.get("state") in {"accepted","unconfirmed"}:
            return "Metricool "+row["state"]+(" · "+row["id"] if row.get("id") else ". Check the brand planner before submitting again.")
        if verb.lower()=="dismiss":
            atomic_write_text(path,json.dumps(dict(state="draft",target=target)))
            return "Reel kept as a draft."
        date=future_time(when)
        if verb.lower()=="review":
            atomic_write_text(path,json.dumps(dict(state="review",target=target)))
            request.state.assistant_review={"label":"Schedule reel","approve":f"Schedule reel {thread} {turn}","decline":f"Dismiss reel {thread} {turn}"}
            return f"Review scheduled publication · {turn}\n{alias} · brand {target[1]} · {network} · {when} Pacific\n{url}\n{caption}"
        if verb.lower()!="schedule" or row.get("state")!="review":
            raise HTTPException(409,"Review this reel before scheduling.")
        row["state"]="unconfirmed"
        atomic_write_text(path,json.dumps(row))
        payload=dict(publicationDate={"dateTime":date,"timezone":ZONE.key},text=caption,providers=[{"network":network}],
                     media=[url],saveExternalMediaFiles=True,autoPublish=True)
        payload[network+"Data"]={"type":"REEL"}
        try:
            response=httpx.post(endpoint,params=params,headers=headers,json=payload,timeout=20)
            response.raise_for_status()
            result=response.json()
            external=str((result.get("data") or result)["id"])
            if not external.isdigit():
                raise ValueError()
        except (httpx.HTTPError,TypeError,ValueError,KeyError):
            raise HTTPException(502,"Scheduling receipt unavailable. Check the Metricool planner before retrying.") from None
        row.update(state="accepted",id=external)
        atomic_write_text(path,json.dumps(row))
        return f"Metricool accepted reel {external} for {alias} on {network}, {when} Pacific. Check publication from the saved form."
