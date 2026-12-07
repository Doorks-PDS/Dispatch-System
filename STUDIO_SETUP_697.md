# Atlas development and marketing workspace

Install the cumulative 6.97 patch on the 6.95 source tree for review. The 6.96 owner, storage, model, and research settings are described in ASSISTANT_SETUP_696.md. Keep client project keys, phone credentials, marketing tokens, and business data out of GitHub requests and example prompts.

## Code and release

In SDC, open Atlas → Terminal. Select the repository. Use Commands for the command list. Read commits with `git log`, inspect the changed files with `git diff 12`, and start a proposal with `codex Add an opening count to the door ticket`. GitHub runs the coding and test jobs on disposable Linux runners. The Mac-style console includes command history and shortcuts for commits, changes, and test runs.

On Render, `ATLAS_CLIENT_REPOSITORIES` is an optional JSON object mapping a short alias to an existing GitHub repository, for example `{"sample-shop":"your-org/sample-shop"}`. Each target needs a main branch, compatible source layout, both included workflows and its own repository secrets. The supplied workflow targets Python projects with requirements.txt, main.py and app, static, templates, and tests directories. Adapt that repository's workflow for a different stack. Give the project token access only to its intended repositories. Console reads use contents, pull requests and actions read access. Starting a runner requires actions write.

**Review a draft** starts Codex and opens a draft pull request. **Build, test & release** also authorizes automatic release of the generated changes if the project suite and merge rules pass. Enable that second option for selected aliases with `ATLAS_AUTO_RELEASE_PROJECTS=doorks,sample-shop` on Render. Set the GitHub Actions secret `ATLAS_RELEASE_TOKEN` in each opted-in repository. It needs permission to mark the PR ready and merge without bypassing branch rules. Enable squash merging. Keep the secret in GitHub. Only the final release job receives it. A failed test or required outside review stops the automatic merge. Render deploys according to the target service’s linked branch settings. A passing job or merge alone does not verify a healthy deployment.

For a separately reviewed draft, `pytest 12` tests the current PR revision. `gh run list` shows the results. After marking the draft ready, `release 12 <full SHA>` checks the latest test run for that revision and asks GitHub to merge that exact head. This optional path uses `ATLAS_GITHUB_RELEASE_TOKEN` on Render. `Check Render` checks the selected project’s deployment. Use `RENDER_SERVICE_ID` for Doorks and map each client alias to its own service in `ATLAS_CLIENT_RENDER_SERVICES`.

## Marketing, research and images

* **Meta:** Configure `ATLAS_META_AD_ACCOUNT`, `ATLAS_META_GRAPH_VERSION` and `ATLAS_META_TOKEN` for the intended ad account. Campaign reporting requires read access. Campaign creation requires management access. “Show Meta campaigns” returns seven-day campaign figures. “Draft a paused Meta campaign: Atlas scheduling demo” prepares an ordinary product-marketing campaign with the traffic objective. Check the account and category in the preview. It creates a paused campaign after approval. Creative, ad set, budget, audience and activation are still managed in Ads Manager.
* **Higgsfield:** Set `HF_KEY` on Render with the complete credential from your Higgsfield API account. “Generate an image of a walnut door in a bright entry” previews one paid Soul Standard generation. Approval submits it. “Check marketing” with the returned reference retrieves its status and image link. Higgsfield API usage is billed separately from a creator subscription. Documentation: https://open.higgsfield.ai/quick-start
* **Read an image:** Type a question, choose Read an image, and select a PNG, JPEG or WebP. The server checks the image and sends it to the configured OpenAI vision model. Without a model key, an installed Tesseract executable can transcribe visible text locally. The resulting observation stays in the selected conversation. Set `ATLAS_VISION_MODEL` to override the default model.
* **Web research:** Enable the SDC live agent and `SDC_ATLAS_WEB_SEARCH_ENABLED` on Render. Use its live web check and inspect citations in the returned answer.
* **Phone and email:** “Check Twilio” reads account status and “Check Resend” checks verified sending domains. These checks use the existing server credentials. Validate real calls and emails independently.

## Learning in daily use

When a correction means two different things, the assistant can show a short question with choices. A selected answer resumes the same scoped conversation. “From now on, group invoices by visit date” prepares a durable rule. A correction about the current job is handled in that task. Recognized correction patterns contribute category counts to the owner's **Improvement bin**. **Prepare fix** creates an anonymized development request for review. Feedback counts are signals and may include false positives.

The bundled field guide covers commercial door intake, closer identification, automatic entrances, accessibility questions, storefront and glass hardware, electrified openings, parts matching, job intake, scheduling and documents. Technical references include LCN's closer guide and the U.S. Access Board's entrance guide. PDS field data, model-specific manuals and verified job records supply the details for individual openings.

## Development workspace in Atlas

Project files and Git objects live under the studio service’s configured durable data directory. The runtime needs Git. The selected repository needs an existing main branch. Atlas fetches a shallow tree and requests file contents as needed. Its text editor handles individual files up to 4 MiB. Atlas can read these in chunks and edit a unique excerpt at the saved revision.

1. Select the repository in Terminal. Run `git pull`, then `git ls` or `git ls app`. Import an existing file with `git pull app/example.py`, or create a new file in Project files.
2. Save your edit, run `git add app/example.py` and inspect `git diff --staged`. Use `git commit -m "Describe the change"` to commit the staged snapshot on the server. `git status` shows newer edits separately.
3. Run `git push` to publish the workspace branch and open its pull request. The read credential is `ATLAS_GITHUB_ACTIONS_TOKEN`. Pushes and PR creation use `ATLAS_GITHUB_RELEASE_TOKEN` with contents and pull requests write permissions on the selected repository.
4. Use `pytest <PR>` and `gh run list` to check that revision. Review it and use `release <PR> <head SHA>` to merge once tests and repository rules pass. Run `git pull` after merging to start from the new main.
5. Select the corresponding Render web service, private service, worker or static site with its project mapping. Configure `ATLAS_RENDER_READ_TOKEN` for receipts and `ATLAS_RENDER_DEPLOY_TOKEN` for explicit deployments. `render deploy` shows the main SHA. `render deploy <SHA>` requests that exact revision. `render status` shows the provider’s receipts. An existing deployment for that SHA is reused. After a verified failure, `render retry <SHA>` starts another attempt.

Atlas can use its own model through `ATLAS_CHAT_MODEL`. Existing deployments continue to use the configured shared chat model until a studio model is selected. The setup screen shows the effective settings. Pre-rename connection keys, saved chats, and existing review branches continue to work.
