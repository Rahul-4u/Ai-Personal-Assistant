import asyncio
import hashlib
import os
import queue
import re
import struct
import time
from contextlib import asynccontextmanager
from typing import Optional

import edge_tts
from datetime import datetime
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
    VOICE_PROFILE_FILE,
)
from core.memory import delete_memory, load_all_memory, save_memory
from core.tool_router import create_agent_chat, fast_local_router
from live_bus import emit_event, subscribers

try:
    from voice_engine import speak
except Exception:
    def speak(text: str, voice: str = None, blocking: bool = False):
        pass

import json


@asynccontextmanager
async def lifespan(app: FastAPI):
    bridge_manager.set_event_loop(asyncio.get_running_loop())
    yield


app = FastAPI(title="Jarvis Personal AI Agent", lifespan=lifespan)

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


# --- Agent Chat Runner ---

chat = create_agent_chat()


def _run_chat_sync(contents):
    global chat
    if chat is None:
        chat = create_agent_chat()
    if chat is None:
        return "⚠️ GEMINI_API_KEY সেট করা নেই। অনুগ্রহ করে .env ফাইলে GEMINI_API_KEY দিন।"

    now_tag = datetime.now().strftime("%Y-%m-%d %I:%M %p")
    if isinstance(contents, list):
        contents = [f"[Current Local Time: {now_tag}]"] + list(contents)
    else:
        contents = f"[Current Local Time: {now_tag}]\n{contents}"

    for attempt in range(1, 4):
        try:
            response = chat.send_message(contents)
            return response.text or "কাজটি সম্পন্ন হয়েছে।"
        except Exception as e:
            err = str(e)
            if ("503" in err or "UNAVAILABLE" in err or "429" in err) and attempt < 3:
                emit_event("info", f"⏳ সার্ভার ব্যস্ত, ২ সেকেন্ড পর আবার চেষ্টা হচ্ছে ({attempt}/3)...")
                time.sleep(2)
            else:
                return f"⚠️ এরর: {err}"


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


# --- Health & Auth Endpoints ---

@app.get("/api/health")
def api_health():
    return {
        "ok": True,
        "auth_required": bool(JARVIS_ACCESS_TOKEN),
        "bridge": bridge_manager.get_status(),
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
async def api_phone_alert(
    request: Request,
    caller: str = "",
    message: str = "",
):
    """Receives incoming call/notification webhook from phone (e.g. MacroDroid) and alerts the PC."""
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


# --- Memory Endpoints ---

@app.get("/api/memory", dependencies=[Depends(require_auth)])
def api_memory():
    return load_all_memory()


@app.post("/api/memory", dependencies=[Depends(require_auth)])
def api_save_memory(key: str = Form(...), value: str = Form(...)):
    msg = save_memory(key, value)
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


@app.post("/api/voice", dependencies=[Depends(require_auth)])
async def api_voice(
    audio: UploadFile = File(...),
    client_tts: str = Form("0"),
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
        _run_chat_sync,
        [prompt, types.Part.from_bytes(data=audio_bytes, mime_type=mime)],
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
):
    global chat
    msg = message.strip()

    if msg.lower() == "/reset":
        chat = create_agent_chat()
        emit_event("success", "🔄 সেশন রিসেট করা হয়েছে।")
        return {
            "reply": "🔄 নতুন সেশন শুরু হয়েছে। এখন স্বাভাবিকভাবে আপনার কাজের কথা বলুন!",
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
    contents = []

    if image and image.filename:
        img_bytes = await image.read()
        with open(LATEST_IMAGE_PATH, "wb") as f:
            f.write(img_bytes)
        msg_with_ctx = (
            f"{msg}\n\n[সিস্টেম নোট: ইউজার একটি রেফারেন্স ছবি দিয়েছে। ডিজাইন ক্লোন বা তৈরি করতে "
            f"`clone_or_build_design_fast` কল করার সময় অবশ্যই `use_uploaded_image=True` পাস করবে।]"
        )
        contents.append(msg_with_ctx)
        contents.append(types.Part.from_bytes(data=img_bytes, mime_type=image.content_type or "image/png"))
    else:
        contents.append(msg)

    reply = await asyncio.to_thread(_run_chat_sync, contents)
    emit_event("done", "✨ কাজ সম্পন্ন হয়েছে!")
    if client_tts != "1":
        speak(reply)
    return {"reply": reply, "memory": load_all_memory(), "bridge": bridge_manager.get_status()}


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
