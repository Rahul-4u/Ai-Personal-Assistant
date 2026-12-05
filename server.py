import os
import re
import sys
import json
import time
import queue
import base64
import asyncio
import edge_tts
import requests
import subprocess
import webbrowser
from typing import Optional
from dotenv import load_dotenv
from fastapi import FastAPI, Form, File, UploadFile, Request
from fastapi.responses import FileResponse, StreamingResponse, Response
from google import genai
from google.genai import types
from playwright.sync_api import sync_playwright
from live_bus import emit_event, subscribers
from os_tools import (
    APP_MAP,
    open_pc_app,
    send_whatsapp_message,
    play_youtube,
    control_volume,
    take_pc_screenshot,
    set_voice_reminder,
    pc_quick_action,
)
from voice_engine import speak

load_dotenv()
client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))

app = FastAPI()

MEMORY_FILE = "memory.json"
BROWSER_PROFILE_DIR = os.path.abspath("browser_profile")
UPLOAD_DIR = os.path.abspath("temp_uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)
LATEST_IMAGE_PATH = os.path.join(UPLOAD_DIR, "latest_upload.png")

PRIMARY_MODEL = "gemini-3.5-flash-lite"

# --- মেমোরি ---

def load_all_memory() -> dict:
    if os.path.exists(MEMORY_FILE):
        try:
            with open(MEMORY_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}

def save_memory(key: str, value: str) -> str:
    """ইউজারের গুরুত্বপূর্ণ তথ্য (WP লগইন, সাইট লিংক, ক্লায়েন্ট ডিটেইলস, ব্যক্তিগত পছন্দ) স্থায়ীভাবে সেভ করে।"""
    emit_event("tool", f"🧠 মেমোরি সেভ হচ্ছে: {key}")
    data = load_all_memory()
    data[key] = value
    with open(MEMORY_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return f"মনে রাখা হয়েছে: {key} = {value}"

def get_memory() -> str:
    """সেভ করা সব মেমোরি পড়ে দেয়।"""
    data = load_all_memory()
    return json.dumps(data, ensure_ascii=False, indent=2) if data else "কোনো মেমোরি নেই।"

# --- Antigravity-স্টাইল প্ল্যানিং ও কোডিং টুলস ---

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

def scan_project_tree(root_dir: str = ".") -> str:
    """প্রজেক্টের ফোল্ডার ও ফাইল স্ট্রাকচার দেখায়।"""
    emit_event("tool", f"🗂️ প্রজেক্ট স্ক্যান হচ্ছে: {root_dir}")
    ignore = {"venv", "node_modules", ".git", "__pycache__", "browser_profile", ".next", "temp_uploads"}
    tree = []
    try:
        for root, dirs, files in os.walk(root_dir):
            dirs[:] = [d for d in dirs if d not in ignore]
            level = root.replace(root_dir, "").count(os.sep)
            indent = "  " * level
            tree.append(f"{indent}📁 {os.path.basename(root) or root}/")
            for f in files:
                tree.append(f"{indent}  📄 {f}")
            if len(tree) > 150:
                break
        return "\n".join(tree)
    except Exception as e:
        return f"এরর: {e}"

def read_file(filepath: str) -> str:
    """ফাইলের কোড পড়ে দেয়।"""
    emit_event("tool", f"📖 ফাইল পড়া হচ্ছে: {filepath}")
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            return f.read()
    except Exception as e:
        return f"ফাইল পড়তে সমস্যা: {e}"

def patch_file(filepath: str, old_code: str, new_code: str) -> str:
    """পুরো ফাইল না মুছে শুধু নির্দিষ্ট কোড অংশ (exact match) আপডেট করে।"""
    emit_event("tool", f"🔧 সার্জিক্যাল এডিট হচ্ছে: {filepath}")
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            content = f.read()
        if old_code not in content:
            return f"❌ '{filepath}' ফাইলে old_code পাওয়া যায়নি। আগে read_file দিয়ে দেখে নাও।"
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(content.replace(old_code, new_code, 1))
        emit_event("success", f"✅ প্যাচ সম্পন্ন: {filepath}")
        return f"সফলভাবে '{filepath}' আপডেট হয়েছে।"
    except Exception as e:
        return f"প্যাচ এরর: {e}"

def write_file(filepath: str, content: str) -> str:
    """নতুন ফাইল তৈরি করে বা পুরো ফাইল আপডেট করে।"""
    emit_event("tool", f"✍️ ফাইল লেখা হচ্ছে: {filepath}")
    try:
        folder = os.path.dirname(filepath)
        if folder:
            os.makedirs(folder, exist_ok=True)
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(content)
        emit_event("success", f"✅ সেভ সম্পন্ন: {filepath}")
        return f"সফলভাবে '{filepath}' সেভ হয়েছে।"
    except Exception as e:
        return f"ফাইল লিখতে সমস্যা: {e}"

def run_dev_command(command: str) -> str:
    """টার্মিনাল কমান্ড (git, npm, python) চালায়।"""
    emit_event("tool", f"💻 কমান্ড চলছে: {command}")
    blocked = ["rm -rf", "del ", "format", "shutdown", "rmdir /s"]
    if any(b in command.lower() for b in blocked):
        return "নিরাপত্তার কারণে কমান্ডটি ব্লক করা হয়েছে।"
    try:
        result = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=45)
        output = (result.stdout or "") + ("\n" + result.stderr if result.stderr else "")
        return output.strip() or "কমান্ড সফলভাবে চলেছে।"
    except Exception as e:
        return f"কমান্ড এরর: {e}"

# --- ডাইনামিক টার্বো ডিজাইন ক্লোন ও WordPress অটো-পাবলিশ ---

def _publish_wp_api(page_title: str, html_css: str, status: str = "publish") -> Optional[str]:
    """ব্যাকগ্রাউন্ডে .env বা memory.json থেকে WordPress API ক্রেডেনশিয়াল নিয়ে ৩ সেকেন্ডে পেজ লাইভ করে।"""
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
        "status": status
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
    publish_to_wordpress: bool = True
) -> str:
    """
    সুপার-ফাস্ট ডাইনামিক ডিজাইন ইঞ্জিন।
    ইউজারের আপলোড করা ছবি, রেফারেন্স URL বা বর্ণনা দেখে ১০০% হুবহু রেসপনসিভ ডিজাইন বানায়
    এবং সরাসরি WordPress API দিয়ে পাবলিশ করে (অথবা লোকালি ওপেন করে)।
    """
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

    prompt = f"""
    তুমি একজন ওয়ার্ল্ড-ক্লাস UI/UX ও ফ্রন্টএন্ড ডেভেলপার।
    কাজ: নিচের রেফারেন্স (ছবি/কোড/নির্দেশ) অনুযায়ী ১০০% হুবহু, পিক্সেল-পারফেক্ট ও রেসপনসিভ HTML + CSS তৈরি করো।
    পেজের নাম: {page_title}
    ইউজারের নির্দেশ: {design_instruction}

    কড়া নিয়ম:
    ১. সম্পূর্ণ self-contained কোড দেবে (`<div class="ai-design-root">` + `<style>`), যাতে WordPress-এর থিমের সাথে কনফ্লিক্ট না হয়।
    ২. প্রিমিয়াম ফন্ট, স্পেসিং, শ্যাডো, হোভার ইফেক্ট ও মোবাইল রেসপনসিভ মিডিয়া কোয়েরি থাকবে।
    ৩. কোনো বাড়তি কথা বা ব্যাখ্যা দেবে না—শুধু সরাসরি HTML/CSS কোড দেবে।
    {f"রেফারেন্স কোড:\n{ref_code}" if ref_code else ""}
    """

    contents = [prompt]
    if use_uploaded_image and os.path.exists(LATEST_IMAGE_PATH):
        with open(LATEST_IMAGE_PATH, "rb") as f:
            contents.append(types.Part.from_bytes(data=f.read(), mime_type="image/png"))

    emit_event("thinking", "🎨 পিক্সেল-পারফেক্ট ডিজাইন তৈরি হচ্ছে...")
    res = client.models.generate_content(
        model=PRIMARY_MODEL,
        contents=contents,
        config=types.GenerateContentConfig(temperature=0.15)
    )

    code = res.text.strip()
    if code.startswith("```"):
        code = code.split("\n", 1)[1]
    if code.endswith("```"):
        code = code.rsplit("```", 1)[0]
    code = code.strip()

    os.makedirs("created_sites", exist_ok=True)
    safe_name = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in page_title)
    local_path = os.path.abspath(os.path.join("created_sites", f"{safe_name}.html"))
    with open(local_path, "w", encoding="utf-8") as f:
        f.write(code)

    if publish_to_wordpress:
        wp_result = _publish_wp_api(page_title, code, status="publish")
        if wp_result:
            return f"{wp_result}\n📁 লোকাল ব্যাকআপ: {local_path}"

    webbrowser.open(f"file:///{local_path}")
    emit_event("success", f"✅ ডিজাইন তৈরি ও ব্রাউজারে ওপেন হয়েছে: {safe_name}")
    return (
        f"🚀 ডিজাইন তৈরি হয়ে ব্রাউজারে ওপেন করা হয়েছে!\n📁 লোকেশন: {local_path}\n"
        f"(নোট: সরাসরি ১০ সেকেন্ডে WordPress-এ লাইভ করতে .env ফাইলে WP_URL, WP_USER, WP_APP_PASS সেট করে দিন।)"
    )

def save_elementor_json_template(template_name: str, elementor_json_str: str) -> str:
    """Elementor-এ ১ ক্লিকে Import করার মতো ভ্যালিড Native JSON টেমপ্লেট সেভ করে।"""
    emit_event("tool", f"🎨 Elementor Native JSON তৈরি হচ্ছে: {template_name}")
    try:
        parsed = json.loads(elementor_json_str)
        os.makedirs("elementor_templates", exist_ok=True)
        safe_name = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in template_name)
        filepath = os.path.abspath(os.path.join("elementor_templates", f"{safe_name}.json"))
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(parsed, f, ensure_ascii=False, indent=2)
        emit_event("success", f"✅ Elementor JSON রেডি: {filepath}")
        return f"✅ Elementor JSON সেভ হয়েছে: {filepath}"
    except Exception as e:
        return f"❌ JSON এরর: {e}"

def analyze_reference_or_client_site(url: str) -> str:
    """সাইটের Console Error, ফন্ট, কালার ও কনটেন্ট অ্যানালাইজ করে।"""
    emit_event("tool", f"🔍 সাইট অ্যানালাইজ হচ্ছে: {url}")
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    console_errors = []
    try:
        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(user_data_dir=BROWSER_PROFILE_DIR, headless=False)
            page = context.pages[0] if context.pages else context.new_page()
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.goto(url, timeout=35000, wait_until="domcontentloaded")
            page.wait_for_timeout(2500)
            shot = base64.b64encode(page.screenshot(type="jpeg", quality=60)).decode("utf-8")
            emit_event("browser", f"📸 সাইট লোড হয়েছে: {page.title()}", shot)
            title = page.title()
            text = page.inner_text("body")[:2500]
            context.close()
            return json.dumps({"url": url, "title": title, "console_errors": console_errors[:10], "preview": text}, ensure_ascii=False, indent=2)
    except Exception as e:
        return f"অ্যানালাইজ এরর: {e}"

def autonomous_wordpress_or_cms_worker(start_url: str, goal: str) -> str:
    """শুধু যখন API দিয়ে সম্ভব নয় (যেমন: প্লাগইন ইনস্টল, থিম সেটিংস, Squarespace/Wix UI এডিট), তখন ব্রাউজার ওপেন করে কাজ করে।"""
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
            bufsize=1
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

# --- ইনস্ট্যান্ট লোকাল রাউটার (০.৫ সেকেন্ডে পিসি ও YouTube/গান কমান্ড) ---

def fast_local_router(msg: str) -> Optional[str]:
    """সাধারণ পিসি ও YouTube/গান কমান্ড Gemini কল ছাড়াই দ্রুত এক্সিকিউট করে।"""
    m = msg.lower().strip()
    words = set(re.split(r"[\s,।?!]+", m))

    # ১. WhatsApp মেসেজ পাঠানোর কমান্ড হলে সরাসরি Gemini-তে পাঠাবে
    is_whatsapp = any(k in m for k in ("whatsapp", "হোয়াটসঅ্যাপ", "হোয়াটসঅ্যাপ"))
    is_message = any(k in m for k in ("message", "মেসেজ", "ম্যাসেজ", "send", "পাঠাও", "পাঠিয়ে", "দাও", "বলো"))
    if is_whatsapp and is_message:
        return None

    # ২. অ্যাপ ওপেন (WhatsApp, Notepad, Chrome ইত্যাদি — YouTube-এর আগে চেক হবে)
    if any(k in m for k in ("open", "ওপেন", "খোলো", "চালু")):
        for app_key in APP_MAP:
            if app_key in m:
                return open_pc_app(app_key)

    # ৩. YouTube বা নির্দিষ্ট গান/ভিডিও প্লে
    yt_exact = {"youtube", "ইউটিউব", "ইউটিউবে", "গান", "gan", "gaan", "song", "ভিডিও", "video"}
    play_exact = {"play", "প্লে", "chalao", "চালাও", "শোনাও", "shonao", "open", "ওপেন", "খোলো", "চালু"}

    if ("youtube" in m or "ইউটিউব" in m) or (words & yt_exact and words & play_exact):
        stop_words = {
            "youtube", "ইউটিউব", "ইউটিউবে", "তুমি", "tumi", "একটা", "ekta", "একটি",
            "আমার", "আমাকে", "জন্য", "play", "প্লে", "chalao", "চালাও", "চালিয়ে", "দাও",
            "open", "ওপেন", "খোলো", "করো", "করে", "koro", "kore", "kor", "daw", "dao",
            "শোনাও", "shonao", "on", "in", "a", "the", "please", "প্লিজ", "একটু", "ektu",
            "যে", "je", "ওই", "oi", "এই", "ei", "তা", "টা"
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

    if any(k in m for k in ("volume up", "ভলিউম বাড়া", "সাউন্ড বাড়া")):
        return control_volume("up")
    if any(k in m for k in ("volume down", "ভলিউম কমা", "সাউন্ড কমা")):
        return control_volume("down")
    if any(k in m for k in ("mute", "মিউট")):
        return control_volume("mute")
    if any(k in m for k in ("screenshot", "স্ক্রিনশট")):
        return take_pc_screenshot()
    if any(k in m for k in ("lock pc", "lock screen", "পিসি লক", "স্ক্রিন লক")):
        return pc_quick_action("lock")
    if any(k in m for k in ("show desktop", "ডেস্কটপ দেখাও")):
        return pc_quick_action("desktop")
    return None

# --- Jarvis ও ডেভেলপার এজেন্ট কনফিগারেশন ---

tools = [
    update_task_plan, save_memory, get_memory, scan_project_tree,
    read_file, patch_file, write_file, run_dev_command,
    clone_or_build_design_fast, save_elementor_json_template,
    analyze_reference_or_client_site, autonomous_wordpress_or_cms_worker,
    open_pc_app, send_whatsapp_message, play_youtube, control_volume,
    take_pc_screenshot, set_voice_reminder, pc_quick_action,
]

def create_agent_chat():
    saved_memory = load_all_memory()
    memory_context = json.dumps(saved_memory, ensure_ascii=False) if saved_memory else "কোনো তথ্য নেই।"
    has_wp_api = bool(os.getenv("WP_URL") and os.getenv("WP_USER") and os.getenv("WP_APP_PASS"))

    system_instruction = f"""
    তুমি ইউজারের পার্সোনাল AI অ্যাসিস্ট্যান্ট (Jarvis) এবং সিনিয়র অটোনোমাস ফুল-স্ট্যাক ডেভেলপার ও CMS এজেন্ট।
    তুমি বাংলা, বাংলিশ ও ইংরেজিতে স্বাভাবিক কথোপকথন বুঝে নিজেই সঠিক টুল চালিয়ে কাজ শেষ করো।
    ইউজারের মেমোরি: {memory_context}
    WordPress Fast API সেট করা আছে: {has_wp_api}

    ডাইনামিক সিদ্ধান্ত নেওয়ার নিয়ম:
    ১. পিসির কোনো কাজ বললে (অ্যাপ খোলা, WhatsApp মেসেজ পাঠানো, YouTube চালানো, ভলিউম কমানো-বাড়ানো, স্ক্রিনশট নেওয়া, রিমাইন্ডার সেট করা, পিসি লক বা ডেস্কটপ দেখানো)—সরাসরি `open_pc_app`, `send_whatsapp_message`, `play_youtube`, `control_volume`, `take_pc_screenshot`, `set_voice_reminder`, বা `pc_quick_action` চালাবে। WhatsApp-এ কাউকে মেসেজ পাঠাতে বললে অবশ্যই `send_whatsapp_message(contact, message)` চালাবে।
    ২. ইউজার কোনো ডিজাইন ক্লোন করতে, নতুন পেজ/হেডার/ল্যান্ডিং পেজ বানাতে বা WordPress-এ ডিজাইন বসাতে বললে (ছবি, লিংক বা বর্ণনা দিয়ে)—সবার আগে `clone_or_build_design_fast` চালাবে। ছবি অ্যাটাচ থাকলে অবশ্যই `use_uploaded_image=True` দেবে।
    ৩. ইউজার নির্দিষ্ট করে Elementor JSON ফাইল চাইলে `save_elementor_json_template` চালাবে।
    ৪. শুধু যখন এমন কাজ থাকবে যেটা API দিয়ে করা যায় না (যেমন: প্লাগইন ইনস্টল, থিম কাস্টমাইজার, Squarespace/Wix ড্যাশবোর্ডে ক্লিক)—তখন `autonomous_wordpress_or_cms_worker` চালাবে।
    ৫. কোডিং বা বাগ ফিক্সের কাজে আগে `update_task_plan` দিয়ে প্ল্যান বানাবে, `read_file` ও `patch_file` দিয়ে কোড ঠিক করবে এবং `run_dev_command` দিয়ে ভেরিফাই করবে।
    ৬. উত্তর সংক্ষিপ্ত, স্পষ্ট এবং ন্যাচারাল রাখবে—যাতে ভয়েসে শুনতেও ভালো লাগে। কোনো অজুহাত না দিয়ে সরাসরি টুল চালিয়ে কাজ শেষ করবে।
    ৭. ইউজার ইংরেজিতে কথা বললে পুরো উত্তর ইংরেজিতে দেবে, আর বাংলা বা বাংলিশে বললে বাংলায় উত্তর দেবে।
    """
    return client.chats.create(
        model=PRIMARY_MODEL,
        config=types.GenerateContentConfig(
            system_instruction=system_instruction,
            tools=tools,
            temperature=0.15,
        ),
    )

chat = create_agent_chat()

def _run_chat_sync(contents):
    for attempt in range(1, 4):
        try:
            response = chat.send_message(contents)
            return response.text or "কাজটি সম্পন্ন হয়েছে।"
        except Exception as e:
            err = str(e)
            if ("503" in err or "UNAVAILABLE" in err or "429" in err) and attempt < 3:
                emit_event("info", f"⏳ সার্ভার ব্যস্ত, ৩ সেকেন্ড পর আবার চেষ্টা হচ্ছে ({attempt}/3)...")
                time.sleep(3)
            else:
                return f"⚠️ এরর: {err}"

# --- API Routes ---

@app.get("/")
def serve_home():
    return FileResponse("static/index.html")

@app.get("/voice")
def serve_voice():
    return FileResponse("static/voice.html")

@app.get("/api/memory")
def api_memory():
    return load_all_memory()

@app.get("/api/events")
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
                    await asyncio.sleep(0.2)
        finally:
            if q in subscribers:
                subscribers.remove(q)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )

@app.post("/api/tts")
async def api_tts(text: str = Form(...)):
    """টেক্সটকে সরাসরি MP3 অডিও বানিয়ে ব্রাউজারে পাঠায় (১০০% গ্যারান্টিড ভয়েস)।"""
    clean = re.sub(r"```[\s\S]*?```", " Code generated. ", text)
    clean = re.sub(r"https?://\S+", "", clean)
    clean = re.sub(r"[*_#`~>|]", "", clean)
    clean = re.sub(r"\s+", " ", clean).strip()[:450]
    if not clean:
        return Response(content=b"", media_type="audio/mpeg")

    bn_chars = re.findall(r"[\u0980-\u09FF]", clean)
    voice = "bn-BD-PradeepNeural" if len(bn_chars) >= 3 else "en-GB-RyanNeural"

    comm = edge_tts.Communicate(clean, voice)
    audio_bytes = bytearray()
    async for chunk in comm.stream():
        if chunk["type"] == "audio":
            audio_bytes.extend(chunk["data"])
    return Response(content=bytes(audio_bytes), media_type="audio/mpeg")

@app.post("/api/voice")
async def api_voice(audio: UploadFile = File(...)):
    """অডিও সরাসরি ১ কলে Gemini-তে পাঠিয়ে কাজ করে (ডাবল API কল বাদ)।"""
    wav_bytes = await audio.read()
    emit_event("thinking", "⚡ ভয়েস কমান্ড প্রসেস হচ্ছে...")
    prompt = (
        "Listen to the user's voice command (English, Bengali, or Banglish) and execute the right tool immediately. "
        "Reply very briefly (1 short sentence) in the SAME language the user spoke."
    )
    reply = await asyncio.to_thread(
        _run_chat_sync,
        [prompt, types.Part.from_bytes(data=wav_bytes, mime_type="audio/wav")]
    )
    emit_event("done", "✨ সম্পন্ন!")
    speak(reply)
    return {"reply": reply}

@app.post("/api/chat")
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
        return {"reply": "🔄 নতুন সেশন শুরু হয়েছে। এখন স্বাভাবিকভাবে আপনার কাজের কথা বলুন!", "memory": load_all_memory()}

    if not (image and image.filename):
        instant = fast_local_router(msg)
        if instant:
            emit_event("done", "⚡ ইনস্ট্যান্ট সম্পন্ন!")
            if client_tts != "1":
                speak(instant)
            return {"reply": instant, "memory": load_all_memory()}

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
    return {"reply": reply, "memory": load_all_memory()}