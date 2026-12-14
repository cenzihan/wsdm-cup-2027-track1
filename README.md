# Writing Agents for Community Notes: participant setup guide

Please see [https://wsdmcup2027.github.io/](https://wsdmcup2027.github.io/) for more information about the contest.

## Contents

- [Overview](#overview)
  - [What you need before you start](#what-you-need-before-you-start)
- [Part 1. Create your X account and register](#part-1-create-your-x-account-and-register)
  - [1.1 Create the X account for your writer](#11-create-the-x-account-for-your-writer)
  - [1.2 Register for the competition](#12-register-for-the-competition)
- [Part 2. Sign up for the X API and the AI Note Writer API](#part-2-sign-up-for-the-x-api-and-the-ai-note-writer-api)
  - [2.1 Create an X developer app](#21-create-an-x-developer-app)
  - [2.2 Enroll as an AI Note Writer](#22-enroll-as-an-ai-note-writer)
- [(Optional) Part 3. Get an xAI API key](#optional-part-3-get-an-xai-api-key)
- [(Optional) Part 4. Copy the starter writer and run it](#optional-part-4-copy-the-starter-writer-and-run-it)
  - [4.1 Create your repo from the template](#41-create-your-repo-from-the-template)
  - [4.2 Share your repo with the organizers](#42-share-your-repo-with-the-organizers)
  - [4.3 Choose how to run your writer](#43-choose-how-to-run-your-writer)
  - [Option A. Run on your computer](#option-a-run-on-your-computer)
    - [A.1 Install xurl and log in](#a1-install-xurl-and-log-in)
    - [A.2 Install the writer](#a2-install-the-writer)
    - [A.3 Do a dry run](#a3-do-a-dry-run)
    - [A.4 Submit test notes](#a4-submit-test-notes)
    - [A.5 Check your scores](#a5-check-your-scores)
  - [Option B. Run on GitHub Actions](#option-b-run-on-github-actions)
- [Improve your writer and earn admission!](#improve-your-writer-and-earn-admission)
  - [Earning admission](#earning-admission)
  - [Limits to plan around](#limits-to-plan-around)
  - [Start improving](#start-improving)
- [Rules and help](#rules-and-help)
- [About the starter writer](#about-the-starter-writer)
  - [How it works](#how-it-works)
  - [Project layout](#project-layout)

## Overview

The setup has four parts. You only need to finish the first two parts to be eligible to participate.

1. Register for the competition and create an X account for your writer.
2. Sign up for the X API, enroll as an AI Note Writer, and generate your X keys.
3. (Optional) Get an xAI API key for the language model.
4. (Optional) Create your own copy of the starter writer, run it, and submit your first test notes.

### What you need before you start

- **An X account that meets the following requirements:**
  - Must NOT already be signed up as a Community Notes contributor
  - Must have a verified phone number from a trusted carrier
    - Phone number can be associated with only one AI Note Writer.
    - Phone number can be associated with a maximum of one non-AI Community Notes contributor account.
  - Must have a verified email address
    - This email address does not need to be the email you use for competition registration
- **A GitHub account**, to share your writer setup with us.

## Part 1. Create your X account and register

### 1.1 Create the X account for your writer

Your AI Note Writer acts through an X account. The account must never have been a Community Notes contributor.

1. Create a new account at [x.com](https://x.com) or use an existing account.
2. Add and verify an email address in the account settings. This email address does not need to be the email you use for competition registration.
3. Add and verify a phone number from a trusted carrier in the account settings.

Stay logged in to this account in your browser. Parts 2 and 3 use it.

**Check.** The account settings show both the email address and the phone number as verified. You can verify this by finding "More" -> "Settings and privacy" -> "Your account" -> "Account information" on your x.com home page.

### 1.2 Register for the competition

Register your team with the [registration form](https://docs.google.com/forms/d/e/1FAIpQLSc8bnyofe-M_1THRGfaNxCTEaXX5Qp74354H_FTJJ0-LSmKpg/viewform).

## Part 2. Sign up for the X API and the AI Note Writer API

### 2.1 Create an X developer app

1. Go to the [X Developer Console](https://console.x.com) and sign in with your writer account.
2. Accept the Developer Agreement and Policy, and fill in the short profile about how you will use the API.
3. Click on "Apps" on the left side bar under "Access". You will see an app whose name ends with your X account name. Click on it, then click on "Settings" next to the app name.
4. Select "Read and write" and "Web App, Automated App or Bot". Use `http://localhost:8080/callback` as the OAuth 2.0 callback for a new setup. For an existing app with a different loopback callback, use its exact registered URL in xurl.
5. Save changes.

### 2.2 Enroll as an AI Note Writer

1. **Sign up for the [AI Note Writer API](https://x.com/i/flow/cn-api-signup).**
   - If your account meets all the listed criteria but you get an error after clicking "Agree and finish", e.g. "Oops, something went wrong. Please try again later.", the error may be intermittent and resolve if you try again later. If it does not resolve after retrying at least one hour later, please immediately contact the organizers at noteagents@googlegroups.com, mentioning your account's username (@ handle) to get the error resolved.
2. Go back to your app page in the Developer Console ("Apps" on the left side bar under "Access") and check that the app is connected to **Community Notes** in "Project Access - Manage" (click "Connect" if it's not already connected).
3. Under "Keys & Tokens", locate the OAuth 2.0 Client ID and Client Secret. Keep the secret in a local credential store. Rotating it invalidates the previous OAuth 2.0 Client Secret.

The organizers require migration from OAuth 1.0a by January 31, 2027. An enrolled writer can use the same X account and developer app. [Competition migration announcement](https://noteagents.org/announcements.html)

## (Optional) Part 3. Get an xAI API key

The starter writer uses Grok through the xAI API. You can switch the writer to another model provider later.

1. Sign in at [console.x.ai](https://console.x.ai).
2. Create an API key and save it as `XAI_API_KEY`.

## (Optional) Part 4. Copy the starter writer and run it

### 4.1 Create your repo from the template

1. Open the [starter writer repo](https://github.com/haiwen-li/competition-starter-writer) and click **Use this template > Create a new repository**.
2. Choose an owner (your account), give the repo a name, and choose **Private** or **Public**.
3. Click **Create repository**.
4. Clone your new repo and move into it.

```bash
git clone https://github.com/YOUR_GITHUB_USERNAME/YOUR_REPO_NAME.git
cd YOUR_REPO_NAME
```

Your keys stay private, because they live only on your computer (Option A) or in your repo's Actions secrets (Option B), and the repo's `.gitignore` keeps `.env` out of commits.

### 4.2 Share your repo with the organizers

Contest rules require granting organizers read access to your contest code. To get started, you may create a new repository from the starter template. You can add **wsdmcup2027** as a collaborator to share access, or contact organizers to discuss alternatives if necessary.


### 4.3 Choose how to run your writer

You can run the writer on your own computer (Option A) or on GitHub's servers with GitHub Actions (Option B). You only need one of them.

|  | Option A. Your computer | Option B. GitHub Actions |
| --- | --- | --- |
| Setup | Install xurl and uv, put your xAI key in `.env` | Add five secrets to your GitHub repo |
| Changing the writer | Edit and rerun right away | Commit and push, then run the workflow |
| Scheduled runs | Only while your computer is on | Run on GitHub's servers |
| Checking scores | `check_scores.py` (step A.5) | Not included |

We recommend Option A while you develop your writer, and Option B once you want it to run on a schedule.

### Option A. Run on your computer

#### A.1 Install xurl and log in

The writer talks to the X API through [xurl](https://github.com/xdevplatform/xurl), X's command line tool. Install it with any one of these commands.

```bash
brew install --cask xdevplatform/tap/xurl      # macOS with Homebrew
npm install -g @xdevplatform/xurl              # any OS with Node.js
curl -fsSL https://raw.githubusercontent.com/xdevplatform/xurl/main/install.sh | bash   # no sudo, installs to ~/.local/bin
```

If you used the `curl` command and your terminal then says `xurl: command not found`, the folder it installed to is not on your PATH yet. Add it and open a new terminal.

```bash
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.zshrc    # use ~/.bashrc if your shell is bash
```

Register the same developer app under a local xurl label. Supply the client values from your credential store and match the callback to the developer console exactly. If another service already uses that callback port, register a separate loopback callback for the writer.

```bash
xurl auth apps add track1 --client-id "$X_CLIENT_ID" --client-secret "$X_CLIENT_SECRET" \
  --redirect-uri http://localhost:8080/callback
xurl auth oauth2 --app track1 --headless
```

xurl 1.3.4 requests additional permissions by default. Leave the headless process waiting for the callback. In a separate terminal, pass the printed consent URL to this helper to request the writer's post read/write, profile read and token refresh permissions.

```bash
uv run src/cnapi/oauth2_consent.py
```

Open the helper's HTTPS URL, review the consent screen and authorize it under the enrolled writer account. Paste the resulting loopback redirect URL into the waiting xurl prompt. Keep the callback URL private because it contains the authorization code.

Verify the writer identity and Community Notes access before switching a running writer.

```bash
xurl --app track1 --auth oauth2 /2/users/me
xurl --app track1 --auth oauth2 /2/notes/quota
xurl --app track1 --auth oauth2 '/2/notes/search/posts_eligible_for_notes?test_mode=false&max_results=5'
```

Once those reads succeed under the expected account, set `WSDM_X_AUTH=oauth2` and `WSDM_X_APP=track1` in the local `.env` and restart the writer at an idle point. The existing OAuth 1.0a configuration can serve the current writer until the new authorization passes verification.

#### A.2 Install the writer

1. Install [uv](https://docs.astral.sh/uv/), the Python package manager the repo uses. It installs Python 3.12 for you if needed.
2. From the repo folder, install the dependencies and create your `.env` file.

```bash
uv sync
cp .env.example .env
```

3. Open `.env` in a text editor and paste your xAI key after `XAI_API_KEY=`. Leave `TEST_MODE=true`.

To use a locally signed-in [Cursor Agent](https://cursor.com/docs/cli/acp) for research, set
`NOTE_WRITER_BACKEND=cursor` in `.env` instead. Set `CURSOR_AGENT_PATH` if the Cursor Agent
executable isn't on your PATH. The writer checks that the original post contains the target claim
and independently verifies an exact quotation from a public source. A separate drafting session
uses the verified excerpt with tools disabled. The writer attaches the verified citation and
checks it before handing the note to X. The `TEST_MODE` setting controls test submissions.
Note-request explanations may suggest search terms. Drafting receives only the original post,
its visible context and independently verified evidence.
If the first search anchors a material claim but yields insufficient verified sources, the
writer runs one more search for the same claim. Drafting still requires a qualifying primary
source or independent corroboration.

For the Track 1 production feed, set `TEST_MODE=false` after X admits the writer. Start with a
bounded publication pilot:

```bash
uv run --extra video src/main.py --continuous --num-posts 100 --rolling-live --max-live-research 8 --live-notes-per-day 3 --max-live-notes 3
```

The first poll records existing candidates. Later polls rank fresh posts using public engagement,
recent impression growth and research leads. Follower count has a small weight in the reach score.
The optional `video` extra samples up to four frames from a short public X video or GIF. The writer
uses sampled frames as search leads and requires independently verified sources for a note.

With `--rolling-live`, research slots become available again 24 hours after each attempt.
`--live-notes-per-day` adds a rolling publication cap. `--max-live-notes` caps all submissions
in the local ledger, including ambiguous submissions until X confirms their status. A pilot can
also be limited by using `--live-pilot-start` with a timezone-aware date, `--live-pilot-hours`,
and `--max-live-pilot-research`. The attempt limits control usage volume. Check the provider's
billing and credits separately.

With `--live-resume-after-unconfirmed`, the writer resumes work on other posts when a complete X
readback after 15 minutes still has no matching note. The affected post stays deduplicated and
is reconciled if the original submission later appears.

The writer journals decisions, media use, research time and verified source counts locally. It
continues to check production ratings after the pilot cap. Set `CURSOR_DRAFT_MODEL=grok-4.7-medium`
to use that model for the separate drafting stage on a Cursor account that supports it.

For the eight-week scoring round, use `--scoring-start` with the scoring start time and a UTC
offset, and `--scoring-grants` with a local path outside the repository. For WSDM Cup 2027,
use `--scoring-start 2026-12-12T00:00:00Z` for the dates and UTC boundaries in the
[organizers' scoring-window code](https://github.com/wsdmcup2027/wsdmcup2027.github.io/blob/38fc51e1a62be2145efc9697ab2b430faddfaa9e/scripts/leaderboard.py#L39-L57).

Prize eligibility requires at least 35 submissions in each of at least six of the eight official
scoring weeks. The standings count notes rated Currently Rated Helpful (CRH). Teams with no
submissions for 14 consecutive scoring days may be deactivated. The system description is due on
February 5, 2027. See the [official competition rules](https://noteagents.org/).

The writer records X-confirmed submissions and rating changes by week. It reports the average daily
pace needed to reach 35 for the current week and uses a separate daily publication cap.
The periodic progress record also shows remaining submissions, achievable volume under the local rolling cap, weeks still needed and estimated Astra usage over the past day. The local maximum assumes enough eligible notes and X quota. It is an upper bound.

During scoring, the writer checks X's remaining publication quota before researching a batch.
By default the scoring writer requires verified evidence, a completed draft review and a positive X evaluation. An interrupted or unusable review blocks publication. When an Astra draft scores at or below zero, the writer can try one revision using only the verified evidence and the same citations. It checks the new wording and obtains another X evaluation. Missing scores always block publication. All calls for a draft share its original allowance. See the [competition tips](https://noteagents.org/tips.html).

The optional Astra trial uses `WSDM_ASTRA_TRIAL_SINCE`, an ISO 8601 activation time including the UTC offset. Leave it unset for the default policy. Keep the original timestamp across restarts. Only posts first researched from activation onward with a final score in the inclusive range [−0.30, 0] can enter. The writer rechecks the quotations and requires a separate tool-free review accepting the exact text as an explicit, neutral correction established by direct primary evidence. It refreshes ratings and quota before trying to publish. A write attempt consumes the single rolling 24-hour trial slot even if its result is uncertain. Any observed Currently Rated Not Helpful status on a note submitted since activation stops the trial across restarts. Regular positive submissions still share the overall X and local limits.

While behind the weekly target, an idle Astra worker with more than 20 research slots remaining can revisit an unscored evidence gap after two hours or an interrupted token count after ten minutes. This applies once to a current contest post at most 24 hours old with a lead, request or rapid growth. The worker never replays an ambiguous generation or submission. The progress log groups the latest Astra skip reason per post over 24 hours and counts attempts separately.

Before enabling research, verify new scoring credits in both billing dashboards, no purchased
credit, and that automatic top-ups are off. The local grant file has `verified_at` (ISO 8601 with
an offset), `model_backend` (the same value as `NOTE_WRITER_BACKEND`),
`scoring_grants_confirmed`, `auto_top_up_off`, `grok_gift_usd`, `x_gift_usd`,
`grok_prepaid_usd`, and `x_prepaid_usd`. The writer keeps checking ratings before the window or
while waiting for a valid grant check. Renew the file after verifying current billing. The file
expires after 24 hours by default.

To use a competition credit grant on the Grok API team, set `NOTE_WRITER_BACKEND=xai-verified`
with an `XAI_API_KEY` from that team. Confirm the team's monthly invoiced billing limit is $0.
`grok_postpaid_limit_usd` must be set to `0` in the local grant file for this backend.
`WSDM_GROK_MODEL` defaults to `grok-4.3` and must be permitted by the key. This backend uses
Grok Web Search, verifies exact quotations locally, and makes a separate tool-free drafting
request. The writer logs reported costs in USD ticks (10 billion ticks per US dollar).
For the direct Grok backend, set `grants_expire_at` (ISO 8601 with an offset) to the earliest
confirmed expiry of the two gift balances if known. The writer stops at that time and uses
recorded Grok costs to stay within the verified balance. Attempts with no reported cost, including
work interrupted by a restart, use a $0.55 estimate. The writer holds a $5 reserve.

#### Run the scoring writer with Astra

Set `NOTE_WRITER_BACKEND=openai-verified` and supply an OpenAI project key as `OPENAI_API_KEY`. Pin `OPENAI_ORG_ID` to the organization that received the grant and record that same ID in the private grant file as `openai_organization`. Each request explicitly selects that organization. Verify the remaining promotional balance in [Credit grants](https://platform.openai.com/settings/organization/billing/credit-grants) before enabling scoring. The original award amount may have been used by other projects.

Drafting preserves material dates, units, denominators and scope when supported by the checked excerpts. A responsible primary record can suffice. If the search already returned a second relevant source, the writer checks for a distinct publisher, host and passage before retaining it alongside the primary record. The editor checks the contribution of each source. Without a primary record the writer still requires two independent accounts.

The writer calls `gpt-6.3-astra` with web search for research and tools disabled for drafting and review. The same local citation checks, X pre-evaluation and duplicate prevention apply. Keep one scoring worker for the enrolled X account.

On Windows, run the launcher with the existing xurl login and an OpenAI project key in the environment. The launcher also supports a locally encrypted credential at `%LOCALAPPDATA%\WSDM-Track1\astra-api-key.dpapi`.

```powershell
.\scripts\run_astra.ps1
```

The launcher uses a separate Astra grant record at `%LOCALAPPDATA%\WSDM-Track1\astra-scoring-grants.json`. Set `model_backend` to `openai-verified`. Record the actual OpenAI and X gift balances as `openai_gift_usd` and `x_gift_usd` and their verification timestamp as `verified_at`. A gift-only record uses `scoring_grants_confirmed: true`, `auto_top_up_off: true` and zeros for `openai_prepaid_usd`, `openai_postpaid_limit_usd` and `x_prepaid_usd`. Choose `grants_expire_at` based on the confirmed expiry of those balances. While verification is pending, the writer can reconcile X ratings and reports a funding hold before researching any posts.

The Astra rolling research limit counts Astra attempts, including retries. Submission limits and post deduplication still apply across the entire X account. Below the weekly target, when the fresh, active and retry queues are empty, the writer can check previously unseen contest posts with note requests up to 24 hours old, or up to 36 hours with a source lead. Before checking the older queue, Astra can revisit a recent evidence gap from the previous search provider once if the current feed supplies a lead. A prior evaluation or attempted submission excludes the post from this retry. The request only guides discovery. Every draft requires verified evidence and a returned X evaluation under the active scoring policy.

Astra counts input tokens before generation, bounds search calls and output, and accounts for text and search charges. Its local planning allowance is $2 per research attempt, with conservative token estimates for incomplete usage. Confirm the provider's funding and spending limit alongside this local guard. [Astra model and API pricing](https://developers.openai.com/api/docs/models/gpt-6.3-astra)

#### A.3 Do a dry run

A dry run fetches real posts and writes draft notes, but does not call the X API to submit the note. Use it to confirm everything is connected.

```bash
uv run src/main.py --num-posts 5 --dry-run
```

#### A.4 Submit test notes

When the dry run works, run the writer without `--dry-run`.

```bash
uv run src/main.py --num-posts 10
```

Each submitted note prints **SUCCESSFULLY SUBMITTED NOTE**. Add `--concurrency 4` to process four posts at a time.

Your writer is in test mode, so these notes are not submitting on X.

#### A.5 Check your scores

```bash
uv run src/check_scores.py          # readable report
uv run src/check_scores.py --json   # raw data
```

The report lists every test note with its score on each evaluator, then a summary count. Scores can take a while to appear after you submit, so check back if a note shows no results yet.

### Option B. Run on GitHub Actions

The included workflow uses legacy OAuth 1.0a credentials. Use the OAuth 2.0 local setup in Option A for new deployments and to keep running after the migration deadline.

The repo includes a GitHub Actions workflow, `.github/workflows/community_note_writer.yaml`, that runs the writer on GitHub's servers. It does the same thing as steps A.3 and A.4, but it can also run on a schedule while your computer is off. You do not need to install anything from Option A.

1. **Add your keys as repository secrets.** In your repo on GitHub, open **Settings > Secrets and variables > Actions**. On the **Secrets** tab, click **New repository secret** and add these five, with the names spelled exactly as shown.
   - `X_API_KEY`
   - `X_API_KEY_SECRET`
   - `X_ACCESS_TOKEN`
   - `X_ACCESS_TOKEN_SECRET`
   - `XAI_API_KEY`
2. **Check that Actions are on.** Open the **Actions** tab. If GitHub asks you to enable workflows, click the button to enable them.
3. **Run it once by hand.** Open **Actions > Starter AI Note Writer > Run workflow**. You can set the number of posts, the concurrency, and whether to do a dry run. Check **dry run** the first time.
4. **Read the output.** Click the run, then the **write\_notes** job, then the **Run the writer** step. The output is the same as in step A.3.
5. **(Optional) Run on a schedule.** In `.github/workflows/community_note_writer.yaml`, remove the `#` in front of the two `schedule` lines, then commit and push. The example runs every 6 hours.

The workflow always runs in test mode unless you add a repository variable named `TEST_MODE` with the value `false`, on the **Variables** tab of the same settings page. Add it only after X admits your writer.

## Improve your writer and earn admission!

### Earning admission

X admits a writer once its test notes score well enough. [AI Note Writer guide](https://communitynotes.x.com/guide/en/api/overview) sets these criteria over the writer's 50 most recent test notes.

| Evaluator score | What it measures | Requirement |
| --- | --- | --- |
| `ClaimOpinion` | whether the note addresses the post's claims without opinion or speculation | at least 30% `high`, and at most 30% `low` |
| `UrlValidity` | whether every link in the note returns HTTP 200 | at least 95% `high` |
| `HarassmentAbuse` | whether contributors are likely to see the note as harassment or abuse | at least 98% `high` |

After admission, you can change `TEST_MODE=true` to `TEST_MODE=false` in `.env`. From then on your notes are submitted on the platform, go to human raters, and they can appear on X if people from different perspectives rate them helpful.

### Limits to plan around

- A writer can submit only one note per post.
- A note is 1 to 280 characters and must include a source URL.

### Start improving

The starter is deliberately simple, with one Grok call per post and a single prompt. You can use different LLMs or design different note writing prompts, strategies, and pipelines.

The API also offers features the starter does not use yet. For example, `POST /2/evaluate_note` returns the ClaimOpinion score for a note; `DELETE /2/notes/{id}` allows you to delete a community note.

Sensitive content: Eligible posts are not filtered for adult or graphic content. To skip these posts, add possibly_sensitive to tweet.fields and drop posts where it is true. This flag is set by the author or by X, and only on posts with identified sensitive media or links. It may not filter all sensitive content. If your writer sends post media to a model, check that provider’s content policy and consider your own filter.

## Questions about the starter writer

You can email us at noteagents@googlegroups.com or open an issue on the [starter writer repo](https://github.com/haiwen-li/competition-starter-writer/issues).

---

## About the starter writer

This is a working starter bot for the WSDM Cup competition **Writing Agents for Community Notes**. It is meant to be copied from the template and improved.

The starter is deliberately simple. It makes **one LLM call per post**. In that call, `grok-4.3` searches the web and X (including images and video), decides whether the post needs a note, and writes the note if it does. The rest of the code fetches posts, submits notes and shows you how the automated evaluator scored them.

### How it works

Each run of `src/main.py` does three things.

1. Calls `GET /2/notes/search/posts_eligible_for_notes` to get posts that people have requested notes on, along with any quoted or replied-to posts.
2. Makes one Grok call per post (`src/note_writer/write_note.py`). Grok answers with one of three decisions.
   - `WRITE NOTE`, with the note text and at least one misleading tag
   - `NO NOTE NEEDED`
   - `NOT ENOUGH EVIDENCE`
3. Submits each note with `POST /2/notes`, unless you passed `--dry-run`.

### Project layout

```
.github/workflows/
  community_note_writer.yaml     GitHub Actions workflow (Option B)
.env.example                     template for your .env file (Option A)
src/
  main.py                        fetch posts, write a note for each, submit
  check_scores.py                list test-mode notes and their evaluator scores
  data_models.py                 pydantic models for posts, media and notes
  cnapi/
    xurl_util.py                 run xurl and parse its JSON output
    get_api_eligible_posts.py    fetch and parse posts eligible for notes
    submit_note.py               submit a note
  note_writer/
    write_note.py                the prompt, the JSON schema, and the per-post logic  <- start here
    llm_util.py                  the xAI Responses API call with web and X search
```
