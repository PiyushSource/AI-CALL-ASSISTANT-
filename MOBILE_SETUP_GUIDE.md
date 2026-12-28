# Android & India 24/7 Mobile Setup Guide

Follow these 4 steps to run your **AI Call Assistant** 24/7 on the cloud, install it as an app on your **Android phone**, and forward missed/busy calls from **Jio, Airtel, Vi, or BSNL**.

---

## Step 1: Deploy 24/7 to the Cloud (Render or Railway)

Because your laptop won't stay on all day, host the server online so it answers calls anytime.

### Option A: Render (using included `render.yaml` + `Dockerfile`)
1. Push this project folder to a **GitHub** repository (private is fine). `.gitignore` already excludes `.env`, `data/`, and `.venv/`.
2. Go to **https://render.com** → **New → Blueprint** (or **New → Web Service → Connect Repo → Docker**).
3. Select your GitHub repo.
4. Add your environment variables in Render:
   - `GEMINI_API_KEY` — from https://aistudio.google.com/apikey
   - `OWNER_NAME` — your name
   - `ASSISTANT_NAME` — e.g., `Aria`
   - `DASHBOARD_API_KEY` — generated automatically by `render.yaml` (save this! You'll enter it once on your phone to unlock the dashboard).
5. Deploy! Render gives you a permanent HTTPS URL like:
   `https://ai-call-assistant-xxxx.onrender.com`
   *(The app automatically detects `RENDER_EXTERNAL_URL` — you don't even have to set `PUBLIC_BASE_URL` manually.)*

> **Important tip about storage & sleep:**
> Render's free tier spins down after ~15 minutes of inactivity and resets local SQLite files on redeploy. For reliable 24/7 call answering (fast pickup + permanent call history), use a paid always-on plan with a persistent disk mounted at `/app/data` (or Railway with a volume).

### Option B: Railway
1. Connect your GitHub repo on **https://railway.app** (uses `Dockerfile` / `Procfile` automatically).
2. Add the same environment variables (`GEMINI_API_KEY`, `OWNER_NAME`, `ASSISTANT_NAME`, `DASHBOARD_API_KEY`).
3. Railway automatically provides `RAILWAY_PUBLIC_DOMAIN`, which the backend detects for webhooks.

---

## Step 2: Install the Dashboard App on Your Android Phone

1. Open your deployed HTTPS URL in **Chrome on Android**.
2. Enter your `DASHBOARD_API_KEY` when prompted (saved securely in your phone browser).
3. Tap the **"Install App"** button in the top bar (or Chrome menu `⋮` → **Add to Home screen / Install app**).
4. You now have a **Call AI** app icon on your home screen with a mobile bottom navigation bar!

---

## Step 3: Connect an Indian Virtual Phone Number (Exotel Recommended)

For India (`+91`) numbers, **Exotel** is usually the easiest choice for receiving forwarded Indian mobile calls:

1. Create an account at **https://exotel.com** and get an **ExoPhone** (10-digit Indian virtual number) with **Voicebot Applet / AgentStream** enabled.
2. In your **Call AI** app on Android, open the **Setup** tab and copy the **Exotel Voicebot Applet (WSS)** URL:
   `wss://your-app-domain.com/ws/exotel?sample-rate=16000`
3. Paste that WSS URL into your Exotel Call Flow's **Voicebot Applet** and assign the flow to your ExoPhone.

*(If you prefer **Twilio** instead: paste the **Twilio Voice Webhook (POST)** URL from the Setup tab into your Twilio phone number's Voice settings.)*

---

## Step 4: Forward Your Android Mobile Calls to the Virtual Number

Open the **Call AI** app on your phone → **Setup** tab → choose your SIM network (**Airtel / Vi / BSNL** or **Reliance Jio**) → enter your 10-digit virtual ExoPhone number → tap **Dial**!

### Quick Reference (10-digit virtual number `<NUM>`)

#### Reliance Jio
| When | Dial to Turn ON | Turn OFF |
|---|---|---|
| When unanswered *(Recommended)* | `*403*<NUM>` | `*404` |
| When busy | `*405*<NUM>` | `*406` |
| When unreachable / switched off | `*409*<NUM>` | `*410` |
| All calls | `*401*<NUM>` | `*402` |
| **Cancel ALL Jio forwarding** | `*413` | — |

#### Airtel / Vi / BSNL
| When | Dial to Turn ON | Turn OFF |
|---|---|---|
| When unanswered *(Recommended)* | `*61*<NUM>#` | `##61#` |
| When busy | `*67*<NUM>#` | `##67#` |
| When unreachable / switched off | `*62*<NUM>#` | `##62#` |
| All calls | `*21*<NUM>#` | `##21#` |
| Check status | `*#21#` | — |
| **Cancel ALL forwarding** | `##002#` | — |

*(If a code fails in your telecom circle, open Android **Phone App → ⋮ Settings → Calling Accounts → Call Forwarding** and enter your virtual number there.)*

### Safety Reminder
Keep **"Ring my real phone when mode is Available"** switched **OFF** in **Settings** whenever your SIM is forwarding calls to the virtual number — otherwise calls could bounce in a loop.

---

## Test Before Going Live
1. Open the **Call AI** app → **Simulator** tab.
2. Start a test call and speak/type in English, Hindi, Hinglish, or any other language.
3. Verify the message saves cleanly into the **Inbox** tab.
4. Then place a real test call to your ExoPhone (or decline a call on your Android SIM after enabling `*61*` / `*403*` forwarding).
