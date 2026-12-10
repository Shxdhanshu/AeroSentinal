# Deploying AeroSentinel on Streamlit Community Cloud

The app is ready for Streamlit Community Cloud: pinned requirements, no secrets in the repo, and sample
data that loads by itself on the first visit. Reviewers do not need to upload anything.

## What was checked (before deploying)

| Check | Result |
|---|---|
| `requirements.txt` | Pinned to the tested versions: streamlit 1.68.0, pandas 3.1.2, numpy 2.5.5, altair 6.4.0, opencv-python-headless 5.1.0.95, python-dotenv 1.2.4. `pytest` moved to `requirements-dev.txt`. `ultralytics` (torch, ~2 GB) left out on purpose. |
| Entry point | `app.py` at the repo root. |
| Python | Tested on a clean Python **3.12** install with only `requirements.txt` (+ pytest): 379 passed, 1 skipped (the live-YOLO test, because ultralytics is not installed). Also passes on 3.13. Not tested on 3.14. |
| Database | SQLite file `database/aerosentinel.db`, created on first visit. The schema and both sample sessions are built once per server process, even if several people open the app at once. |
| Environment variables / API key | Read from `.env` locally, or from Streamlit **Secrets** on the cloud (top-level secrets become environment variables). Verified: with `LLM_API_KEY` in secrets the sidebar shows `LLM: gemini (on)`; without it the app runs in rule-based mode. |
| Secrets in git | `.env` and `.streamlit/secrets.toml` are in `.gitignore`. A scan of the repo found no keys (only the dummy value `"k"` used in tests). |
| File paths | All stored paths are relative to the project root, so nothing breaks when the repo is cloned elsewhere. |
| Missing dependencies | Every third-party import is covered by `requirements.txt`. YOLO features check for ultralytics and show a notice instead of crashing. |
| Startup errors | Clean start, `/_stcore/health` returns `ok`, all six pages open with no errors in the browser or the server log. |

## Sample data that loads automatically

On an empty database the app loads two sessions:

1. `aerosentinel_day`: the 41-frame simulated patrol (shown first). 25 events, 5 alerts.
2. `video_sample_property`: a **recorded real YOLO run** on `data/videos/sample_property.mp4` (8 frames,
   13 detections). YOLO cannot run on the free cloud tier, so its saved output (`data/samples/video_sample.json`
   + 8 frame images) is replayed. Context, events and alerts are computed live from those detections.
   To record it again locally: `pip install ultralytics==8.4.231` then `python -m data.build_video_sample`.

Note: Community Cloud storage is temporary. When the app restarts the database is rebuilt from these samples,
so acknowledged alerts, injected frames and uploaded videos are lost. That is fine for a demo.

## Step 1: put the code on GitHub (your name only)

Run in PowerShell from the project folder. Commits use your own Git name and email, with no co-author lines.

```powershell
cd "D:\Mech-Project\company assignment\aerosentinel"
git init
git config user.name  "Sanidhya Jindal"
git config user.email "your-github-email@example.com"
git add .
git status            # check: no .env, no .streamlit/secrets.toml, no .venv, no database/*.db, no *.pt
git commit -m "AeroSentinel: agentic drone security analyst"
git branch -M main
git remote add origin https://github.com/Sanidhya-Jindal/aerosentinel.git   # create the empty repo on GitHub first
git push -u origin main
```

The repo must be **public**, or Community Cloud must be given access to it.

If `git status` ever shows `.env`, stop and run `git rm --cached .env` before committing. If a real key was
ever pushed, revoke it with the provider and create a new one; deleting the file later does not remove it
from git history.

## Step 2: deploy

1. Open https://share.streamlit.io and sign in with GitHub.
2. Click **Create app** (older screens say **New app**) and pick deploying from a GitHub repo.
3. Repository `Sanidhya-Jindal/aerosentinel`, branch `main`, main file path `app.py`.
4. Optional: choose a custom subdomain, e.g. `aerosentinel`.
5. Open **Advanced settings**:
   - **Python version: 3.12.** Choose it here. Community Cloud ignores `runtime.txt` and `.python-version`,
     and the Python version can only be changed later by deleting and redeploying the app.
   - **Secrets**: paste the contents of `.streamlit/secrets.toml.example` with your real key:
     ```toml
     LLM_PROVIDER = "gemini"
     LLM_API_KEY = "your-real-key"
     ```
     Keep these keys at the top level (no `[section]` header), otherwise they do not become environment
     variables and the app will not see them. Leave secrets empty to run in rule-based mode.
6. Click **Deploy**. The first build takes a few minutes (no torch, so it is a small install).

To change the key later: App settings, then Secrets, then save. The app restarts with the new key.

## Step 3: verify the public URL

Deployment counts as successful only when every item below passes on the public link. Use a private or
incognito window that is **not** signed in to Streamlit or GitHub, so you see what reviewers see.

**Public access**
- [ ] The URL opens in an incognito window with no login screen.
- [ ] It also opens on a phone using mobile data (a different network).
- [ ] `https://<your-app>.streamlit.app/_stcore/health` shows `ok`.
- [ ] If the GitHub repo is private, open the app's Settings, then Sharing, and make the app viewable by anyone (apps from public repos are public already).

**First load and sample data**
- [ ] On first load the Overview shows KPIs (41 frames, 25 events, 5 alerts) without clicking anything.
- [ ] The sidebar session picker lists `aerosentinel_day` and `video_sample_property`, with `aerosentinel_day` selected.
- [ ] The sidebar footer shows `LLM: gemini (on)` if you set a key, or `LLM: off: rule-based answers` if you did not.

**Each page**
- [ ] Overview: one-sentence summary, executive summary and charts appear.
- [ ] Live monitoring: Start plays frames; Next and Prev work; the drone map moves between zones.
- [ ] Live monitoring, Inject a frame: type `White truck parked inside the restricted zone`, choose
      `restricted_zone`, time `00:25:00`, click Process frame. A new session `aerosentinel_day_live` opens with a
      new alert.
- [ ] Event timeline: the chart and table load; the activity log downloads as .txt.
- [ ] Security alerts: 5 alerts; acknowledging one changes its status.
- [ ] Frame explorer: search `truck` returns frames; a time range `23:50` to `00:10` works across midnight.
- [ ] AI assistant: ask "What alerts fired at night?" You should get an answer that cites frame numbers.
      With a key, a follow-up like "Tell me more about the first one" should stay on topic.
- [ ] Switch the session to `video_sample_property`: frames 6 to 8 show the bus image; the sidebar says
      `Detection: YOLO on video frames`; the Timeline shows 6 events.
- [ ] Download session summary (sidebar) gives a Markdown file.

**Robustness**
- [ ] Open the app in two browsers at once and use both; neither shows an error.
- [ ] The video analysis section on Live monitoring shows the "YOLO is not installed here" notice, not a crash.
- [ ] In the cloud logs (Manage app, bottom right) there are no tracebacks.
- [ ] Ask more than 8 questions in one minute with a key set: the assistant asks you to wait (rate limit).

If a page fails: open **Manage app** to read the logs, fix locally, push again. The app redeploys by itself.

## Common problems

| Symptom | Fix |
|---|---|
| Build fails with "No matching distribution" | The app is on a newer Python than 3.12. Delete it and redeploy with Python 3.12 in Advanced settings. |
| Sidebar says `LLM: off` although you added a key | The key is under a `[section]` header, or the name is not exactly `LLM_API_KEY`. Fix it in Secrets, then save. |
| Assistant answers are slow, then rule-based | The key is wrong or the provider is down. The app falls back to rule-based answers; check the logs for `LLM request failed`. |
| App shows a "gone to sleep" screen | Free apps sleep after a period without visitors. Click the wake-up button, and open the app yourself shortly before you submit. |

## Running locally (unchanged)

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements-dev.txt
copy .env.example .env       # add LLM_API_KEY if you have one
streamlit run app.py
pytest -q
```
