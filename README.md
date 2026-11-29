# linkedin-github-autoposter

Automatically detect your GitHub achievements and contributions, draft a LinkedIn post with an AI, let you approve it, and only then publish it — all via GitHub Actions.

> **Nothing is ever posted to LinkedIn without your explicit approval.**

---

## What it does

1. **Detects** new GitHub events every 6 hours:
   - Pull requests you authored that got merged (including other people's repos)
   - Issues you opened that were closed
   - Issues you commented on (in someone else's repo) that were resolved
   - Any of your repos crossing a star milestone (10 / 50 / 100 / 500 / 1000)
   - Optional weekly digest of repos you starred

2. **Screenshots** the PR, issue, or repo page using Playwright (headless Chromium, 1280×720).

3. **Drafts** a LinkedIn post using Claude (Anthropic API) based on a prompt you can customise.

4. **Opens a GitHub Issue** in this repo labelled `draft`, containing the post text, links, and an embedded screenshot.

5. **You review the issue.** Add `approved` to publish, or `rejected` to discard.

6. On `approved`: publishes the post to LinkedIn (text + screenshot image), comments the LinkedIn post URL on the issue, then closes it. On `rejected`: closes the issue without publishing.

---

## Architecture

```
┌─────────────────────────────────────────────────────────────────────┐
│  Workflow 1: detect.yml  (every 6 h + manual trigger)               │
│                                                                     │
│  GitHub REST API                                                    │
│    ├─ /search/issues?q=author:{you}+is:merged                       │
│    ├─ /search/issues?q=author:{you}+is:closed                       │
│    ├─ /search/issues?q=commenter:{you}+is:closed+-user:{you}        │
│    └─ /users/{you}/repos  (star counts)                             │
│          │                                                          │
│          ▼                                                          │
│  detect.py  ──► state/processed.json (dedup, committed back)        │
│          │                                                          │
│          ▼  [new events only]                                       │
│  screenshot.py  (Playwright, public URLs only, 1280×720 PNG)        │
│          │                                                          │
│          ▼                                                          │
│  draft.py  (Anthropic API → 80–150 word post)                       │
│          │                                                          │
│          ▼                                                          │
│  GitHub Issues API  → open issue labelled "draft"                   │
│  GitHub Contents API → commit screenshot to drafts/                 │
└─────────────────────────────────────────────────────────────────────┘

         ▼  You review the issue and add a label
         
┌─────────────────────────────────────────────────────────────────────┐
│  Workflow 2: publish.yml  (triggered on issue label added)           │
│                                                                     │
│  "approved"                                                         │
│    ├─ parse post text from issue body                               │
│    ├─ download screenshot from raw.githubusercontent.com            │
│    ├─ LinkedIn API: GET /v2/userinfo  → member URN                  │
│    ├─ LinkedIn API: POST /rest/images?action=initializeUpload        │
│    ├─ LinkedIn API: PUT binary to upload URL                        │
│    ├─ LinkedIn API: POST /rest/posts  (text + image URN)            │
│    ├─ comment LinkedIn post URL on issue                            │
│    └─ close issue                                                   │
│                                                                     │
│  "rejected"                                                         │
│    └─ comment + close issue (no publish)                            │
└─────────────────────────────────────────────────────────────────────┘
```

---

## Project layout

```
.
├── src/
│   ├── detect.py       GitHub event detection + dedup
│   ├── screenshot.py   Playwright headless screenshots
│   ├── draft.py        Anthropic LLM post drafting
│   ├── linkedin.py     LinkedIn API publishing
│   ├── main.py         Orchestrator (Workflow 1)
│   └── publish.py      Approve/reject handler (Workflow 2)
├── prompts/
│   └── post_prompt.md  LLM system prompt (edit to change tone/style)
├── state/
│   └── processed.json  Event dedup state (auto-committed by Actions)
├── drafts/             Screenshot PNGs (auto-committed by Actions)
├── tests/
│   ├── test_detect.py  Unit tests — event detection + dedup
│   └── test_linkedin.py Unit tests — LinkedIn publisher
├── .github/workflows/
│   ├── detect.yml      Workflow 1
│   └── publish.yml     Workflow 2
├── .env.example        Template for local development
├── requirements.txt
└── README.md
```

---

## Step-by-step Setup

### 1. Fork / clone this repo

```bash
git clone https://github.com/YOUR_USERNAME/linkedin-github-autoposter
cd linkedin-github-autoposter
```

### 2. Create a LinkedIn Developer App

You need an OAuth 2.0 access token with the `w_member_social` and `openid` scopes.

1. Go to [LinkedIn Developer Portal](https://www.linkedin.com/developers/apps) and click **Create App**.
2. Fill in App Name (e.g. "GitHub AutoPoster"), LinkedIn Page (create a personal one if needed), and App Logo.
3. Go to the **Auth** tab:
   - Under **OAuth 2.0 scopes**, request: `openid`, `profile`, `w_member_social`
   - Add a redirect URL: `https://localhost:8000` (you won't use it, but LinkedIn requires at least one)
4. Go to the **Products** tab and request access to **Share on LinkedIn** and **Sign In with LinkedIn using OpenID Connect**. These may need a brief review — usually approved within minutes.
5. Once approved, go back to **Auth** tab and note your **Client ID** and **Client Secret**.
6. Get a token using the OAuth 2.0 Authorization Code flow:

   ```
   # Step A — open this URL in your browser and log in:
   https://www.linkedin.com/oauth/v2/authorization
     ?response_type=code
     &client_id=YOUR_CLIENT_ID
     &redirect_uri=https%3A%2F%2Flocalhost%3A8000
     &scope=openid%20profile%20w_member_social

   # Step B — after login you'll be redirected to:
   https://localhost:8000/?code=AQT...  ← copy the "code" value

   # Step C — exchange it for a token:
   curl -X POST https://www.linkedin.com/oauth/v2/accessToken \
     -d "grant_type=authorization_code" \
     -d "code=AQT..." \
     -d "redirect_uri=https://localhost:8000" \
     -d "client_id=YOUR_CLIENT_ID" \
     -d "client_secret=YOUR_CLIENT_SECRET"
   ```

   The response contains `access_token` — copy it. It is valid for **60 days**.

> [!WARNING]
> LinkedIn access tokens expire after 60 days. When the workflow fails with a 401 error, generate a new token using steps 6A–6C above and update the `LINKEDIN_ACCESS_TOKEN` secret.

### 3. Add GitHub Actions secrets

Go to your repo → **Settings → Secrets and variables → Actions → New repository secret**.

| Secret name | Value |
|---|---|
| `GITHUB_USERNAME` | Your GitHub username |
| `GROQ_API_KEY` | Free key from [console.groq.com/keys](https://console.groq.com/keys) |
| `GROQ_MODEL` | `llama-3.1-8b-instant` (free & fast) or `llama-3.3-70b-versatile` |
| `LINKEDIN_ACCESS_TOKEN` | The token from step 2 above |

> [!NOTE]
> `GITHUB_TOKEN` is provided automatically by GitHub Actions — you do **not** need to add it.

### 4. Create the "draft" and "approved"/"rejected" labels

In your repo, go to **Issues → Labels** and create:
- `draft` (colour: `#0075ca`)
- `approved` (colour: `#0e8a16`)
- `rejected` (colour: `#d93f0b`)

### 5. Run the first detection manually

Go to **Actions → Detect GitHub Events → Run workflow** to trigger an immediate run.

---

## How to approve a draft

1. Go to **Issues** in this repo and open the issue labelled `draft`.
2. Read the draft post text and check the screenshot.
3. Edit the post text directly in the issue if needed (the workflow re-reads it at publish time).
4. Add the **`approved`** label → the post is published to LinkedIn within seconds.
5. Or add the **`rejected`** label → the issue is closed, nothing is published.

---

## Customising the LLM prompt

Edit [`prompts/post_prompt.md`](prompts/post_prompt.md) to change the tone, length, or rules for the generated posts. The file is a plain system prompt — no code change required.

---

## Local development

```bash
# Install deps
pip install -r requirements.txt
playwright install chromium

# Copy and fill in env vars
cp .env.example .env
# edit .env with your real values

# Run detection (dry run — won't post to LinkedIn or open issues)
DRY_RUN=true PYTHONPATH=src python src/main.py

# Run tests
pytest tests/ -v
```

---

## Troubleshooting

### Token expiry (LinkedIn 401)

```
LinkedInTokenError: LinkedIn token is expired or invalid (HTTP 401).
```

Your 60-day token has expired. Repeat steps 6A–6C from the LinkedIn setup above and update the `LINKEDIN_ACCESS_TOKEN` secret.

### Missing LinkedIn permissions (403)

```
LinkedInTokenError: LinkedIn token lacks required permissions (HTTP 403).
```

Your LinkedIn app needs the **Share on LinkedIn** product approved. Check the **Products** tab in the LinkedIn Developer Portal and ensure `w_member_social` is in the approved scopes.

### No events detected

The workflow looks back **7 days** by default. If you haven't had any public activity in 7 days, no events will appear. You can trigger the workflow manually from the **Actions** tab at any time.

### Screenshot is blank or missing

GitHub pages sometimes require JS to render. The screenshot step waits 2 seconds after `domcontentloaded`; this is usually enough. If screenshots are consistently empty, check the Actions log for Playwright errors.

### Issue body is too long for `ISSUE_BODY` env var

For very long issue bodies, the env var may be truncated by the OS. If `publish.py` fails to parse the post text, manually copy the text into a new comment on the issue and re-add the `approved` label.

---

## Security notes

- All secrets are stored as GitHub Actions secrets, never in code or logs.
- Private repos are silently skipped — events are only created for public repos.
- The `state/processed.json` file is committed with `[skip ci]` in the commit message to avoid triggering recursive workflow runs.
- `DRY_RUN=true` can be set as a secret to test the full pipeline without publishing.
