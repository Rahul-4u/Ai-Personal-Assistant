import os
import re
import json
import time
import ctypes
from ctypes import wintypes
import difflib
import requests
import urllib.parse
import subprocess
import webbrowser
import threading
import pyautogui
from live_bus import emit_event
from voice_engine import speak

APP_MAP = {
    "chrome": "start chrome",
    "ক্রোম": "start chrome",
    "edge": "start msedge",
    "vscode": "code",
    "vs code": "code",
    "notepad": "notepad",
    "নোটপ্যাড": "notepad",
    "calculator": "calc",
    "ক্যালকুলেটর": "calc",
    "explorer": "explorer",
    "file explorer": "explorer",
    "cmd": "start cmd",
    "terminal": "start wt",
    "whatsapp": "start whatsapp:",
    "হোয়াটসঅ্যাপ": "start whatsapp:",
    "হোয়াটসঅ্যাপ": "start whatsapp:",
    "spotify": "start spotify:",
    "স্পটিফাই": "start spotify:",
    "settings": "start ms-settings:",
}


def _copy_to_clipboard(text: str):
    """বাংলা ও ইংরেজি টেক্সট নিরাপদে Windows Clipboard-এ কপি করে।"""
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE

    user32.OpenClipboard(0)
    try:
        user32.EmptyClipboard()
        data = text.encode("utf-16-le") + b"\x00\x00"
        h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        ptr = kernel32.GlobalLock(h_mem)
        ctypes.memmove(ptr, data, len(data))
        kernel32.GlobalUnlock(h_mem)
        user32.SetClipboardData(CF_UNICODETEXT, h_mem)
    finally:
        user32.CloseClipboard()


def _load_known_contacts() -> list[str]:
    """contacts.json বা memory.json থেকে সেভ করা সব নাম ও নম্বর সংগ্রহ করে।"""
    names: list[str] = []

    for fname in ("contacts.json", "memory.json"):
        if os.path.exists(fname):
            try:
                with open(fname, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    for k, v in data.items():
                        if isinstance(v, str) and v.strip():
                            if any(tag in k.lower() for tag in ("name", "contact", "phone", "whatsapp", "friend", "client")):
                                names.append(v.strip())
                            elif len(v.strip()) <= 40:
                                names.append(v.strip())
                elif isinstance(data, list):
                    for item in data:
                        if isinstance(item, str) and item.strip():
                            names.append(item.strip())
                        elif isinstance(item, dict) and item.get("name"):
                            names.append(str(item["name"]).strip())
            except Exception:
                pass

    seen = set()
    unique = []
    for n in names:
        low = n.lower()
        if low not in seen:
            seen.add(low)
            unique.append(n)
    return unique


def _resolve_contact_name(spoken_name: str) -> str:
    """মুখে বলা নাম বা অস্পষ্ট উচ্চারণ থেকে সবচেয়ে সঠিক নাম/নম্বর খুঁজে বের করে।"""
    raw = spoken_name.strip()
    if not raw:
        return ""

    digits = re.sub(r"[\s\-+()]", "", raw)
    if digits.isdigit() and len(digits) >= 10:
        if digits.startswith("01") and len(digits) == 11:
            return "88" + digits
        return digits

    known = _load_known_contacts()
    if not known:
        return raw

    low_raw = raw.lower()

    for k in known:
        if low_raw == k.lower() or low_raw in k.lower() or k.lower() in low_raw:
            return k

    matches = difflib.get_close_matches(raw, known, n=1, cutoff=0.45)
    if matches:
        return matches[0]

    low_matches = difflib.get_close_matches(low_raw, [k.lower() for k in known], n=1, cutoff=0.45)
    if low_matches:
        for k in known:
            if k.lower() == low_matches[0]:
                return k

    return raw


def open_pc_app(app_name: str) -> str:
    """উইন্ডোজের যেকোনো অ্যাপ বা সফটওয়্যার (Chrome, VS Code, Notepad, WhatsApp, Spotify ইত্যাদি) ওপেন করে।"""
    key = app_name.strip().lower()
    emit_event("tool", f"💻 অ্যাপ ওপেন হচ্ছে: {app_name}")
    cmd = APP_MAP.get(key)
    try:
        if cmd:
            subprocess.Popen(cmd, shell=True)
        else:
            subprocess.Popen(f'start "" "{app_name}"', shell=True)
        return f"✅ '{app_name}' ওপেন করা হয়েছে।"
    except Exception as e:
        return f"❌ '{app_name}' ওপেন করা যায়নি: {e}"


def send_whatsapp_message(contact: str, message: str) -> str:
    """সঠিক নাম খুঁজে নিয়ে Windows WhatsApp Desktop অ্যাপ দিয়ে মেসেজ পাঠায়।"""
    resolved_target = _resolve_contact_name(contact)
    msg = message.strip()
    if not resolved_target or not msg:
        return "⚠️ কার কাছে এবং কী মেসেজ পাঠাতে হবে তা বলুন।"

    emit_event("tool", f"💬 সঠিক নাম খুঁজে মেসেজ পাঠানো হচ্ছে → {resolved_target}")
    digits = re.sub(r"[\s\-+()]", "", resolved_target)

    try:
        if digits.isdigit() and len(digits) >= 10:
            url = f"whatsapp://send?phone={digits}&text={urllib.parse.quote(msg)}"
            subprocess.Popen(f'start "" "{url}"', shell=True)
            time.sleep(3.0)
            pyautogui.press("enter")
            emit_event("success", f"✅ WhatsApp মেসেজ পাঠানো হয়েছে: {resolved_target}")
            return f"✅ {resolved_target} নম্বরে WhatsApp মেসেজ পাঠানো হয়েছে।"

        subprocess.Popen("start whatsapp:", shell=True)
        time.sleep(2.5)
        pyautogui.hotkey("ctrl", "f")
        time.sleep(0.5)
        pyautogui.hotkey("ctrl", "a")
        pyautogui.press("backspace")
        _copy_to_clipboard(resolved_target)
        pyautogui.hotkey("ctrl", "v")
        time.sleep(1.5)
        pyautogui.press("down")
        time.sleep(0.3)
        pyautogui.press("enter")
        time.sleep(0.8)
        _copy_to_clipboard(msg)
        pyautogui.hotkey("ctrl", "v")
        time.sleep(0.4)
        pyautogui.press("enter")

        emit_event("success", f"✅ WhatsApp মেসেজ পাঠানো হয়েছে: {resolved_target}")
        return f"✅ {resolved_target}-কে WhatsApp-এ মেসেজ পাঠানো হয়েছে।"
    except Exception as e:
        return f"❌ WhatsApp মেসেজ পাঠাতে সমস্যা হয়েছে: {e}"


def _click_whatsapp_call_button(is_video: bool = False):
    """WhatsApp Desktop-এ চ্যাট খোলার পর ভয়েস বা ভিডিও কল আইকনে নিরাপদে ক্লিক করে।"""
    screen_w, screen_h = pyautogui.size()

    if is_video:
        candidate_spots = [
            (int(screen_w * 0.905), int(screen_h * 0.115)),
            (int(screen_w * 0.895), int(screen_h * 0.105)),
            (int(screen_w * 0.910), int(screen_h * 0.130)),
            (int(screen_w * 0.885), int(screen_h * 0.120)),
        ]
    else:
        candidate_spots = [
            (int(screen_w * 0.935), int(screen_h * 0.115)),
            (int(screen_w * 0.925), int(screen_h * 0.105)),
            (int(screen_w * 0.940), int(screen_h * 0.130)),
            (int(screen_w * 0.915), int(screen_h * 0.120)),
        ]

    x0, y0 = candidate_spots[0]
    pyautogui.moveTo(x0, y0, duration=0.2)
    pyautogui.click(x0, y0)
    time.sleep(1.0)

    for x, y in candidate_spots[1:]:
        pyautogui.moveTo(x, y, duration=0.15)
        pyautogui.click(x, y)
        time.sleep(0.5)


def make_whatsapp_call(contact: str, call_type: str = "voice") -> str:
    """সঠিক নাম খুঁজে নিয়ে Windows WhatsApp Desktop অ্যাপ দিয়ে ভয়েস বা ভিডিও কল করে।"""
    resolved_target = _resolve_contact_name(contact)
    if not resolved_target:
        return "⚠️ কাকে কল করতে হবে তার নাম বা নম্বর বলুন।"

    emit_event("tool", f"📞 সঠিক নাম খুঁজে কল করা হচ্ছে → {resolved_target}")
    digits = re.sub(r"[\s\-+()]", "", resolved_target)

    try:
        subprocess.Popen("start whatsapp:", shell=True)
        time.sleep(3.0)

        pyautogui.hotkey("alt", "space")
        time.sleep(0.2)
        pyautogui.press("x")
        time.sleep(0.5)

        pyautogui.hotkey("ctrl", "f")
        time.sleep(0.6)
        pyautogui.hotkey("ctrl", "a")
        pyautogui.press("backspace")
        _copy_to_clipboard(digits if (digits.isdigit() and len(digits) >= 10) else resolved_target)
        pyautogui.hotkey("ctrl", "v")
        time.sleep(1.8)

        pyautogui.press("down")
        time.sleep(0.3)
        pyautogui.press("enter")
        time.sleep(1.5)

        is_video = "video" in call_type.lower() or "ভিডিও" in call_type.lower()
        _click_whatsapp_call_button(is_video=is_video)

        emit_event("success", f"📞 {resolved_target}-কে কল শুরু হয়েছে")
        return f"✅ {resolved_target}-কে WhatsApp-এ কল করা হচ্ছে।"
    except Exception as e:
        return f"❌ কল করতে সমস্যা হয়েছে: {e}"


def play_youtube(search_query: str) -> str:
    """YouTube-এ নির্দিষ্ট কোনো গান, টিউটোরিয়াল বা ভিডিও সার্চ করে সরাসরি প্রথম ভিডিওটি প্লে করে।"""
    q = search_query.strip()
    if not q:
        emit_event("tool", "▶️ YouTube ওপেন হচ্ছে")
        webbrowser.open("https://www.youtube.com")
        return "✅ YouTube ওপেন করা হয়েছে।"

    emit_event("tool", f"▶️ YouTube-এ প্লে হচ্ছে: {q}")
    search_url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote(q)
    try:
        res = requests.get(search_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=6)
        match = re.search(r'"videoId":"([a-zA-Z0-9_-]{11})"', res.text)
        if match:
            video_id = match.group(1)
            webbrowser.open(f"https://www.youtube.com/watch?v={video_id}")
            return f"✅ YouTube-এ '{q}' প্লে করা হচ্ছে।"
    except Exception as e:
        print(f"YouTube direct play error: {e}")

    webbrowser.open(search_url)
    return f"✅ YouTube-এ '{q}' সার্চ করা হয়েছে।"


def control_volume(action: str, steps: int = 5) -> str:
    """পিসির ভলিউম কন্ট্রোল করে। action হতে পারে: 'up', 'down', বা 'mute'."""
    act = action.strip().lower()
    emit_event("tool", f"🔊 ভলিউম কন্ট্রোল: {act}")
    if act == "mute":
        pyautogui.press("volumemute")
        return "✅ সাউন্ড মিউট/আনমিউট করা হয়েছে।"
    elif act == "up":
        for _ in range(max(1, min(steps, 20))):
            pyautogui.press("volumeup")
        return "✅ ভলিউম বাড়ানো হয়েছে।"
    elif act == "down":
        for _ in range(max(1, min(steps, 20))):
            pyautogui.press("volumedown")
        return "✅ ভলিউম কমানো হয়েছে।"
    return "⚠️ সঠিক অ্যাকশন দিন: up, down, অথবা mute।"


def control_media(action: str = "playpause") -> str:
    """মিডিয়া প্লে/পজ/নেক্সট কন্ট্রোল করে (YouTube, Spotify ইত্যাদি)। action: 'play', 'pause', 'playpause', 'next', 'prev'."""
    act = action.strip().lower()
    emit_event("tool", f"⏯️ মিডিয়া কন্ট্রোল: {act}")
    if act in ("play", "pause", "playpause", "toggle"):
        pyautogui.press("playpause")
        return "✅ প্লে/পজ বাটনে ক্লিক করা হয়েছে।"
    elif act in ("next", "skip"):
        pyautogui.press("nexttrack")
        return "✅ পরের গান/ভিডিও চালানো হচ্ছে।"
    elif act in ("prev", "previous", "back"):
        pyautogui.press("prevtrack")
        return "✅ আগের গান/ভিডিও চালানো হচ্ছে।"
    return "⚠️ সাপোর্টেড অ্যাকশন: play, pause, playpause, next, prev।"


def show_pc_alert(title: str = "JARVIS // Phone Alert", message: str = "আপনার ফোনে কল এসেছে!") -> str:
    """পিসির স্ক্রিনে পপআপ অ্যালার্ট দেখায় এবং ভয়েসে জানিয়ে দেয়।"""
    emit_event("reminder", f"📞 {message}")
    speak(message)

    def _popup():
        try:
            # MB_OK (0x0) | MB_ICONINFORMATION (0x40) | MB_SYSTEMMODAL (0x1000) | MB_SETFOREGROUND (0x10000)
            ctypes.windll.user32.MessageBoxW(0, message, title, 0x00011040)
        except Exception:
            pass

    threading.Thread(target=_popup, daemon=True).start()
    return f"✅ পিসিতে অ্যালার্ট পাঠানো হয়েছে: {message}"


def take_pc_screenshot(filename: str = "") -> str:
    """পুরো পিসির বর্তমান স্ক্রিনের স্ক্রিনশট নিয়ে screenshots ফোল্ডারে সেভ করে।"""
    import base64
    os.makedirs("screenshots", exist_ok=True)
    name = filename.strip() or f"screen_{int(time.time())}.png"
    if not name.endswith(".png"):
        name += ".png"
    path = os.path.abspath(os.path.join("screenshots", name))
    pyautogui.screenshot(path)
    shot_b64 = None
    try:
        with open(path, "rb") as f:
            shot_b64 = base64.b64encode(f.read()).decode("utf-8")
    except Exception:
        pass
    emit_event("success", f"📸 স্ক্রিনশট সেভ হয়েছে: {path}", shot_b64)
    return f"✅ স্ক্রিনশট সেভ হয়েছে: {path}"


def set_voice_reminder(minutes: float, reminder_text: str) -> str:
    """নির্দিষ্ট সময় (মিনিট) পর ব্যাকগ্রাউন্ডে ভয়েস দিয়ে ইউজারকে মনে করিয়ে দেয়।"""
    emit_event("tool", f"⏰ রিমাইন্ডার সেট হয়েছে ({minutes} মিনিট পর): {reminder_text}")

    def _alert():
        msg = f"রিমাইন্ডার! {reminder_text}"
        emit_event("success", f"⏰ {msg}")
        speak(msg)

    timer = threading.Timer(max(1, minutes * 60), _alert)
    timer.daemon = True
    timer.start()
    return f"✅ {minutes} মিনিট পর আপনাকে '{reminder_text}' মনে করিয়ে দেব।"


def pc_quick_action(action: str) -> str:
    """পিসির কুইক কন্ট্রোল: 'lock' (স্ক্রিন লক), 'desktop' (সব উইন্ডো মিনিমাইজ), 'sleep' (স্লিপ মোড), 'shutdown' (পিসি বন্ধ), 'restart' (রিস্টার্ট)।"""
    act = action.strip().lower()
    emit_event("tool", f"⚙️ সিস্টেম অ্যাকশন: {act}")
    if act == "lock":
        subprocess.run("rundll32.exe user32.dll,LockWorkStation", shell=True)
        return "✅ পিসি লক করা হয়েছে।"
    elif act == "desktop":
        pyautogui.hotkey("win", "d")
        return "✅ ডেস্কটপ দেখানো হচ্ছে।"
    elif act == "sleep":
        subprocess.run("rundll32.exe powrprof.dll,SetSuspendState 0,1,0", shell=True)
        return "✅ পিসি স্লিপ মোডে যাচ্ছে।"
    elif act == "shutdown":
        subprocess.Popen("shutdown /s /t 5", shell=True)
        return "✅ ৫ সেকেন্ডের মধ্যে পিসি বন্ধ (Shutdown) হচ্ছে।"
    elif act == "restart":
        subprocess.Popen("shutdown /r /t 5", shell=True)
        return "✅ ৫ সেকেন্ডের মধ্যে পিসি রিস্টার্ট হচ্ছে।"
    return "⚠️ সাপোর্টেড অ্যাকশন: lock, desktop, sleep, shutdown, restart।"