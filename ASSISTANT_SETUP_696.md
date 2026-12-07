# Setting up Atlas and Moses

## Connect the owner

On the updated service, sign in with your Office Admin account and ask for **Assistant setup**. Copy your signed-in account ID to the Render service environment variable `DOORKS_ASSISTANT_OWNER_ID`. Apply the settings and repeat the command. The response should identify this account as the teaching owner. Keep the application's existing durable data directory mounted. It stores private chat histories, reviewed lessons and approval records.

## Turn on model and research tools

Set a project-scoped `OPENAI_API_KEY` on Render. Enable `DOORKS_SDC_AGENT_ENABLED=true` for Atlas and `DOORKS_MOSES_PDS_AGENT_ENABLED=true` for Moses. Use `SDC_ATLAS_WEB_SEARCH_ENABLED=true` to enable research for Atlas independently of the existing shared web-search setting. An enabled connection still needs a live test. Ask Atlas to look up a recent Atlas-related question, inspect the answer and verify the cited source. Check spend in [OpenAI API usage](https://platform.openai.com/usage).

## Review a code change

Install the included GitHub Actions workflow on the default branch of Doorks-PDS/Dispatch-System. Enable Actions and allow GitHub Actions to create pull requests. Supply a project-scoped OpenAI API key as the GitHub Actions secret `OPENAI_API_KEY`. On Render, set `ATLAS_GITHUB_ACTIONS_TOKEN` to a GitHub token restricted to that repository with Actions write permission. Store credentials in the respective service's secret settings.

Choose **Request code change** and describe a small change using public-safe wording. Atlas shows the exact request and an approval reference. Approval transmits the request to the public repo's Actions run. Find the run by its reference under **Actions → Atlas development review**. A successful run opens a draft PR. Inspect its diff, test the change and merge when ready. The repository's existing main-branch integration handles Render deployment. Keep control of merge permissions with the owner.

## Teach a workflow

In PDS, try “Teach Moses: When drafting a multi-trip invoice, group the work by visit date.” Review the proposed wording and use the approval reference. Try a fresh multi-trip example and inspect the result. Use **Show lessons** to see or retire a rule. Teach SDC preferences the same way with **Teach Atlas**. For phone intake, use **Teach receptionist**, approve the rule, download a fresh receptionist setup kit and put its updated prompt into your connected phone service. Validate with a test call before routing customers.

## Try the SDC workspace

Select a conversation in the left column to reopen it. On a phone, use **Chats & tools**. Use **SDC work** for production orders and **Sales & inquiries** for the shared storefront report. Use the workspace selector to open PDS and talk to Moses about service operations. Each assistant uses its own saved conversations and business records.
