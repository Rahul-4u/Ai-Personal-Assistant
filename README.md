# JARVIS // Dynamic Personal AI Agent (Cross-Device PWA)

A full-featured, bilingual (**Bengali, Banglish, and English**) Personal AI Agent that acts on your behalf through a single unified command interface, packaged as an **installable Progressive Web App (PWA)** for Windows, Android, iOS, macOS, and any browser.

---

## 1. Architecture Overview

Jarvis separates the **Cloud / PWA Agent Brain** from the **Local Device Bridge** so you can access your agent securely from your phone anywhere while still controlling your Windows PC when the bridge is connected.

```text
┌──────────────────────────────────────────────────────────┐
│  Any Device (Phone / Tablet / Desktop Browser / PWA)     │
│  • Installable PWA (manifest.json, sw.js, standalone)    │
│  • Responsive Mobile-First & Desktop Tactical HUD        │
│  • Voice Input (Web Speech API + MediaRecorder fallback) │
│  • Voice Output (Edge-TTS MP3 + SpeechSynthesis fallback)│
└───────────────────────────┬──────────────────────────────┘
                            │ HTTPS / SSE / Bearer Token
                            ▼
┌──────────────────────────────────────────────────────────┐
│  Jarvis Brain & PWA Server (server.py + core/)           │
│  • Fast Local Router (zero-latency BN/Banglish/EN)       │
│  • Gemini Tool-Calling Agent (core/tool_router.py)       │
│  • Persistent Memory & Reminders (core/memory.py)        │
│  • Web Search, Code/File Automation, WordPress/CMS       │
│  • Bridge Manager (core/bridge_manager.py)               │
└───────────────────────────┬──────────────────────────────┘
                            │ WSS (/ws/bridge) or Local Fallback
                            ▼
┌──────────────────────────────────────────────────────────┐
│  Local Device Bridge (local_bridge.py + os_tools.py)     │
│  • Runs on your Windows PC                               │
│  • Executes OS-specific actions: Apps, WhatsApp,         │
│    YouTube, Volume, Screenshots, Lock/Desktop            │
└──────────────────────────────────────────────────────────┘
```

### Project Structure

- `server.py` — FastAPI server, PWA routes (`/`, `/voice`, `/manifest.json`, `/sw.js`), Auth middleware, SSE live feed (`/api/events`), WebSocket bridge (`/ws/bridge`).
- `core/config.py` — Environment configuration (portable paths, no hardcoded secrets).
- `core/memory.py` — Thread-safe persistent JSON memory (`save_memory`, `get_memory`, `search_memory`, `delete_memory`).
- `core/bridge_manager.py` — Remote WebSocket device bridge registry + automatic local Windows fallback.
- `core/tool_router.py` — Fast local router + Gemini multi-step tool planner.
- `local_bridge.py` — Standalone Windows PC bridge client for remote control from phone/cloud.
- `os_tools.py` — Windows OS automation tools (Apps, WhatsApp, YouTube, Volume, Screenshot, Quick Actions).
- `voice_engine.py` — Backend Edge-TTS & microphone helper.
- `browser_agent.py` — Playwright autonomous CMS/WordPress browser worker.
- `static/` — Installable PWA frontend (`index.html`, `voice.html`, `manifest.json`, `sw.js`, `icons/`).

---

## 2. Quick Local Setup (Windows)

1. **Run the one-click setup script:**
   Double-click `setup.bat` (or run in PowerShell/CMD):
   ```bat
   setup.bat
   ```
   This creates `venv`, installs `requirements.txt`, and creates `.env` from `.env.example`.

2. **Configure `.env`:**
   Open `.env` and set your `GEMINI_API_KEY`:
   ```env
   GEMINI_API_KEY=your_actual_gemini_api_key
   ```

3. **Start Jarvis:**
   Double-click `start_jarvis.bat` (or run `uvicorn server:app --host 0.0.0.0 --port 8000`).
   Open `http://localhost:8000` in Chrome or Edge.

---

## 3. Secure Cross-Device Reachability (Phone & Remote Access)

To use Jarvis from your Android/iOS phone over mobile data or Wi-Fi:

1. **Set an Access Token in `.env`:**
   ```env
   JARVIS_ACCESS_TOKEN=choose_a_strong_random_secret_here
   ```
   Restart Jarvis. Now all API/SSE/WebSocket endpoints require your token.

2. **Expose over HTTPS (Required for PWA Install & Mobile Mic):**
   - **Option A — Cloudflare Tunnel (Free & Recommended):**
     ```bash
     cloudflared tunnel --url http://localhost:8000
     ```
     Use the generated `https://....trycloudflare.com` (or your custom domain) on your phone.
   - **Option B — Tailscale Serve (Private Mesh VPN):**
     ```bash
     tailscale serve https / http://localhost:8000
     ```
   - **Option C — Cloud VPS / Render / Railway:**
     Deploy `server.py` (`./start.sh`) with `ENABLE_LOCAL_FALLBACK=false` and `JARVIS_ACCESS_TOKEN` set.
     Then on your Windows PC, set `JARVIS_BRIDGE_URL=wss://your-jarvis-domain.com/ws/bridge` in `.env` and run:
     ```bat
     start_bridge.bat
     ```
     Your phone PWA will talk to the Cloud Brain, and PC-specific commands will securely execute on your home Windows PC via the Local Bridge!

3. **Authenticate on Your Phone:**
   When you open the URL on your phone, Jarvis will prompt for your `JARVIS_ACCESS_TOKEN` (stored locally on your device).

---

## 4. Install as a Native-Like App (PWA)

- **Windows / macOS (Chrome or Edge):**
  Open your Jarvis URL -> Click the **📲 INSTALL APP** button in the top bar (or the install icon in the address bar). Jarvis opens in its own standalone app window!
- **Android (Chrome):**
  Open your HTTPS Jarvis URL -> Tap **📲 INSTALL APP** or Chrome Menu (`⋮`) -> **Add to Home screen / Install app**.
- **iPhone / iPad (Safari):**
  Open your HTTPS Jarvis URL in Safari -> Tap the **Share** button (`↑`) -> **Add to Home Screen**.
  *(Note: On iOS Safari, Jarvis automatically uses its built-in MediaRecorder voice fallback and tap-to-play audio unlock when needed.)*
