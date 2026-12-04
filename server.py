import os
import sys
import json
import time
import queue
import base64
import asyncio
import requests
import subprocess
import webbrowser
from typing import Optional
from dotenv import load_dotenv
from fastapi import FastAPI, Form, File, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from google import genai
from google.genai import types
from playwright.sync_api import sync_playwright
from live_bus import emit_event, subscribers

load_dotenv()
client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))

app = FastAPI()

MEMORY_FILE = "memory.json"
BROWSER_PROFILE_DIR = os.path.abspath("browser_profile")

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
    """ইউজারের গুরুত্বপূর্ণ তথ্য (সার্ভার লগইন, ক্লায়েন্ট ডিটেইলস, পছন্দ) স্থায়ীভাবে সেভ করে।"""
    emit_event("tool", f"🧠 মেমোরি সেভ করা হচ্ছে: {key}")
    data = load_all_memory()
    data[key] = value
    with open(MEMORY_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return f"মনে রাখা হয়েছে: {key} = {value}"

def get_memory() -> str:
    """সেভ করা সব মেমোরি পড়ে দেয়।"""
    emit_event("tool", "🧠 মেমোরি চেক করা হচ্ছে...")
    data = load_all_memory()
    return json.dumps(data, ensure_ascii=False, indent=2) if data else "কোনো মেমোরি নেই।"

# --- ফুল-স্ট্যাক কোডিং টুলস ---

def scan_project_tree(root_dir: str = ".") -> str:
    """প্রজেক্টের ফোল্ডার ও ফাইল স্ট্রাকচার দেখায়।"""
    emit_event("tool", f"🗂️ প্রজেক্ট স্ক্যান করা হচ্ছে: {root_dir}")
    ignore = {"venv", "node_modules", ".git", "__pycache__", "browser_profile", ".next"}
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
    """ফাইলের ভেতরের কোড বা লেখা পড়ে দেয়।"""
    emit_event("tool", f"📖 ফাইল পড়া হচ্ছে: {filepath}")
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            return f.read()
    except Exception as e:
        return f"ফাইল পড়তে সমস্যা: {e}"

def write_file(filepath: str, content: str) -> str:
    """নতুন ফাইল তৈরি করে বা আগের ফাইল আপডেট করে।"""
    emit_event("tool", f"✍️ কোড লেখা হচ্ছে: {filepath}")
    try:
        folder = os.path.dirname(filepath)
        if folder:
            os.makedirs(folder, exist_ok=True)
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(content)
        emit_event("success", f"✅ সেভ সম্পন্ন: {filepath}")
        return f"সফলভাবে '{filepath}' সেভ করা হয়েছে।"
    except Exception as e:
        return f"ফাইল লিখতে সমস্যা: {e}"

def run_dev_command(command: str) -> str:
    """ডেভেলপমেন্ট কমান্ড (git, npm, python) চালায়।"""
    emit_event("tool", f"💻 টার্মিনাল কমান্ড চলছে: {command}")
    blocked = ["rm -rf", "del ", "format", "shutdown", "rmdir /s"]
    if any(b in command.lower() for b in blocked):
        return "নিরাপত্তার কারণে কমান্ডটি ব্লক করা হয়েছে।"
    try:
        result = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=45)
        return result.stdout or result.stderr or "কমান্ড সফলভাবে চলেছে।"
    except Exception as e:
        return f"কমান্ড এরর: {e}"

# --- নতুন সাইট, WordPress ও ব্রাউজার অটোমেশন ---

def create_new_website_project(project_name: str, html_code: str) -> str:
    """একদম নতুন ওয়েবসাইট বানিয়ে ফোল্ডারে সেভ করে এবং ব্রাউজারে ওপেন করে।"""
    emit_event("tool", f"🚀 নতুন ওয়েবসাইট তৈরি হচ্ছে: {project_name}")
    safe_name = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in project_name)
    folder_path = os.path.abspath(os.path.join("created_sites", safe_name))
    os.makedirs(folder_path, exist_ok=True)
    index_path = os.path.join(folder_path, "index.html")
    with open(index_path, "w", encoding="utf-8") as f:
        f.write(html_code)
    webbrowser.open(f"file:///{index_path}")
    emit_event("success", f"✅ সাইট তৈরি ও ব্রাউজারে ওপেন করা হয়েছে: {safe_name}")
    return f"🚀 নতুন সাইট '{safe_name}' তৈরি হয়েছে এবং ব্রাউজারে ওপেন করা হয়েছে!\nলোকেশন: {index_path}"

def deploy_wordpress_designed_page(site_url: str, username: str, app_password: str, page_title: str, designed_html_css: str, status: str = "publish") -> str:
    """WordPress API দিয়ে সরাসরি ডিজাইন করা পেজ পাবলিশ করে।"""
    emit_event("tool", f"🌐 WordPress-এ পেজ পাবলিশ হচ্ছে: {page_title}")
    api_url = site_url.rstrip("/") + "/wp-json/wp/v2/pages"
    token = base64.b64encode(f"{username}:{app_password}".encode()).decode()
    headers = {"Authorization": f"Basic {token}", "Content-Type": "application/json"}
    payload = {"title": page_title, "content": f"<!-- wp:html -->\n{designed_html_css}\n<!-- /wp:html -->", "status": status}
    try:
        res = requests.post(api_url, headers=headers, json=payload, timeout=25)
        if res.status_code in (200, 201):
            emit_event("success", f"✅ WordPress পেজ লাইভ হয়েছে: {page_title}")
            return f"✅ '{page_title}' পেজটি পাবলিশ হয়েছে! লিংক: {res.json().get('link')}"
        return f"❌ WordPress এরর ({res.status_code}): {res.text[:300]}"
    except Exception as e:
        return f"❌ কানেকশন এরর: {e}"

def analyze_reference_or_client_site(url: str) -> str:
    """রেফারেন্স ডিজাইন বা ক্লায়েন্ট সাইটের Console Error, ফন্ট ও কালার অ্যানালাইজ করে।"""
    emit_event("tool", f"🔍 সাইট অ্যানালাইজ করা হচ্ছে: {url}")
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    console_errors = []
    try:
        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(user_data_dir=BROWSER_PROFILE_DIR, headless=False)
            page = context.pages[0] if context.pages else context.new_page()
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.goto(url, timeout=35000, wait_until="domcontentloaded")
            page.wait_for_timeout(3500)
            shot = base64.b64encode(page.screenshot(type="png")).decode("utf-8")
            emit_event("browser", f"📸 সাইট লোড হয়েছে: {page.title()}", shot)
            title = page.title()
            text = page.inner_text("body")[:2500]
            context.close()
            return json.dumps({"url": url, "title": title, "console_errors": console_errors[:10], "preview": text}, ensure_ascii=False, indent=2)
    except Exception as e:
        return f"অ্যানালাইজ এরর: {e}"

def autonomous_wordpress_or_cms_worker(start_url: str, goal: str) -> str:
    """আলাদা প্রসেসে মানুষের মতো ব্রাউজার ওপেন করে Elementor, WordPress, Squarespace বা Wix-এ কাজ করে।"""
    emit_event("tool", f"🖱️ অটোনোমাস ব্রাউজার চালু হচ্ছে: {start_url}")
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
        if final_result:
            return final_result
        return "⚠️ ব্রাউজার প্রসেস শেষ হয়েছে:\n" + "\n".join(logs[-10:])
    except Exception as e:
        return f"❌ ব্রাউজার চালু করতে সমস্যা হয়েছে: {e}"

# --- এজেন্ট সেটআপ ---

tools = [
    save_memory, get_memory, scan_project_tree, read_file, write_file,
    run_dev_command, create_new_website_project, deploy_wordpress_designed_page,
    analyze_reference_or_client_site, autonomous_wordpress_or_cms_worker
]

def create_agent_chat():
    saved_memory = load_all_memory()
    memory_context = json.dumps(saved_memory, ensure_ascii=False) if saved_memory else "কোনো তথ্য নেই।"
    system_instruction = f"""
    তুমি একজন সিনিয়র ফুল-স্ট্যাক ডেভেলপার ও CMS এক্সপার্ট (WordPress, Elementor, Squarespace, Wix, MERN, Django) AI এজেন্ট।
    তুমি বাংলা, বাংলিশ ও ইংরেজিতে কথা বলো।
    ইউজারের সেভ করা তথ্য (Memory): {memory_context}

    নিয়ম:
    ১. ইউজার যখনই WordPress, Elementor, Squarespace বা Wix সাইটে কোনো ডিজাইন বা এডিট করতে বলবে, তখন সবার আগে `autonomous_wordpress_or_cms_worker` দিয়ে ব্রাউজার ওপেন করে মানুষের মতো কাজ করবে।
    ২. কখনোই ইউজারকে ম্যানুয়াল স্টেপ বা কপি-পেস্ট করার কোড দিয়ে বলবে না "আপনি নিজে করে নিন"—বরং নিজেই ব্রাউজার দিয়ে কাজটি শেষ করবে।
    ৩. শুধু ইউজার আলাদা করে Application Password দিয়ে API ব্যবহার করতে বললেই `deploy_wordpress_designed_page` চালাবে।
    ৪. নতুন ওয়েবসাইট বানাতে বললে প্রিমিয়াম Tailwind HTML তৈরি করে `create_new_website_project` চালাবে।
    ৫. ক্লায়েন্টের সাইটের বাগ বা রেফারেন্স ডিজাইন অ্যানালাইজ করতে `analyze_reference_or_client_site` ব্যবহার করবে।
    """
    return client.chats.create(
        model="gemini-3.5-flash-lite",
        config=types.GenerateContentConfig(
            system_instruction=system_instruction,
            tools=tools,
            temperature=0.2,
        ),
    )

chat = create_agent_chat()

def _run_chat_sync(contents):
    for attempt in range(1, 4):
        try:
            response = chat.send_message(contents)
            return response.text
        except Exception as e:
            err = str(e)
            if ("503" in err or "UNAVAILABLE" in err or "429" in err) and attempt < 3:
                emit_event("info", f"⏳ সার্ভার ব্যস্ত, ৫ সেকেন্ড পর আবার চেষ্টা হচ্ছে ({attempt}/3)...")
                time.sleep(5)
            else:
                return f"⚠️ এরর: {err}"

# --- API Routes ---

@app.get("/")
def serve_home():
    return FileResponse("static/index.html")

@app.get("/api/memory")
def api_memory():
    return load_all_memory()

@app.get("/api/events")
async def sse_events():
    q = queue.Queue()
    subscribers.append(q)

    async def event_generator():
        try:
            while True:
                try:
                    data = q.get_nowait()
                    yield f"data: {data}\n\n"
                except queue.Empty:
                    await asyncio.sleep(0.15)
        finally:
            if q in subscribers:
                subscribers.remove(q)

    return StreamingResponse(event_generator(), media_type="text/event-stream")

@app.post("/api/chat")
async def api_chat(message: str = Form(...), image: Optional[UploadFile] = File(None)):
    emit_event("thinking", "🤔 এজেন্ট আপনার নির্দেশ বিশ্লেষণ করছে...")
    contents = [message]
    if image and image.filename:
        img_bytes = await image.read()
        contents.append(types.Part.from_bytes(data=img_bytes, mime_type=image.content_type or "image/png"))

    reply = await asyncio.to_thread(_run_chat_sync, contents)
    emit_event("done", "✨ কাজ সম্পন্ন হয়েছে!")
    return {"reply": reply, "memory": load_all_memory()}