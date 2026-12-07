"""Provider-specific setup instructions with explicit verification checkpoints."""
from app.services.atlas_settings import setting
import os
import re

from app.services.jesus_studio import require_studio

RENDER="https://render.com/docs/configure-environment-variables"
GUIDES={
    "quickbooks desktop":([],
        ["On the office PC, open the intended company in QuickBooks Desktop. Press F2 and copy its company file path.",
         "In the PDS QuickBooks Hub, open Web Connector. Enter the path, create the connector and save its one-time password. Download the .qwc file.",
         "Add the .qwc in Web Connector with the company open and authorize the connection. Enter the connector password and select Update Selected. Back in the hub, choose Check result and verify the company name before queuing documents."],
        ["https://quickbooks.intuit.com/learn-support/en-us/help-article/install-products/set-quickbooks-web-connector/L4Vp7VI44_US_en_US"]),
    "web research":(["OPENAI_API_KEY","DOORKS_SDC_AGENT_ENABLED","SDC_ATLAS_WEB_SEARCH_ENABLED"],
        ["Open the SDC application's Environment page on Render. Set the API key there and set both enable flags to true. Apply the configuration.",
         "Reopen Atlas. Ask it to research the current installation steps for one named product and link the manufacturer documentation.",
         "Open the cited source and check the product edition and one specific instruction against the answer."],
        ["https://developers.openai.com/api/docs/guides/tools-web-search",RENDER]),
    "render":(["ATLAS_RENDER_READ_TOKEN"],
        ["Connect the intended repository and branch to its Render service. Check its build and start commands against the app.",
         "For Doorks use RENDER_SERVICE_ID. For a client, map its project alias to its service ID in ATLAS_CLIENT_RENDER_SERVICES. Store ATLAS_RENDER_READ_TOKEN and, for terminal deployments, ATLAS_RENDER_DEPLOY_TOKEN in the studio environment.",
         "Ask Atlas to check Render for the project. In the terminal, run render deploy to see the main commit, then render deploy with that SHA. Check render status for the deployment receipt."],
        ["https://render.com/docs/github","https://api-docs.render.com/reference/list-deploys"]),
    "openai":(["OPENAI_API_KEY"],
        ["Set the studio API key in its Render environment and select ATLAS_CHAT_MODEL for this studio. It uses the existing DOORKS_MOSES_MODEL setting until you choose its own model.",
         "Store the build project's OpenAI API key as the repository workflow secret. Keep keys out of code, briefs and chat.",
         "Check OpenAI in Atlas for studio model access. A completed GitHub build verifies the separate workflow connection."],
        ["https://developers.openai.com/api/reference/resources/models/methods/retrieve",RENDER]),
    "github":(["ATLAS_GITHUB_ACTIONS_TOKEN"],
        ["Select the target repository in Project files. For a new client, configure its alias in ATLAS_CLIENT_REPOSITORIES.",
         "Install the review and test workflows on its default branch. Configure the workflow's OpenAI API secret on GitHub and the repository-scoped Actions credential on Render.",
         "Ask Atlas to check GitHub, then approve a small example build. Open Build activity and verify the expected repository, diff and test result."],
        ["https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow",RENDER]),
    "metricool":(["ATLAS_METRICOOL_TOKEN","ATLAS_METRICOOL_USER_ID","ATLAS_METRICOOL_BRANDS"],
        ["Open the intended brand in Metricool and confirm its Instagram or Facebook account. Record the userId and the brand's blogId.",
         'On Render, enter the API token and user ID. Set the brands value to a JSON mapping such as {"atlas":"12345"}, using the real brand ID. Apply the configuration.',
         "Alternatively use Marketing → Connect Metricool with a server-configured ATLAS_CONNECTION_ENCRYPTION_KEY. Atlas verifies the selected brand and saves its encrypted credential. Open Schedule reel, enter a future Pacific time and the finished public MP4. Review the displayed brand and caption. Approval schedules this post. Check publication for its network status."],
        ["https://help.metricool.com/how-to-find-your-metricool-user-id-fabrt","https://help.metricool.com/basic-guide-for-api-integration-r97af"]),
}


def guide(request, provider):
    require_studio(request)
    if provider not in GUIDES:
        return "Setup guides: "+", ".join(GUIDES)+". For another provider, research its current official setup guide and identify the first verifiable connection."
    settings,steps,links=GUIDES[provider]
    def present(key):
        if key=="DOORKS_SDC_AGENT_ENABLED":
            from app.services.moses_agent import enabled
            return enabled("sdc")
        if key=="SDC_ATLAS_WEB_SEARCH_ENABLED":
            from app.services.moses_agent import web_enabled
            return web_enabled("sdc")
        return bool(setting(key,"").strip())
    status="\n".join(key+" · "+("present" if present(key) else "needs setup") for key in settings)
    return provider.title()+" setup\n"+status+"\n\n"+"\n\n".join(f"{i}. {s}" for i,s in enumerate(steps,1))+"\n\nOfficial guides\n"+"\n".join(links)


def requested(text):
    pick=re.fullmatch(r"(?:open |show |help me with )?(?:the )?setup guides?[?.! ]*",text,re.I)
    if pick:
        return ""
    for alias,provider in (("openai","openai"),("render","render"),("quickbooks desktop","quickbooks desktop"),("metricool","metricool"),("github","github"),("codex","github"),("web research","web research"),("web search","web research")):
        if alias in text.lower() and re.search(r"\b(connect|hook up|setup|set up|configure|walk me through)\b",text,re.I):
            return provider
    return None
