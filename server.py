import asyncio
import hashlib
import json
import os
import queue
import re
import struct
import time
from contextlib import asynccontextmanager
from typing import Optional

import edge_tts
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from google.genai import types

from core.bridge_manager import bridge_manager
from core.config import (
    ALLOWED_ORIGINS,
    BASE_DIR,
    BRIDGE_SECRET,
    JARVIS_ACCESS_TOKEN,
    LATEST_IMAGE_PATH,
    PRIMARY_MODEL,
    PRIMARY_PROVIDER,
    UPLOAD_DIR,
    VOICE_PROFILE_FILE,
)
from core.database import (
    create_conversation,
    db_list_memories_detailed,
    delete_conversation,
    get_messages,
    list_checkpoints,
    list_conversations,
    list_task_history,
)
from core.file_tools import (
    build_tree_json,
    delete_file as tool_delete_file,
    read_document,
    read_file as tool_read_file,
    restore_checkpoint,
    write_file as tool_write_file,
)
from core.memory import delete_memory, load_all_memory, save_memory
from core.providers import list_available_models
from core.safety import approval_manager, task_controller
from core.terminal_tools import run_dev_command
from core.tool_router import fast_local_router, orchestrator
from live_bus import emit_event, subscribers

try:
    from voice_engine import speak
except Exception:
    def speak(text: str, voice: str = None, blocking: bool = False):
        pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    bridge_manager.set_event_loop(asyncio.get_running_loop())
    yield


app = FastAPI(title="Jarvis Autonomous AI Development Assistant", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

STATIC_DIR = os.path.join(BASE_DIR, "static")
if os.path.isdir(STATIC_DIR):
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

_TTS_CACHE: dict[str, bytes] = {}
_TTS_CACHE_MAX = 60


# --- Auth Dependency ---

def _extract_token(request: Request) -> str:
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    x_tok = request.headers.get("X-Jarvis-Token", "").strip()
    if x_tok:
        return x_tok
    return request.query_params.get("token", "").strip()


async def require_auth(request: Request):
    if not JARVIS_ACCESS_TOKEN:
        return True
    token = _extract_token(request)
    if token != JARVIS_ACCESS_TOKEN:
        raise HTTPException(status_code=401, detail="Unauthorized: Invalid or missing Jarvis access token.")
    return True


# --- Voice Profile & Speaker Verification ---

def _extract_audio_features(wav_bytes: bytes) -> Optional[dict]:
    try:
        if len(wav_bytes) < 44:
            return None
        if wav_bytes[:4] == b"RIFF" and b"data" in wav_bytes:
            idx = wav_bytes.find(b"data") + 8
            pcm = wav_bytes[idx:]
            count = len(pcm) // 2
            if count < 400:
                return None
            raw_vals = struct.unpack(f"<{count}h", pcm[: count * 2])
            samples = [v / 32768.0 for v in raw_vals]
            active = [s for s in samples if abs(s) > 0.015]
            if len(active) < 300:
                active = samples
            rms = (sum(s * s for s in active) / len(active)) ** 0.5
            zcr = sum(
                1 for i in range(1, len(active))
                if (active[i] >= 0 and active[i - 1] < 0) or (active[i] < 0 and active[i - 1] >= 0)
            ) / max(1, len(active))
            bins = [0] * 8
            for s in active:
                idx_b = min(7, int(min(0.999, abs(s) * 6.0) * 8))
                bins[idx_b] += 1
            hist = [round(c / len(active), 5) for c in bins]
            return {"type": "pcm_sig", "rms": round(rms, 5), "zcr": round(zcr, 5), "hist": hist}

        byte_vals = list(wav_bytes)
        if len(byte_vals) < 500:
            return None
        mean_b = sum(byte_vals) / len(byte_vals)
        var_b = sum((x - mean_b) ** 2 for x in byte_vals) / len(byte_vals)
        zcr = sum(
            1 for i in range(1, len(byte_vals))
            if (byte_vals[i] - mean_b) * (byte_vals[i - 1] - mean_b) < 0
        ) / len(byte_vals)
        bins = [0] * 16
        for b in byte_vals:
            bins[min(15, b // 16)] += 1
        hist = [round(c / len(byte_vals), 5) for c in bins]
        return {
            "type": "stream_sig",
            "rms": round((var_b ** 0.5) / 128.0, 5),
            "zcr": round(zcr, 5),
            "hist": [round(x, 5) for x in hist],
        }
    except Exception as e:
        print(f"Audio feature error: {e}")
        return None


def _similarity_score(feat_a: dict, feat_b: dict) -> float:
    if not feat_a or not feat_b:
        return 0.0
    hist_a = feat_a.get("hist", [])
    hist_b = feat_b.get("hist", [])
    if len(hist_a) != len(hist_b) or not hist_a:
        return 0.0
    dot = sum(x * y for x, y in zip(hist_a, hist_b))
    norm_a = (sum(x * x for x in hist_a) ** 0.5) or 1e-6
    norm_b = (sum(y * y for y in hist_b) ** 0.5) or 1e-6
    cos_sim = max(0.0, min(1.0, dot / (norm_a * norm_b)))
    zcr_diff = abs(feat_a.get("zcr", 0.0) - feat_b.get("zcr", 0.0))
    zcr_sim = max(0.0, 1.0 - min(1.0, zcr_diff * 8.0))
    rms_a = feat_a.get("rms", 0.0)
    rms_b = feat_b.get("rms", 0.0)
    rms_ratio = min(rms_a, rms_b) / max(rms_a, rms_b, 1e-6)
    return round(cos_sim * 0.55 + zcr_sim * 0.25 + rms_ratio * 0.20, 4)


def load_voice_profile() -> dict:
    if os.path.exists(VOICE_PROFILE_FILE):
        try:
            with open(VOICE_PROFILE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"enrolled": False, "locked": True, "samples": []}


def save_voice_profile(profile: dict):
    with open(VOICE_PROFILE_FILE, "w", encoding="utf-8") as f:
        json.dump(profile, f, ensure_ascii=False, indent=2)


# --- PWA & Frontend Routes ---

@app.get("/")
def serve_home():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


@app.get("/voice")
def serve_voice():
    return FileResponse(os.path.join(STATIC_DIR, "voice.html"))


@app.get("/manifest.json")
def serve_manifest():
    return FileResponse(
        os.path.join(STATIC_DIR, "manifest.json"),
        media_type="application/manifest+json",
    )


@app.get("/sw.js")
def serve_sw():
    return FileResponse(
        os.path.join(STATIC_DIR, "sw.js"),
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"},
    )


@app.get("/icons/{filename}")
def serve_icon(filename: str):
    safe_name = os.path.basename(filename)
    path = os.path.join(STATIC_DIR, "icons", safe_name)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="Icon not found")
    return FileResponse(path, media_type="image/png")


@app.get("/download/bridge")
def download_bridge_exe():
    exe_path = os.path.join(BASE_DIR, "dist", "JarvisBridge.exe")
    if not os.path.exists(exe_path):
        raise HTTPException(status_code=404, detail="JarvisBridge.exe not built yet.")
    return FileResponse(exe_path, media_type="application/octet-stream", filename="JarvisBridge.exe")


# --- Health, Models & Auth ---

@app.get("/api/health")
def api_health():
    return {
        "ok": True,
        "auth_required": bool(JARVIS_ACCESS_TOKEN),
        "bridge": bridge_manager.get_status(),
        "default_provider": PRIMARY_PROVIDER,
        "default_model": PRIMARY_MODEL,
        "task_status": task_controller.status(),
    }


@app.get("/api/models", dependencies=[Depends(require_auth)])
def api_models():
    return {
        "default_provider": PRIMARY_PROVIDER,
        "default_model": PRIMARY_MODEL,
        "models": list_available_models(),
    }


@app.post("/api/auth/verify")
async def api_auth_verify(token: str = Form("")):
    if not JARVIS_ACCESS_TOKEN:
        return {"ok": True, "auth_required": False}
    if token.strip() == JARVIS_ACCESS_TOKEN:
        return {"ok": True, "auth_required": True}
    return JSONResponse({"ok": False, "detail": "Invalid token"}, status_code=401)


@app.get("/api/bridge/status", dependencies=[Depends(require_auth)])
def api_bridge_status():
    return bridge_manager.get_status()


@app.post("/api/bridge/pair", dependencies=[Depends(require_auth)])
def api_bridge_pair(code: str = Form(...)):
    matched = bridge_manager.find_by_pairing_code(code)
    if not matched:
        return JSONResponse(
            {"ok": False, "message": "❌ এই Pairing Code-এর সাথে কোনো পিসি কানেক্টেড পাওয়া যায়নি। পিসিতে start_bridge.bat চালু আছে কিনা দেখুন।"},
            status_code=404,
        )
    emit_event("success", f"🔗 Paired with PC: {matched['device_name']}")
    return {"ok": True, "device": matched, "bridge": bridge_manager.get_status()}


@app.api_route("/api/phone-alert", methods=["POST", "GET"], dependencies=[Depends(require_auth)])
async def api_phone_alert(request: Request, caller: str = "", message: str = ""):
    if request.method == "POST":
        try:
            ctype = request.headers.get("content-type", "")
            if "application/json" in ctype:
                body = await request.json()
                caller = caller or str(body.get("caller", ""))
                message = message or str(body.get("message", ""))
            else:
                form = await request.form()
                caller = caller or str(form.get("caller", ""))
                message = message or str(form.get("message", ""))
        except Exception:
            pass

    caller_clean = caller.strip()
    if message.strip():
        alert_text = message.strip()
    elif caller_clean:
        alert_text = f"আপনার ফোনে কল এসেছে! কল করছেন: {caller_clean}"
    else:
        alert_text = "আপনার ফোনে কল এসেছে!"

    emit_event("reminder", f"📞 {alert_text}")
    try:
        from core.tool_router import _local_show_pc_alert
    except Exception:
        _local_show_pc_alert = None

    res = await asyncio.to_thread(
        bridge_manager.execute_device_tool,
        "show_pc_alert",
        {"title": "📞 Jarvis Phone Call Alert", "message": alert_text},
        _local_show_pc_alert,
    )
    return {"ok": True, "alert": alert_text, "bridge_result": res}


# --- Conversations API ---

@app.get("/api/conversations", dependencies=[Depends(require_auth)])
def api_list_conversations():
    return {"conversations": list_conversations()}


@app.post("/api/conversations", dependencies=[Depends(require_auth)])
def api_create_conversation(
    title: str = Form("New Chat"),
    provider: str = Form(PRIMARY_PROVIDER),
    model: str = Form(PRIMARY_MODEL),
):
    return create_conversation(title=title, provider=provider, model=model)


@app.delete("/api/conversations/{cid}", dependencies=[Depends(require_auth)])
def api_delete_conversation(cid: str):
    return {"ok": delete_conversation(cid)}


@app.get("/api/conversations/{cid}/messages", dependencies=[Depends(require_auth)])
def api_conversation_messages(cid: str):
    return {"conversation_id": cid, "messages": get_messages(cid, limit=80)}


# --- Workspace File Explorer & Checkpoints API ---

@app.get("/api/files/tree", dependencies=[Depends(require_auth)])
def api_files_tree(root: str = "."):
    try:
        return {"items": build_tree_json(root)}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/files/read", dependencies=[Depends(require_auth)])
def api_files_read(path: str):
    return {"path": path, "content": tool_read_file(path)}


@app.post("/api/files/write", dependencies=[Depends(require_auth)])
def api_files_write(path: str = Form(...), content: str = Form(...)):
    msg = tool_write_file(path, content)
    return {"ok": msg.startswith("✅"), "message": msg}


@app.post("/api/files/delete", dependencies=[Depends(require_auth)])
def api_files_delete(path: str = Form(...)):
    msg = tool_delete_file(path)
    return {"ok": msg.startswith("✅"), "message": msg}


@app.get("/api/files/checkpoints", dependencies=[Depends(require_auth)])
def api_files_checkpoints():
    return {"checkpoints": list_checkpoints()}


@app.post("/api/files/restore", dependencies=[Depends(require_auth)])
def api_files_restore(checkpoint_id: int = Form(...)):
    msg = restore_checkpoint(checkpoint_id)
    return {"ok": msg.startswith("✅"), "message": msg}


# --- Integrated Terminal API ---

@app.post("/api/terminal/run", dependencies=[Depends(require_auth)])
async def api_terminal_run(command: str = Form(...)):
    output = await asyncio.to_thread(run_dev_command, command)
    return {"command": command, "output": output}


# --- Task Control & Approval API ---

@app.get("/api/tasks", dependencies=[Depends(require_auth)])
def api_tasks():
    return {"status": task_controller.status(), "history": list_task_history()}


_OAUTH_PENDING: dict[str, dict] = {}


@app.get("/api/wp/sites", dependencies=[Depends(require_auth)])
def api_wp_list_sites():
    from wordpress.site_manager import list_sites
    return {"sites": list_sites()}


@app.post("/api/wp/sites", dependencies=[Depends(require_auth)])
def api_wp_add_site(
    name: str = Form(""),
    url: str = Form(...),
    auth_type: str = Form("app_password"),
    username: str = Form(""),
    secret: str = Form(""),
    mcp_endpoint: str = Form(""),
):
    from wordpress.site_manager import add_site, connect_and_inspect_site
    site = add_site(
        name=name,
        url=url,
        auth_type=auth_type,
        username=username,
        secret=secret,
        mcp_endpoint=mcp_endpoint,
    )
    if auth_type != "oauth" or secret:
        res = connect_and_inspect_site(site["id"])
        return {"ok": res.get("ok", False), "site": res.get("site", site), "tools": res.get("tools", []), "error": res.get("error", "")}
    return {"ok": True, "site": site, "tools": [], "error": ""}


@app.post("/api/wp/sites/{site_id}/default", dependencies=[Depends(require_auth)])
def api_wp_set_default(site_id: str):
    from wordpress.site_manager import set_default_site
    return {"ok": set_default_site(site_id)}


@app.delete("/api/wp/sites/{site_id}", dependencies=[Depends(require_auth)])
def api_wp_delete_site(site_id: str):
    from wordpress.site_manager import delete_site
    return {"ok": delete_site(site_id)}


@app.post("/api/wp/sites/{site_id}/test", dependencies=[Depends(require_auth)])
def api_wp_test_site(site_id: str):
    from wordpress.site_manager import connect_and_inspect_site
    return connect_and_inspect_site(site_id)


@app.post("/api/wp/sites/{site_id}/oauth/start", dependencies=[Depends(require_auth)])
def api_wp_oauth_start(site_id: str, request: Request):
    from mcp_client.client import initiate_novamira_oauth
    from wordpress.site_manager import get_site
    site = get_site(site_id)
    if not site:
        raise HTTPException(status_code=404, detail="WordPress site not found")
    base_url = str(request.base_url).rstrip("/")
    redirect_uri = f"{base_url}/api/wp/oauth/callback"
    flow = initiate_novamira_oauth(site["url"], redirect_uri)
    flow["site_id"] = site_id
    _OAUTH_PENDING[flow["state"]] = flow
    return {"ok": True, "auth_url": flow["auth_url"]}


@app.get("/api/wp/oauth/callback")
def api_wp_oauth_callback(code: str = "", state: str = "", error: str = ""):
    from fastapi.responses import HTMLResponse
    from mcp_client.client import exchange_oauth_code
    from security.credentials import store_secret
    from wordpress.site_manager import connect_and_inspect_site

    if error:
        return HTMLResponse(f"<h3>OAuth Error: {error}</h3>", status_code=400)
    flow = _OAUTH_PENDING.pop(state, None)
    if not flow or not code:
        return HTMLResponse("<h3>Invalid or expired OAuth state.</h3>", status_code=400)
    try:
        tok = exchange_oauth_code(
            flow["token_endpoint"],
            flow["client_id"],
            code,
            flow["code_verifier"],
            flow["redirect_uri"],
        )
        access_token = tok.get("access_token", "")
        refresh_token = tok.get("refresh_token", "")
        sid = flow["site_id"]
        if access_token:
            store_secret(f"wp_site_{sid}_cred", access_token)
        if refresh_token:
            store_secret(f"wp_site_{sid}_refresh", refresh_token)
        connect_and_inspect_site(sid)
        return HTMLResponse(
            "<html><body style='background:#040911;color:#10f981;font-family:sans-serif;padding:40px;text-align:center;'>"
            "<h2>✅ WordPress OAuth Connected!</h2><p>You can close this tab and return to Jarvis.</p>"
            "<script>if(window.opener){window.opener.postMessage('wp_oauth_done','*');}</script></body></html>"
        )
    except Exception as e:
        return HTMLResponse(f"<h3>OAuth Token Exchange Failed: {e}</h3>", status_code=500)


@app.get("/api/mcp/servers", dependencies=[Depends(require_auth)])
def api_mcp_servers():
    from mcp_client.client import mcp_manager
    return {"servers": mcp_manager.list_servers()}


@app.get("/api/mcp/tools", dependencies=[Depends(require_auth)])
def api_mcp_tools(server_id: Optional[str] = None):
    from mcp_client.client import mcp_manager
    return {"tools": mcp_manager.list_all_tools(server_id=server_id)}


@app.get("/api/interpreter/devices", dependencies=[Depends(require_auth)])
def api_interpreter_devices():
    try:
        from interpreter.audio_devices import list_audio_devices
        return list_audio_devices()
    except Exception as e:
        return {"error": str(e), "microphones": [], "loopbacks": [], "outputs": [], "vb_cable_detected": False}


@app.post("/api/interpreter/launch", dependencies=[Depends(require_auth)])
def api_interpreter_launch():
    import subprocess, sys, platform
    if platform.system().lower() != "windows":
        return JSONResponse({"ok": False, "message": "PySide6 WASAPI Interpreter is supported on Windows PC."}, status_code=400)
    try:
        subprocess.Popen([sys.executable, "-m", "interpreter.desktop_ui"], cwd=BASE_DIR)
        emit_event("success", "🎙️ Real-Time Meeting Interpreter launched!")
        return {"ok": True, "message": "✅ Meeting Interpreter desktop window launched."}
    except Exception as e:
        return JSONResponse({"ok": False, "message": str(e)}, status_code=500)


@app.post("/api/task/stop", dependencies=[Depends(require_auth)])
def api_task_stop():
    task_controller.stop()
    return {"ok": True, "status": task_controller.status()}


@app.post("/api/task/pause", dependencies=[Depends(require_auth)])
def api_task_pause():
    task_controller.pause()
    return {"ok": True, "status": task_controller.status()}


@app.post("/api/task/resume", dependencies=[Depends(require_auth)])
def api_task_resume():
    task_controller.resume()
    return {"ok": True, "status": task_controller.status()}


@app.get("/api/approvals", dependencies=[Depends(require_auth)])
def api_approvals():
    return {"pending": approval_manager.list_pending()}


@app.post("/api/approvals/{req_id}", dependencies=[Depends(require_auth)])
def api_resolve_approval(req_id: str, approved: str = Form(...)):
    ok = approval_manager.resolve(req_id, approved.lower() in ("1", "true", "yes", "on"))
    return {"ok": ok}


# --- Memory Endpoints ---

@app.get("/api/memory", dependencies=[Depends(require_auth)])
def api_memory():
    return load_all_memory()


@app.get("/api/memory/detailed", dependencies=[Depends(require_auth)])
def api_memory_detailed():
    return {"items": db_list_memories_detailed()}


@app.post("/api/memory", dependencies=[Depends(require_auth)])
def api_save_memory(key: str = Form(...), value: str = Form(...), scope: str = Form("global")):
    msg = save_memory(key, value, scope=scope)
    return {"ok": True, "message": msg, "memory": load_all_memory()}


@app.delete("/api/memory/{key}", dependencies=[Depends(require_auth)])
def api_delete_memory(key: str):
    msg = delete_memory(key)
    return {"ok": True, "message": msg, "memory": load_all_memory()}


# --- Voice Lock Endpoints ---

@app.get("/api/voice-lock", dependencies=[Depends(require_auth)])
def api_get_voice_lock():
    prof = load_voice_profile()
    return {
        "enrolled": bool(prof.get("enrolled")),
        "locked": bool(prof.get("locked", True)),
        "samples_count": len(prof.get("samples", [])),
    }


@app.post("/api/voice-lock", dependencies=[Depends(require_auth)])
async def api_set_voice_lock(locked: str = Form("true"), reset_profile: str = Form("false")):
    prof = load_voice_profile()
    if reset_profile.lower() == "true":
        prof = {"enrolled": False, "locked": True, "samples": []}
        save_voice_profile(prof)
        emit_event("info", "🗑️ ভয়েস প্রোফাইল রিসেট করা হয়েছে।")
        return {"ok": True, "enrolled": False, "locked": True, "samples_count": 0}
    prof["locked"] = locked.lower() in ("1", "true", "yes", "on")
    save_voice_profile(prof)
    return {
        "ok": True,
        "enrolled": bool(prof.get("enrolled")),
        "locked": prof["locked"],
        "samples_count": len(prof.get("samples", [])),
    }


@app.post("/api/enroll-voice", dependencies=[Depends(require_auth)])
async def api_enroll_voice(audio: UploadFile = File(...)):
    raw = await audio.read()
    feat = _extract_audio_features(raw)
    if not feat:
        return JSONResponse(
            {"ok": False, "message": "ভয়েস স্যাম্পল খুব ছোট বা অস্পষ্ট। আরেকটু পরিষ্কারভাবে বলুন।"},
            status_code=400,
        )

    prof = load_voice_profile()
    samples = prof.get("samples", [])
    samples.append(feat)
    prof["samples"] = samples[-5:]
    prof["enrolled"] = True
    prof["locked"] = True
    save_voice_profile(prof)

    emit_event("success", f"🎙️ আপনার ভয়েস সেভ হয়েছে ({len(prof['samples'])} স্যাম্পল) — Voice Lock ON")
    return {
        "ok": True,
        "enrolled": True,
        "locked": True,
        "samples_count": len(prof["samples"]),
        "message": f"✅ আপনার ভয়েস সেভ হয়েছে ({len(prof['samples'])}/5 স্যাম্পল)!",
    }


@app.post("/api/verify-voice", dependencies=[Depends(require_auth)])
async def api_verify_voice(audio: UploadFile = File(...)):
    prof = load_voice_profile()
    if not prof.get("locked", True) or not prof.get("enrolled") or not prof.get("samples"):
        return {"allowed": True, "score": 1.0, "reason": "lock_off_or_not_enrolled"}

    raw = await audio.read()
    feat = _extract_audio_features(raw)
    if not feat:
        return {"allowed": True, "score": 0.75, "reason": "short_sample_pass"}

    scores = [_similarity_score(feat, s) for s in prof["samples"]]
    best_score = max(scores) if scores else 0.0
    threshold = 0.68
    allowed = best_score >= threshold

    if not allowed:
        emit_event("info", f"🔒 অচেনা কণ্ঠ ব্লক করা হয়েছে (match: {int(best_score * 100)}%)")

    return {
        "allowed": allowed,
        "score": best_score,
        "threshold": threshold,
        "reason": "matched" if allowed else "unknown_speaker",
    }


# --- Live SSE Stream ---

@app.get("/api/events", dependencies=[Depends(require_auth)])
async def sse_events(request: Request):
    q = queue.Queue()
    subscribers.append(q)

    async def event_generator():
        try:
            yield ": connected\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    data = q.get_nowait()
                    yield f"data: {data}\n\n"
                except queue.Empty:
                    await asyncio.sleep(0.15)
        finally:
            if q in subscribers:
                subscribers.remove(q)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )


# --- TTS, Voice & Chat Endpoints ---

@app.post("/api/tts", dependencies=[Depends(require_auth)])
async def api_tts(text: str = Form(...), gender: str = Form("female")):
    clean = re.sub(r"```[\s\S]*?```", " Code generated. ", text)
    clean = re.sub(r"https?://\S+", "", clean)
    clean = re.sub(r"[*_#`~>|✅❌⚡🔊🎙️🧠📋🗂️📖🔧✍️💻🎨🔍🖱️⏰⚙️📸💬📞▶️🔒]", "", clean)
    clean = re.sub(r"\s+", " ", clean).strip()[:240]
    if not clean:
        return Response(content=b"", media_type="audio/mpeg", headers={"X-Voice-Played": "none"})

    bn_chars = re.findall(r"[\u0980-\u09FF]", clean)
    is_bn = len(bn_chars) >= 3
    g = gender.strip().lower()

    if is_bn:
        voice = "bn-BD-NabanitaNeural" if g == "female" else "bn-BD-PradeepNeural"
    else:
        voice = "en-GB-SoniaNeural" if g == "female" else "en-GB-RyanNeural"

    cache_key = hashlib.sha256(f"{voice}:{clean}".encode("utf-8")).hexdigest()
    cached = _TTS_CACHE.get(cache_key)
    if cached and len(cached) > 300:
        return Response(content=cached, media_type="audio/mpeg", headers={"X-Voice-Played": "mp3"})

    try:
        comm = edge_tts.Communicate(clean, voice)
        audio_bytes = bytearray()
        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                audio_bytes.extend(chunk["data"])

        audio_data = bytes(audio_bytes)
        if len(audio_data) > 300:
            if len(_TTS_CACHE) >= _TTS_CACHE_MAX:
                _TTS_CACHE.pop(next(iter(_TTS_CACHE)))
            _TTS_CACHE[cache_key] = audio_data
            return Response(content=audio_data, media_type="audio/mpeg", headers={"X-Voice-Played": "mp3"})
    except Exception as e:
        print(f"Edge-TTS fallback triggered: {e}")

    await asyncio.to_thread(speak, clean)
    return Response(content=b"", media_type="audio/mpeg", headers={"X-Voice-Played": "backend"})


async def _prepare_upload_context(message: str, file: Optional[UploadFile]) -> tuple[str, list]:
    extra_parts = []
    msg = message
    if file and file.filename:
        raw = await file.read()
        ctype = file.content_type or ""
        safe_name = os.path.basename(file.filename)
        saved_path = os.path.join(UPLOAD_DIR, safe_name)
        with open(saved_path, "wb") as f:
            f.write(raw)

        if ctype.startswith("image/") or safe_name.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
            with open(LATEST_IMAGE_PATH, "wb") as f:
                f.write(raw)
            msg = (
                f"{msg}\n\n[সিস্টেম নোট: ইউজার একটি ছবি দিয়েছে ({safe_name})। "
                f"ডিজাইন ক্লোন বা তৈরি করতে `clone_or_build_design_fast` কল করার সময় `use_uploaded_image=True` পাস করবে।]"
            )
            extra_parts.append(types.Part.from_bytes(data=raw, mime_type=ctype or "image/png"))
        else:
            doc_text = read_document(saved_path)
            msg = f"{msg}\n\n[Uploaded File: {safe_name}]\n{doc_text[:10000]}"
    return msg, extra_parts


@app.post("/api/voice", dependencies=[Depends(require_auth)])
async def api_voice(
    audio: UploadFile = File(...),
    client_tts: str = Form("0"),
    conversation_id: str = Form("default"),
    provider: str = Form(PRIMARY_PROVIDER),
    model: str = Form(PRIMARY_MODEL),
):
    audio_bytes = await audio.read()
    mime = audio.content_type or "audio/wav"
    if ";" in mime:
        mime = mime.split(";", 1)[0].strip()

    emit_event("thinking", "⚡ ভয়েস কমান্ড প্রসেস হচ্ছে...")
    prompt = (
        "Listen to the user's voice command (English, Bengali, or Banglish) and execute the right tool immediately. "
        "Reply very briefly (1 short sentence) in the SAME language the user spoke."
    )
    reply = await asyncio.to_thread(
        orchestrator.run_conversation_turn,
        conversation_id,
        prompt,
        provider,
        model,
        bridge_manager.get_status()["mode"],
        bool(os.getenv("WP_URL") and os.getenv("WP_USER") and os.getenv("WP_APP_PASS")),
        None,
        [types.Part.from_bytes(data=audio_bytes, mime_type=mime)],
    )
    emit_event("done", "✨ সম্পন্ন!")
    if client_tts != "1":
        speak(reply)
    return {"reply": reply, "memory": load_all_memory(), "bridge": bridge_manager.get_status()}


@app.post("/api/chat", dependencies=[Depends(require_auth)])
async def api_chat(
    message: str = Form(...),
    image: Optional[UploadFile] = File(None),
    client_tts: str = Form("0"),
    conversation_id: str = Form("default"),
    provider: str = Form(PRIMARY_PROVIDER),
    model: str = Form(PRIMARY_MODEL),
):
    msg = message.strip()
    if msg.lower() == "/reset":
        new_conv = create_conversation("New Chat", provider=provider, model=model)
        emit_event("success", "🔄 নতুন সেশন শুরু হয়েছে।")
        return {
            "reply": "🔄 নতুন সেশন শুরু হয়েছে। এখন স্বাভাবিকভাবে আপনার কাজের কথা বলুন!",
            "conversation_id": new_conv["id"],
            "memory": load_all_memory(),
            "bridge": bridge_manager.get_status(),
        }

    if not (image and image.filename):
        instant = fast_local_router(msg)
        if instant:
            emit_event("done", "⚡ ইনস্ট্যান্ট সম্পন্ন!")
            if client_tts != "1":
                speak(instant)
            return {"reply": instant, "memory": load_all_memory(), "bridge": bridge_manager.get_status()}

    emit_event("thinking", "⚡ Jarvis আপনার নির্দেশ বিশ্লেষণ করছে...")
    prepared_msg, extra_parts = await _prepare_upload_context(msg, image)
    has_wp_api = bool(os.getenv("WP_URL") and os.getenv("WP_USER") and os.getenv("WP_APP_PASS"))

    reply = await asyncio.to_thread(
        orchestrator.run_conversation_turn,
        conversation_id,
        prepared_msg,
        provider,
        model,
        bridge_manager.get_status()["mode"],
        has_wp_api,
        None,
        extra_parts or None,
    )
    emit_event("done", "✨ কাজ সম্পন্ন হয়েছে!")
    if client_tts != "1":
        speak(reply)
    return {
        "reply": reply,
        "conversation_id": conversation_id,
        "memory": load_all_memory(),
        "bridge": bridge_manager.get_status(),
    }


@app.post("/api/chat/stream", dependencies=[Depends(require_auth)])
async def api_chat_stream(
    message: str = Form(...),
    image: Optional[UploadFile] = File(None),
    conversation_id: str = Form("default"),
    provider: str = Form(PRIMARY_PROVIDER),
    model: str = Form(PRIMARY_MODEL),
):
    msg = message.strip()
    prepared_msg, extra_parts = await _prepare_upload_context(msg, image)

    async def stream_gen():
        if not (image and image.filename):
            instant = fast_local_router(msg)
            if instant:
                yield json.dumps({"type": "token", "text": instant}, ensure_ascii=False) + "\n"
                yield json.dumps({"type": "done", "reply": instant, "memory": load_all_memory(), "bridge": bridge_manager.get_status()}, ensure_ascii=False) + "\n"
                return

        token_q: asyncio.Queue = asyncio.Queue()
        loop = asyncio.get_running_loop()

        def on_token(t: str):
            loop.call_soon_threadsafe(token_q.put_nowait, {"type": "token", "text": t})

        has_wp_api = bool(os.getenv("WP_URL") and os.getenv("WP_USER") and os.getenv("WP_APP_PASS"))

        def worker():
            try:
                res = orchestrator.run_conversation_turn(
                    conversation_id=conversation_id,
                    user_message=prepared_msg,
                    provider_name=provider,
                    model_name=model,
                    bridge_mode=bridge_manager.get_status()["mode"],
                    has_wp_api=has_wp_api,
                    on_token=on_token,
                    extra_parts=extra_parts or None,
                )
                loop.call_soon_threadsafe(token_q.put_nowait, {
                    "type": "done",
                    "reply": res,
                    "memory": load_all_memory(),
                    "bridge": bridge_manager.get_status(),
                })
            except Exception as e:
                loop.call_soon_threadsafe(token_q.put_nowait, {
                    "type": "done",
                    "reply": f"⚠️ এরর: {e}",
                    "memory": load_all_memory(),
                    "bridge": bridge_manager.get_status(),
                })

        asyncio.get_running_loop().run_in_executor(None, worker)

        while True:
            item = await token_q.get()
            yield json.dumps(item, ensure_ascii=False) + "\n"
            if item.get("type") == "done":
                break

    return StreamingResponse(stream_gen(), media_type="application/x-ndjson")


# --- WebSocket Local Device Bridge Endpoint ---

@app.websocket("/ws/bridge")
async def ws_bridge(websocket: WebSocket):
    if BRIDGE_SECRET:
        auth = websocket.headers.get("authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else websocket.query_params.get("token", "")
        if token != BRIDGE_SECRET:
            await websocket.close(code=4401)
            return

    await websocket.accept()
    device_id = None
    try:
        reg_raw = await websocket.receive_text()
        reg = json.loads(reg_raw)
        if reg.get("type") != "register":
            await websocket.close(code=4400)
            return
        device_id = reg.get("device_id") or f"device-{int(time.time())}"
        bridge_manager.register(device_id, websocket, reg)

        while True:
            raw = await websocket.receive_text()
            data = json.loads(raw)
            if data.get("type") == "tool_result":
                bridge_manager.resolve_response(data.get("request_id"), data.get("result"))
    except WebSocketDisconnect:
        pass
    except Exception as e:
        print(f"Bridge WS error: {e}")
    finally:
        if device_id:
            bridge_manager.unregister(device_id)
