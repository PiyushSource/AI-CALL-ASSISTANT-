# Personal AI Call Assistant

A full-stack **Python (FastAPI) + Gemini Live API + Twilio / Exotel** personal call assistant that answers forwarded phone calls when you are unavailable, **auto-detects the caller's language**, asks why they are calling, takes a structured message, and shows everything inside a clean web dashboard.

## What's Included

- **Real-time multilingual voice AI (`app/ai_service.py`, `app/telephony.py`)**: Uses the official `google-genai` Live API (`client.aio.live.connect`) to greet callers warmly, match their language automatically (English, Hindi, Hinglish, Marathi, Tamil, Telugu, Spanish, etc.), handle barge-in interruptions, and save structured messages via tool calling.
- **Post-call summary fallback**: If a caller hangs up before the AI finishes saving the message, a background Gemini summary automatically extracts caller name, language, reason, summary, urgency, and callback time.
- **Dual telephony support**:
  - **Twilio Media Streams** (`POST /webhooks/twilio/voice` + `wss://<host>/ws/twilio`, 8kHz G.711 µ-law)
  - **Exotel Voicebot Applet / AgentStream** (`wss://<host>/ws/exotel?sample-rate=16000`, mono PCM16)
- **Pure-Python audio conversion (`app/audio.py`)**: Zero native C dependencies and compatible with Python 3.10–3.13+ (does not rely on the removed `audioop` module).
- **Web Dashboard (`static/`)**:
  - **Calls Inbox**: Search, filter (`All` / `Unread` / `Urgent`), summary cards, full transcripts, read/unread status, personal notes, and delete.
  - **Test Simulator**: Try conversations in any language right from your browser (with optional mic input + browser voice playback) **even before setting up a phone number**.
  - **Assistant Settings**: Edit your name, assistant name, voice, availability mode, away reason, expected return time, and personality live.
  - **Phone Setup**: One-click copyable webhook/WSS URLs and GSM call-forwarding dial codes.
- **SQLite storage (`app/database.py`)**: Zero external database setup needed; stored in `data/calls.db`.

---

## 1. Install Prerequisites & Run Locally (Windows)

> Python was not installed on this system when this project was generated. Install Python 3.12 first if you don't already have it.

Open **PowerShell** inside this project folder and run:

```powershell
# 1. Install Python 3.12 (skip if already installed)
winget install Python.Python.3.12

# 2. Restart PowerShell, then create & activate a virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 3. Install dependencies
pip install -r requirements.txt

# 4. Create your config file
Copy-Item .env.example .env
```

Now open `.env` and set your **Gemini API key** from https://aistudio.google.com/apikey:

```env
GEMINI_API_KEY=your_key_here
```

> **Note:** Check Google AI Studio for the latest supported Live API audio model ID if `gemini-2.5-flash-native-audio-preview-09-2025` is updated or deprecated in your region, and update `GEMINI_LIVE_MODEL` in `.env`.

Start the server:

```powershell
uvicorn app.main:app --reload --port 8000
```

Open **http://localhost:8000** in your browser.
(You can also test the UI immediately **without** a `GEMINI_API_KEY` — the **Test Simulator** tab runs in Demo Mode until you add your key!)

---

## 2. Expose Your Local Server for Real Phone Calls

Telephony providers (Twilio / Exotel) need a public `https://` / `wss://` URL:

```powershell
# Install ngrok if needed: winget install Ngrok.Ngrok
ngrok http 8000
```

Copy the `https://...ngrok-free.app` URL into `.env`:

```env
PUBLIC_BASE_URL=https://your-subdomain.ngrok-free.app
```

Restart `uvicorn` so the **Phone Setup** tab displays the updated public webhook and WebSocket URLs.

---

## 3. Connect a Virtual Phone Number

### Option A: Twilio (Global / US / UK / international numbers)
1. Buy a voice-capable phone number in the Twilio Console.
2. Open the number's **Voice Configuration**:
   - **A call comes in** → Webhook → `POST https://<your-domain>/webhooks/twilio/voice`
   - **Call status changes** → Webhook → `POST https://<your-domain>/webhooks/twilio/status`
3. Optional (recommended for production): set `TWILIO_AUTH_TOKEN` and `VALIDATE_TWILIO_SIGNATURE=true` in `.env` so webhook requests are cryptographically verified.

### Option B: Exotel (Popular in India)
1. Get an Exotel ExoPhone and enable the **Voicebot Applet** (AgentStream).
2. Point the Voicebot Applet WebSocket URL to:
   `wss://<your-domain>/ws/exotel?sample-rate=16000`
3. (Optional) `GET /webhooks/exotel/voicebot` returns the configured URL as JSON.

---

## 4. Forward Your Real Mobile Calls

Dial the appropriate GSM code from your phone's dialer (replace `<VIRTUAL_NUMBER>` with your Twilio or Exotel number, including country code). The **Phone Setup** tab inside the dashboard generates these automatically for you:

| Behavior | Dial Code |
|---|---|
| Forward when **unanswered** (Recommended) | `**61*<VIRTUAL_NUMBER>#` |
| Forward when **busy** | `**67*<VIRTUAL_NUMBER>#` |
| Forward when **unreachable / switched off** | `**62*<VIRTUAL_NUMBER>#` |
| Forward **all** calls immediately | `**21*<VIRTUAL_NUMBER>#` |
| **Cancel all** call forwarding | `##002#` |

> **Important (Avoid call loops):** If your real mobile SIM forwards calls to your virtual number, keep **"Ring my real phone when mode is Available"** turned **OFF** in Settings. Otherwise a call could bounce back and forth in a loop.

---

## Project Structure

```
ai-call-assistant/
├── .env.example          # Configuration template
├── requirements.txt      # Python dependencies
├── README.md             # Setup & forwarding guide
├── app/
│   ├── config.py         # Environment settings
│   ├── database.py       # SQLite repository (calls, transcripts, settings)
│   ├── audio.py          # Pure-Python G.711 mu-law & PCM16 resampling
│   ├── prompts.py        # Multilingual system & summary prompts
│   ├── ai_service.py     # Gemini Live API config, fallback summaries, simulator
│   ├── telephony.py      # Twilio Media Streams & Exotel Voicebot bridges
│   └── main.py           # FastAPI routes, webhooks, WebSockets, static UI
└── static/
    ├── index.html        # Dashboard UI
    ├── styles.css        # Responsive styles
    └── app.js            # Inbox, Simulator, Settings & Setup client logic
```

## Security Notes
- Before exposing the dashboard publicly (beyond local testing), set `DASHBOARD_API_KEY` in `.env`. All `/api/*` dashboard endpoints will require the `X-API-Key` header, and the UI will prompt you to unlock it.
- Enable `VALIDATE_TWILIO_SIGNATURE=true` with your `TWILIO_AUTH_TOKEN` when using Twilio in production.
- Never commit your `.env` file or `data/calls.db` to a public repository.
