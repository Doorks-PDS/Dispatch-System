"""Owner-scoped project targeting and read-only provider receipts."""
from app.services.atlas_settings import chat_model, setting
import base64
import json
import os
import re
from urllib.error import HTTPError
from urllib.request import Request, build_opener, HTTPRedirectHandler

from fastapi import HTTPException

from app.services.assistant_teaching import REPO, WORKFLOW, owner


def require_studio(request):
    if request.session.get("active_platform") != "sdc" or not owner(request):
        raise HTTPException(403, "Open Atlas with the configured owner account.")


def projects():
    targets = {"doorks": REPO}
    try:
        extra = json.loads(setting("ATLAS_CLIENT_REPOSITORIES", "{}"))
        for name, repo in extra.items():
            if (name == "doorks" or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", name)
                    or not re.fullmatch(r"[a-zA-Z0-9_-]+/[a-zA-Z0-9_-][a-zA-Z0-9_.-]*", repo)):
                raise ValueError()
            targets[name] = repo
    except (ValueError, AttributeError, TypeError):
        raise HTTPException(503, "Check the client project mapping on Render.") from None
    return targets


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def render_service(project):
    if project == "doorks":
        service = os.getenv("RENDER_SERVICE_ID","")
    else:
        try:
            service = json.loads(setting("ATLAS_CLIENT_RENDER_SERVICES","{}")).get(project,"")
        except (ValueError, AttributeError):
            raise HTTPException(503,"Check the client Render service mapping.") from None
    return service if isinstance(service,str) and re.fullmatch(r"srv-[a-z0-9]+",service) else ""


def receipt(request, provider, project="doorks"):
    require_studio(request)
    provider = provider.strip().lower()
    repo = projects().get(project)
    if not repo:
        raise HTTPException(422,"Choose a connected project: "+", ".join(projects()))
    token = ""
    if provider in ("github","codex"):
        token = setting("ATLAS_GITHUB_ACTIONS_TOKEN")
        url = f"https://api.github.com/repos/{repo}/actions/workflows/{WORKFLOW}"
    elif provider == "render":
        service = render_service(project)
        if not service:
            return f"Render service ID is unavailable for {project}."
        token = setting("ATLAS_RENDER_READ_TOKEN")
        url = f"https://api.render.com/v1/services/{service}/deploys?limit=1"
    elif provider == "openai":
        from urllib.parse import quote
        model = chat_model("sdc")
        token = os.getenv("OPENAI_API_KEY")
        url = "https://api.openai.com/v1/models/"+quote(model,safe="")
    elif provider == "twilio":
        sid = os.getenv("TWILIO_ACCOUNT_SID","")
        password = os.getenv("TWILIO_AUTH_TOKEN")
        if password and re.fullmatch(r"AC[a-fA-F0-9]{32}",sid):
            token = base64.b64encode(f"{sid}:{password}".encode()).decode()
        url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}.json"
    elif provider == "resend":
        token = os.getenv("RESEND_API_KEY")
        url = "https://api.resend.com/domains"
    else:
        return "Choose GitHub, Codex workflow, Render, OpenAI, Twilio or Resend."
    if not token:
        return f"{provider.title()} credentials are unconfigured."
    auth = ("Basic " if provider=="twilio" else "Bearer ")+token
    call = Request(url,headers={"Authorization":auth,"Accept":"application/json","User-Agent":"SDC-Atlas"})
    try:
        from app.services.assistant_activity import report
        report("Checking the "+provider.title()+" connection")
        with build_opener(NoRedirect()).open(call, timeout=8) as response:
            data = json.loads(response.read(262145))
        if provider == "render":
            if not data:
                return "Render returned no deployments for this service."
            deploy = data[0]["deploy"]
            return f"Latest Render deployment: {deploy['status']} · commit {str((deploy.get('commit') or {}).get('id','unknown'))[:12]}."
        if provider == "openai":
            if data.get("id") == model:
                return f"The studio OpenAI account can access {model}. The GitHub build uses its own repository secret."
            return "OpenAI returned a different model. Model access is unverified."
        if provider == "resend":
            domains = data["data"]
            return f"Resend reports {sum(row.get('status')=='verified' for row in domains)} verified domains on the returned page. Email delivery requires a separate receipt."
        if provider == "twilio":
            return f"Twilio account status: {data['status']}. Call routing requires a test call."
        return f"GitHub reports the Codex workflow in {repo} is {data['state']}. An actual run verifies model execution."
    except HTTPError as err:
        return f"{provider.title()} returned HTTP {err.code}. This connection could not be verified with the configured access."
    except (OSError, ValueError, TypeError, KeyError, IndexError):
        return f"{provider.title()} did not return a usable status."
