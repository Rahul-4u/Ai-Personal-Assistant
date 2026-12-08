import base64
import json
import os
import platform
import re
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime, timedelta
from typing import Optional

import requests
from google import genai
from google.genai import types

from core.agents import MultiAgentOrchestrator
from core.bridge_manager import bridge_manager
from core.browser_tools import (
    browser_click,
    browser_inspect,
    browser_open,
    browser_tabs,
    browser_type,
)
from core.config import (
    BROWSER_PROFILE_DIR,
    CREATED_SITES_DIR,
    ELEMENTOR_TEMPLATES_DIR,
    GEMINI_API_KEY,
    LATEST_IMAGE_PATH,
    PRIMARY_MODEL,
    PRIMARY_PROVIDER,
    REMINDERS_FILE,
)
from core.file_tools import (
    delete_file,
    move_file,
    patch_file,
    read_document,
    read_file,
    restore_checkpoint,
    scan_project_tree,
    search_in_files,
    write_file,
)
from core.memory import delete_memory, get_memory, load_all_memory, save_memory, search_memory
from core.terminal_tools import run_dev_command, run_tests
from live_bus import emit_event
from wordpress.tools import (
    wp_connect_and_discover,
    wp_execute_ability,
    wp_list_abilities,
    wp_list_sites,
    wp_rest_request,
    wp_select_default_site,
    wp_verify_page_in_browser,
)

# Safe import of Windows-only os_tools so Cloud/Linux deployment never crashes on boot
try:
    if platform.system().lower() == "windows":
        from os_tools import (
            APP_MAP,
            control_media as _local_control_media,
            control_volume as _local_control_volume,
            focus_window as _local_focus_window,
            list_open_windows as _local_list_open_windows,
            make_whatsapp_call as _local_make_whatsapp_call,
            open_pc_app as _local_open_pc_app,
            pc_hotkey as _local_pc_hotkey,
            pc_keyboard_type as _local_pc_keyboard_type,
            pc_mouse_click as _local_pc_mouse_click,
            pc_quick_action as _local_pc_quick_action,
            play_youtube as _local_play_youtube,
            send_whatsapp_message as _local_send_whatsapp_message,
            show_pc_alert as _local_show_pc_alert,
            take_pc_screenshot as _local_take_pc_screenshot,
        )
    else:
        raise ImportError("Non-Windows host")
except Exception:
    APP_MAP = {
        "chrome": "chrome",
        "ক্রোম": "chrome",
        "edge": "edge",
        "vscode": "vscode",
        "vs code": "vscode",
        "notepad": "notepad",
        "নোটপ্যাড": "notepad",
        "calculator": "calculator",
        "ক্যালকুলেটর": "calculator",
        "explorer": "explorer",
        "file explorer": "explorer",
        "cmd": "cmd",
        "terminal": "terminal",
        "whatsapp": "whatsapp",
        "হোয়াটসঅ্যাপ": "whatsapp",
        "হোয়াটসঅ্যাপ": "whatsapp",
        "spotify": "spotify",
        "স্পটিফাই": "spotify",
        "settings": "settings",
    }
    _local_open_pc_app = None
    _local_send_whatsapp_message = None
    _local_make_whatsapp_call = None
    _local_play_youtube = None
    _local_control_volume = None
    _local_control_media = None
    _local_show_pc_alert = None
    _local_take_pc_screenshot = None
    _local_list_open_windows = None
    _local_focus_window = None
    _local_pc_mouse_click = None
    _local_pc_keyboard_type = None
    _local_pc_hotkey = None
    _local_pc_quick_action = None

try:
    from voice_engine import speak
except Exception:
    def speak(text: str, voice: str = None, blocking: bool = False):
        pass

client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None


def update_task_plan(tasks_json: str) -> str:
    """বড় কাজের শুরুতে ও প্রতিটি ধাপ শেষে Live Workspace-এ Checklist দেখায়।"""
    try:
        tasks = json.loads(tasks_json)
        lines = []
        for t in tasks:
            status = t.get("status", "pending")
            icon = "✅" if status == "done" else ("⏳" if status == "running" else "⬜")
            lines.append(f"{icon} {t.get('step', '')}")
        emit_event("tool", "📋 লাইভ প্ল্যান:<br>" + "<br>".join(lines))
        return "Checklist আপডেট হয়েছে।"
    except Exception as e:
        return f"Checklist এরর: {e}"


def _parse_delay_seconds(time_spec: str) -> tuple[float, str]:
    """Parses '1:10pm', '13:10', '5m', or '5' into (delay_seconds, human_label)."""
    raw = (time_spec or "").strip()
    now = datetime.now()

    m_clock = re.match(r"^(\d{1,2}):(\d{2})\s*(am|pm)?$", raw, re.I)
    if m_clock:
        hour = int(m_clock.group(1))
        minute = int(m_clock.group(2))
        ampm = (m_clock.group(3) or "").lower()
        if ampm == "pm" and hour < 12:
            hour += 12
        elif ampm == "am" and hour == 12:
            hour = 0
        target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if target <= now:
            target += timedelta(days=1)
        delay = max(1.0, (target - now).total_seconds())
        return delay, target.strftime("%I:%M %p")

    m_num = re.search(r"(\d+(?:\.\d+)?)", raw)
    mins = max(0.05, float(m_num.group(1))) if m_num else 1.0
    target = now + timedelta(seconds=mins * 60)
    return mins * 60, target.strftime("%I:%M %p")


def schedule_task(run_at_or_minutes: str, task_command: str) -> str:
    """নির্দিষ্ট সময়ে (যেমন '1:10pm', '13:10', অথবা '5 minutes') স্বয়ংক্রিয়ভাবে কোনো কাজ (task_command) চালায়।"""
    delay_sec, target_label = _parse_delay_seconds(run_at_or_minutes)
    cmd = task_command.strip()
    if not cmd:
        return "⚠️ নির্ধারিত সময়ে কী কাজ করতে হবে তা বলুন।"

    emit_event("tool", f"⏰ কাজ শিডিউল হয়েছে ({target_label}): {cmd}")

    try:
        items = []
        if os.path.exists(REMINDERS_FILE):
            with open(REMINDERS_FILE, "r", encoding="utf-8") as f:
                items = json.load(f) or []
        items.append({"task": cmd, "run_at": target_label, "due_at": time.time() + delay_sec})
        with open(REMINDERS_FILE, "w", encoding="utf-8") as f:
            json.dump(items[-50:], f, ensure_ascii=False, indent=2)
    except Exception:
        pass

    def _execute_scheduled():
        emit_event("thinking", f"⏰ সময় হয়েছে ({target_label})! কাজ চলছে: {cmd}")
        result = fast_local_router(cmd)
        if not result:
            try:
                result = orchestrator.run_conversation_turn(
                    conversation_id="scheduled",
                    user_message=cmd,
                    bridge_mode=bridge_manager.get_status()["mode"],
                )
            except Exception as e:
                result = f"⚠️ শিডিউলড কাজ এরর: {e}"
        final_msg = f"⏰ [{target_label}] {result or cmd}"
        emit_event("reminder", final_msg)
        emit_event("success", final_msg)
        speak(result or f"কাজ সম্পন্ন: {cmd}")

    timer = threading.Timer(delay_sec, _execute_scheduled)
    timer.daemon = True
    timer.start()
    return f"✅ ঠিক {target_label}-এ '{cmd}' কাজটি অটোমেটিক করে দেব।"


def set_voice_reminder(minutes: float, reminder_text: str) -> str:
    """নির্দিষ্ট সময় (মিনিট) পর রিমাইন্ডার সেট করে ও সব কানেক্টেড ডিভাইসে লাইভ অ্যালার্ট পাঠায়।"""
    mins = max(0.05, float(minutes))
    due_at = time.time() + mins * 60
    emit_event("tool", f"⏰ রিমাইন্ডার সেট হয়েছে ({mins} মিনিট পর): {reminder_text}")

    def _alert():
        msg = f"⏰ রিমাইন্ডার! {reminder_text}"
        emit_event("reminder", msg)
        emit_event("success", msg)
        speak(f"রিমাইন্ডার! {reminder_text}")

    timer = threading.Timer(max(1.0, mins * 60), _alert)
    timer.daemon = True
    timer.start()
    return f"✅ {mins} মিনিট পর আপনাকে '{reminder_text}' মনে করিয়ে দেব।"


def web_search_and_read(query_or_url: str) -> str:
    """যেকোনো ওয়েবসাইট পড়ে বা লাইভ ওয়েব সার্চ করে সংক্ষিপ্ত তথ্য আনে।"""
    q = query_or_url.strip()
    if not q:
        return "⚠️ কী খুঁজতে হবে বা কোন URL পড়তে হবে তা লিখুন।"

    if q.startswith(("http://", "https://")) or ("." in q and " " not in q):
        url = q if q.startswith(("http://", "https://")) else "https://" + q
        emit_event("tool", f"🌐 ওয়েবপেজ পড়া হচ্ছে: {url}")
        try:
            r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
            text = re.sub(r"<script[\s\S]*?</script>", " ", r.text, flags=re.I)
            text = re.sub(r"<style[\s\S]*?</style>", " ", text, flags=re.I)
            text = re.sub(r"<[^>]+>", " ", text)
            text = re.sub(r"\s+", " ", text).strip()
            return text[:4000] or "পেজটি খালি।"
        except Exception as e:
            return f"❌ ওয়েবপেজ পড়তে সমস্যা: {e}"

    emit_event("tool", f"🔎 ওয়েব সার্চ হচ্ছে: {q}")
    try:
        res = requests.get(
            "https://html.duckduckgo.com/html/",
            params={"q": q},
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=12,
        )
        snippets = re.findall(r'class="result__snippet"[^>]*>([\s\S]*?)</a>', res.text)
        titles = re.findall(r'class="result__a"[^>]*>([\s\S]*?)</a>', res.text)
        results = []
        for t, s in zip(titles[:5], snippets[:5]):
            clean_t = re.sub(r"<[^>]+>", "", t).strip()
            clean_s = re.sub(r"<[^>]+>", "", s).strip()
            results.append(f"• {clean_t}: {clean_s}")
        return "\n".join(results) if results else "কোনো ফলাফল পাওয়া যায়নি।"
    except Exception as e:
        return f"❌ সার্চ এরর: {e}"


def _publish_wp_api(page_title: str, html_css: str, status: str = "publish") -> Optional[str]:
    mem = load_all_memory()
    wp_url = os.getenv("WP_URL") or mem.get("wp_url")
    wp_user = os.getenv("WP_USER") or mem.get("wp_user")
    wp_pass = os.getenv("WP_APP_PASS") or mem.get("wp_app_pass")

    if not (wp_url and wp_user and wp_pass):
        return None

    emit_event("tool", f"⚡ WordPress API দিয়ে সরাসরি লাইভ হচ্ছে: {page_title}")
    api_url = wp_url.rstrip("/") + "/wp-json/wp/v2/pages"
    token = base64.b64encode(f"{wp_user}:{wp_pass}".encode()).decode()
    headers = {"Authorization": f"Basic {token}", "Content-Type": "application/json"}
    payload = {
        "title": page_title,
        "content": f"<!-- wp:html -->\n{html_css}\n<!-- /wp:html -->",
        "status": status,
    }
    try:
        res = requests.post(api_url, headers=headers, json=payload, timeout=25)
        if res.status_code in (200, 201):
            link = res.json().get("link")
            emit_event("success", f"✅ লাইভ পাবলিশ সম্পন্ন: {link}")
            return f"✅ '{page_title}' সরাসরি আপনার WordPress সাইটে পাবলিশ হয়েছে!\n🔗 লাইভ লিংক: {link}"
        return f"❌ WordPress API এরর ({res.status_code}): {res.text[:250]}"
    except Exception as e:
        return f"❌ WordPress কানেকশন এরর: {e}"


def clone_or_build_design_fast(
    page_title: str,
    design_instruction: str,
    ref_url: str = "",
    use_uploaded_image: bool = False,
    publish_to_wordpress: bool = True,
) -> str:
    if not client:
        return "⚠️ GEMINI_API_KEY সেট করা নেই।"
    emit_event("tool", f"⚡ ফাস্ট ডিজাইন ইঞ্জিন চালু হয়েছে: {page_title}")

    ref_code = ""
    if ref_url:
        if not ref_url.startswith(("http://", "https://")):
            ref_url = "https://" + ref_url
        try:
            emit_event("info", f"🌐 রেফারেন্স সাইট স্ক্যান হচ্ছে: {ref_url}")
            r = requests.get(ref_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
            ref_code = r.text[:20000]
        except Exception as e:
            emit_event("info", f"⚠️ URL সরাসরি পড়া যায়নি: {e}")

    ref_block = f"রেফারেন্স কোড:\n{ref_code}" if ref_code else ""
    prompt = f"""
    তুমি একজন ওয়ার্ল্ড-ক্লাস UI/UX ও ফ্রন্টএন্ড ডেভেলপার।
    কাজ: নিচের রেফারেন্স (ছবি/কোড/নির্দেশ) অনুযায়ী ১০০% হুবহু, পিক্সেল-পারফেক্ট ও রেসপনসিভ HTML + CSS তৈরি করো।
    পেজের নাম: {page_title}
    ইউজারের নির্দেশ: {design_instruction}

    কড়া নিয়ম:
    ১. সম্পূর্ণ self-contained কোড দেবে (`<div class="ai-design-root">` + `<style>`), যাতে WordPress-এর থিমের সাথে কনফ্লিক্ট না হয়।
    ২. প্রিমিয়াম ফন্ট, স্পেসিং, শ্যাডো, হোভার ইফেক্ট ও মোবাইল রেসপনসিভ মিডিয়া কোয়েরি থাকবে।
    ৩. কোনো বাড়তি কথা বা ব্যাখ্যা দেবে না—শুধু সরাসরি HTML/CSS কোড দেবে।
    {ref_block}
    """

    contents = [prompt]
    if use_uploaded_image and os.path.exists(LATEST_IMAGE_PATH):
        with open(LATEST_IMAGE_PATH, "rb") as f:
            contents.append(types.Part.from_bytes(data=f.read(), mime_type="image/png"))

    emit_event("thinking", "🎨 পিক্সেল-পারফেক্ট ডিজাইন তৈরি হচ্ছে...")
    res = client.models.generate_content(
        model=PRIMARY_MODEL,
        contents=contents,
        config=types.GenerateContentConfig(temperature=0.15),
    )

    code = (res.text or "").strip()
    if code.startswith("```"):
        code = code.split("\n", 1)[1]
    if code.endswith("```"):
        code = code.rsplit("```", 1)[0]
    code = code.strip()

    os.makedirs(CREATED_SITES_DIR, exist_ok=True)
    safe_name = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in page_title)
    local_path = os.path.abspath(os.path.join(CREATED_SITES_DIR, f"{safe_name}.html"))
    with open(local_path, "w", encoding="utf-8") as f:
        f.write(code)

    if publish_to_wordpress:
        wp_result = _publish_wp_api(page_title, code, status="publish")
        if wp_result:
            return f"{wp_result}\n📁 লোকাল ব্যাকআপ: {local_path}"

    if platform.system().lower() == "windows":
        try:
            webbrowser.open(f"file:///{local_path}")
        except Exception:
            pass
    emit_event("success", f"✅ ডিজাইন তৈরি হয়েছে: {safe_name}")
    return f"🚀 ডিজাইন তৈরি হয়েছে!\n📁 লোকেশন: {local_path}"


def save_elementor_json_template(template_name: str, elementor_json_str: str) -> str:
    emit_event("tool", f"🎨 Elementor Native JSON তৈরি হচ্ছে: {template_name}")
    try:
        parsed = json.loads(elementor_json_str)
        os.makedirs(ELEMENTOR_TEMPLATES_DIR, exist_ok=True)
        safe_name = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in template_name)
        filepath = os.path.abspath(os.path.join(ELEMENTOR_TEMPLATES_DIR, f"{safe_name}.json"))
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(parsed, f, ensure_ascii=False, indent=2)
        emit_event("success", f"✅ Elementor JSON রেডি: {filepath}")
        return f"✅ Elementor JSON সেভ হয়েছে: {filepath}"
    except Exception as e:
        return f"❌ JSON এরর: {e}"


def analyze_reference_or_client_site(url: str) -> str:
    return browser_open(url, tab_id="inspector")


def autonomous_wordpress_or_cms_worker(start_url: str, goal: str) -> str:
    emit_event("tool", f"🖱️ ব্রাউজার অটোমেশন চালু হচ্ছে: {start_url}")
    final_result = None
    logs = []
    try:
        proc = subprocess.Popen(
            [sys.executable, "browser_agent.py", start_url, goal],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        for line in proc.stdout:
            line = line.strip()
            if line.startswith("LIVE_EVENT:"):
                data = json.loads(line[len("LIVE_EVENT:"):])
                emit_event(data.get("type", "browser"), data.get("message", ""), data.get("image"))
            elif line.startswith("FINAL_RESULT:"):
                data = json.loads(line[len("FINAL_RESULT:"):])
                final_result = data.get("summary")
            elif line:
                logs.append(line)
        proc.wait()
        return final_result or ("⚠️ ব্রাউজার প্রসেস শেষ:\n" + "\n".join(logs[-8:]))
    except Exception as e:
        return f"❌ ব্রাউজার এরর: {e}"


# --- Bridge-Routed Local Device Tools ---

def open_pc_app(app_name: str) -> str:
    """উইন্ডোজের যেকোনো অ্যাপ (Chrome, VS Code, Notepad, WhatsApp, Spotify ইত্যাদি) ওপেন করে।"""
    return bridge_manager.execute_device_tool("open_pc_app", {"app_name": app_name}, _local_open_pc_app)


def send_whatsapp_message(contact: str, message: str) -> str:
    """সঠিক নাম খুঁজে নিয়ে Windows WhatsApp Desktop অ্যাপ দিয়ে মেসেজ পাঠায়।"""
    return bridge_manager.execute_device_tool(
        "send_whatsapp_message",
        {"contact": contact, "message": message},
        _local_send_whatsapp_message,
    )


def make_whatsapp_call(contact: str, call_type: str = "voice") -> str:
    """সঠিক নাম খুঁজে নিয়ে Windows WhatsApp Desktop অ্যাপ দিয়ে ভয়েস বা ভিডিও কল করে।"""
    return bridge_manager.execute_device_tool(
        "make_whatsapp_call",
        {"contact": contact, "call_type": call_type},
        _local_make_whatsapp_call,
    )


def play_youtube(search_query: str) -> str:
    """YouTube-এ নির্দিষ্ট কোনো গান, টিউটোরিয়াল বা ভিডিও সার্চ করে সরাসরি প্রথম ভিডিওটি প্লে করে।"""
    return bridge_manager.execute_device_tool("play_youtube", {"search_query": search_query}, _local_play_youtube)


def control_volume(action: str, steps: int = 5) -> str:
    """পিসির ভলিউম কন্ট্রোল করে। action হতে পারে: 'up', 'down', বা 'mute'."""
    return bridge_manager.execute_device_tool(
        "control_volume",
        {"action": action, "steps": steps},
        _local_control_volume,
    )


def control_media(action: str = "playpause") -> str:
    """চলমান গান বা ভিডিও Play, Pause, Next, বা Previous করে।"""
    return bridge_manager.execute_device_tool(
        "control_media",
        {"action": action},
        _local_control_media,
    )


def take_pc_screenshot(filename: str = "") -> str:
    """পুরো পিসির বর্তমান স্ক্রিনের স্ক্রিনশট নিয়ে সেভ করে এবং HUD-এ পাঠায়।"""
    return bridge_manager.execute_device_tool("take_pc_screenshot", {"filename": filename}, _local_take_pc_screenshot)


def see_pc_screen(question: str = "What is currently visible on the PC screen? Describe open apps, VS Code files, errors, or buttons.") -> str:
    """পিসির বর্তমান স্ক্রিন (যেমন VS Code, ব্রাউজার বা যেকোনো অ্যাপ) দেখে বিস্তারিত পড়ে দেয়।"""
    if not client:
        return "⚠️ GEMINI_API_KEY সেট করা নেই।"
    shot_res = take_pc_screenshot("jarvis_vision.png")
    shot_path = os.path.abspath(os.path.join("screenshots", "jarvis_vision.png"))
    if not os.path.exists(shot_path):
        return f"⚠️ স্ক্রিনশট পাওয়া যায়নি ({shot_res})।"
    try:
        with open(shot_path, "rb") as f:
            img_bytes = f.read()
        emit_event("thinking", "👁️ Jarvis পিসির স্ক্রিন দেখে বিশ্লেষণ করছে...")
        res = client.models.generate_content(
            model=PRIMARY_MODEL,
            contents=[question, types.Part.from_bytes(data=img_bytes, mime_type="image/png")],
            config=types.GenerateContentConfig(temperature=0.1),
        )
        return res.text or "স্ক্রিন বিশ্লেষণ সম্পন্ন।"
    except Exception as e:
        return f"❌ স্ক্রিন ভিশন এরর: {e}"


def list_open_windows() -> str:
    """বর্তমানে পিসিতে খোলা থাকা সব অ্যাপ/উইন্ডোর (যেমন VS Code, Chrome) তালিকা দেয়।"""
    return bridge_manager.execute_device_tool("list_open_windows", {}, _local_list_open_windows)


def focus_window(title_query: str) -> str:
    """নাম দিয়ে নির্দিষ্ট কোনো খোলা অ্যাপ (যেমন 'Visual Studio Code', 'Chrome') সামনে নিয়ে আসে।"""
    return bridge_manager.execute_device_tool("focus_window", {"title_query": title_query}, _local_focus_window)


def pc_mouse_click(x: int, y: int, clicks: int = 1) -> str:
    """পিসি স্ক্রিনের নির্দিষ্ট (x, y) পজিশনে মাউস ক্লিক করে।"""
    return bridge_manager.execute_device_tool("pc_mouse_click", {"x": x, "y": y, "clicks": clicks}, _local_pc_mouse_click)


def pc_keyboard_type(text: str, press_enter: bool = False) -> str:
    """ফোকাস থাকা পিসি অ্যাপে (যেমন VS Code, Notepad) টেক্সট টাইপ করে।"""
    return bridge_manager.execute_device_tool("pc_keyboard_type", {"text": text, "press_enter": press_enter}, _local_pc_keyboard_type)


def pc_hotkey(keys: str) -> str:
    """পিসিতে কিবোর্ড শর্টকাট চালায় (যেমন 'ctrl+s', 'ctrl+shift+p', 'alt+tab')।"""
    return bridge_manager.execute_device_tool("pc_hotkey", {"keys": keys}, _local_pc_hotkey)


def pc_quick_action(action: str) -> str:
    """পিসির কুইক কন্ট্রোল: 'lock', 'desktop', 'sleep', 'shutdown', 'restart'।"""
    return bridge_manager.execute_device_tool("pc_quick_action", {"action": action}, _local_pc_quick_action)


def _extract_schedule_prefix(msg: str) -> Optional[tuple[str, str]]:
    """Detects a scheduled time (e.g. '1:30pm e ...', '5 min por ...') and returns (time_spec, remaining_task)."""
    m = msg.strip()
    clk = re.search(r"\b(\d{1,2}:\d{2}\s*(?:am|pm)?)\b", m, re.I)
    if clk:
        time_spec = clk.group(1).strip()
        rem = (m[:clk.start()] + " " + m[clk.end():]).strip()
        rem = re.sub(r"^(?:এ|তে|e|te|at|on|tar|টার|টায়|সময়)\b\s*", "", rem, flags=re.I).strip()
        if rem:
            return time_spec, rem

    rel = re.search(r"(\d+(?:\.\d+)?)\s*(?:min|mins|minute|minutes|মিনিট)\s*(?:por|pore|later|after|পর|পরে)?", m, re.I)
    if rel:
        time_spec = f"{rel.group(1)}m"
        rem = (m[:rel.start()] + " " + m[rel.end():]).strip()
        if rem:
            return time_spec, rem

    return None


def fast_local_router(msg: str) -> Optional[str]:
    m = msg.lower().strip()

    has_negation = bool(re.search(r"\b(na|no|not|dont|don't|korona|koriona|korirona|korbana)\b|না\b", m))
    complex_markers = ("kintu", "কিন্তু", "kivabe", "কিভাবে", "keno", "কেন", "ar ", "and ", "then ", "tarpor", "তারপর", "age ", "আগে ", "?")
    if has_negation or any(c in m for c in complex_markers) or len(m.split()) > 8:
        return None

    sched = _extract_schedule_prefix(msg)
    if sched:
        time_spec, task_cmd = sched
        if not any(r in m for r in ("remind", "রিমাইন্ডার")):
            return schedule_task(time_spec, task_cmd)
        return None

    words = set(re.split(r"[\s,।?!]+", m))

    is_whatsapp = any(k in m for k in ("whatsapp", "হোয়াটসঅ্যাপ", "হোয়াটসঅ্যাপ"))
    is_message = any(k in m for k in ("message", "মেসেজ", "ম্যাসেজ", "send", "পাঠাও", "পাঠিয়ে", "দাও", "বলো"))
    if is_whatsapp and is_message:
        return None

    is_call = any(k in m for k in ("call", "কল", "dial", "ফোন", "phone"))
    if is_call and any(w in m for w in ("দাও", "করো", "করে", "koro", "kore", "kor", "dao", "daw", "call")):
        return None

    if any(k in m for k in ("open", "ওপেন", "খোলো", "চালু")):
        for app_key in APP_MAP:
            if app_key in m:
                return open_pc_app(app_key)

    yt_exact = {"youtube", "ইউটিউব", "ইউটিউবে", "গান", "gan", "gaan", "song", "ভিডিও", "video"}
    play_exact = {"play", "প্লে", "chalao", "চালাও", "শোনাও", "shonao", "open", "ওপেন", "খোলো", "চালু"}

    if ("youtube" in m or "ইউটিউব" in m) or (words & yt_exact and words & play_exact):
        stop_words = {
            "youtube", "ইউটিউব", "ইউটিউবে", "তুমি", "tumi", "একটা", "ekta", "একটি",
            "আমার", "আমাকে", "জন্য", "play", "প্লে", "chalao", "চালাও", "চালিয়ে", "দাও",
            "open", "ওপেন", "খোলো", "করো", "করে", "koro", "kore", "kor", "daw", "dao",
            "শোনাও", "shonao", "on", "in", "a", "the", "please", "প্লিজ", "একটু", "ektu",
            "যে", "je", "ওই", "oi", "এই", "ei", "তা", "টা",
        }
        tokens = [w for w in re.split(r"[\s,।?!]+", m) if w and w not in stop_words]
        query = " ".join(tokens).strip()

        if not query:
            return play_youtube("")
        if query in ("গান", "gan", "gaan", "song", "ভিডিও", "video"):
            return play_youtube("Bangla hit songs")
        return play_youtube(query)

    if len(m.split()) > 6:
        return None

    if any(k in m for k in ("play button", "playpause", "play pause", "pause", "পজ করো", "প্লে বাটন")):
        return control_media("playpause")
    if any(k in m for k in ("next song", "next track", "পরের গান")):
        return control_media("next")
    if any(k in m for k in ("previous song", "prev track", "আগের গান")):
        return control_media("prev")
    if any(k in m for k in ("volume up", "ভলিউম বাড়া", "সাউন্ড বাড়া")):
        return control_volume("up")
    if any(k in m for k in ("volume down", "ভলিউম কমা", "সাউন্ড কমা")):
        return control_volume("down")
    if any(k in m for k in ("mute", "মিউট")):
        return control_volume("mute")
    if any(k in m for k in ("screenshot", "স্ক্রিনশট")):
        return take_pc_screenshot()
    if any(k in m for k in ("lock pc", "lock screen", "lock hoye", "lock kore", "পিসি লক", "স্ক্রিন লক", "লক হও", "লক হয়ে", "লক করে")):
        return pc_quick_action("lock")
    if any(k in m for k in ("sleep mode", "sleep e", "sellp", "স্লিপ মোড", "স্লিপে যাও", "ঘুমাও")):
        return pc_quick_action("sleep")
    if any(k in m for k in ("shutdown", "shut down", "pc off", "turn off", "off hoye", "পিসি বন্ধ", "পিসি অফ", "শাট ডাউন", "শাটডাউন", "বন্ধ হয়ে", "অফ হয়ে")):
        return pc_quick_action("shutdown")
    if any(k in m for k in ("restart", "রিস্টার্ট")):
        return pc_quick_action("restart")
    if any(k in m for k in ("show desktop", "ডেস্কটপ দেখাও")):
        return pc_quick_action("desktop")
    return None


ALL_TOOLS = [
    update_task_plan,
    save_memory,
    get_memory,
    delete_memory,
    search_memory,
    schedule_task,
    set_voice_reminder,
    web_search_and_read,
    scan_project_tree,
    search_in_files,
    read_file,
    patch_file,
    write_file,
    delete_file,
    move_file,
    restore_checkpoint,
    read_document,
    run_dev_command,
    run_tests,
    browser_open,
    browser_click,
    browser_type,
    browser_inspect,
    browser_tabs,
    clone_or_build_design_fast,
    save_elementor_json_template,
    analyze_reference_or_client_site,
    autonomous_wordpress_or_cms_worker,
    wp_list_sites,
    wp_select_default_site,
    wp_connect_and_discover,
    wp_list_abilities,
    wp_execute_ability,
    wp_rest_request,
    wp_verify_page_in_browser,
    open_pc_app,
    send_whatsapp_message,
    make_whatsapp_call,
    play_youtube,
    control_volume,
    control_media,
    take_pc_screenshot,
    see_pc_screen,
    list_open_windows,
    focus_window,
    pc_mouse_click,
    pc_keyboard_type,
    pc_hotkey,
    pc_quick_action,
]

orchestrator = MultiAgentOrchestrator(ALL_TOOLS)


def create_agent_chat():
    """Preserved for backward compatibility; returns orchestrator."""
    return orchestrator
