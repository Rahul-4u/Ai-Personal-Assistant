import os
import json
import time
import subprocess
import urllib.parse
import pyautogui
from dotenv import load_dotenv
from google import genai
from google.genai import types
from playwright.sync_api import sync_playwright

# .env ফাইল থেকে API Key লোড করা
load_dotenv()
client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))

MEMORY_FILE = "memory.json"
BROWSER_PROFILE_DIR = os.path.abspath("browser_profile")

# --- মেমোরি ম্যানেজমেন্ট ---

def load_all_memory() -> dict:
    if os.path.exists(MEMORY_FILE):
        try:
            with open(MEMORY_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}

def save_memory(key: str, value: str) -> str:
    """ইউজারের যেকোনো গুরুত্বপূর্ণ তথ্য (যেমন নাম, GitHub ইউজারনেম, পছন্দ) স্থায়ীভাবে মনে রাখে।"""
    data = load_all_memory()
    data[key] = value
    with open(MEMORY_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return f"মনে রাখা হয়েছে: {key} = {value}"

def get_memory() -> str:
    """এখন পর্যন্ত সেভ করা সব মেমোরি পড়ে দেয়।"""
    data = load_all_memory()
    return json.dumps(data, ensure_ascii=False, indent=2) if data else "এখনো কোনো মেমোরি সেভ করা নেই।"

# --- ফাইল ও টার্মিনাল টুলস ---

def list_files(directory: str = ".") -> str:
    """নির্দিষ্ট ফোল্ডারের সব ফাইল ও ফোল্ডারের তালিকা দেয়।"""
    try:
        items = os.listdir(directory)
        return "\n".join(items) if items else "ফোল্ডারটি খালি।"
    except Exception as e:
        return f"এরর: {e}"

def read_file(filepath: str) -> str:
    """কোনো টেক্সট বা কোড ফাইলের ভেতরের লেখা পড়ে দেয়।"""
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            return f.read()
    except Exception as e:
        return f"ফাইল পড়তে সমস্যা হয়েছে: {e}"

def write_file(filepath: str, content: str) -> str:
    """নতুন ফাইল তৈরি করে অথবা আগের ফাইলে লেখা সেভ করে।"""
    try:
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(content)
        return f"সফলভাবে '{filepath}' ফাইলটি সেভ করা হয়েছে।"
    except Exception as e:
        return f"ফাইল লিখতে সমস্যা হয়েছে: {e}"

def run_terminal_command(command: str) -> str:
    """টার্মিনাল কমান্ড চালায় (চালানোর আগে ইউজারের অনুমতি নেয়)।"""
    print(f"\n[অনুমতি প্রয়োজন] এজেন্ট এই কমান্ডটি চালাতে চায়: {command}")
    confirm = input("অনুমতি দিচ্ছেন? (y/n): ").strip().lower()
    if confirm != "y":
        return "ইউজার কমান্ডটি চালানোর অনুমতি দেয়নি।"
    try:
        result = subprocess.run(
            command, shell=True, capture_output=True, text=True, timeout=30
        )
        output = result.stdout if result.stdout else result.stderr
        return output if output else "কমান্ড সফলভাবে চলেছে (কোনো আউটপুট নেই)।"
    except Exception as e:
        return f"কমান্ড চালাতে এরর: {e}"

# --- পিসি কন্ট্রোল টুলস ---

def open_pc_app(app_name: str) -> str:
    """Windows-এর যেকোনো অ্যাপ ওপেন করে (যেমন: notepad, calc, chrome, code)।"""
    print(f"\n[পিসি] অ্যাপ ওপেন করা হচ্ছে: {app_name}...")
    try:
        subprocess.Popen(f"start {app_name}", shell=True)
        return f"'{app_name}' ওপেন করার কমান্ড পাঠানো হয়েছে।"
    except Exception as e:
        return f"অ্যাপ ওপেন করতে সমস্যা হয়েছে: {e}"

def take_screenshot(filename: str = "screenshot.png") -> str:
    """বর্তমান পিসি স্ক্রিনের একটি স্ক্রিনশট নিয়ে সেভ করে।"""
    try:
        screenshot = pyautogui.screenshot()
        screenshot.save(filename)
        return f"স্ক্রিনশট সফলভাবে '{filename}' নামে সেভ করা হয়েছে।"
    except Exception as e:
        return f"স্ক্রিনশট নিতে সমস্যা হয়েছে: {e}"

# --- লগইন-সেভ ব্রাউজার টুলস (Persistent Browser) ---

def search_web(query: str) -> str:
    """ব্রাউজার ওপেন করে ওয়েবে সার্চ করে এবং ফলাফল পড়ে আনে।"""
    print(f"\n[ব্রাউজার] সার্চ করা হচ্ছে: {query}...")
    try:
        encoded_query = urllib.parse.quote_plus(query)
        url = f"https://duckduckgo.com/?q={encoded_query}"
        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(
                user_data_dir=BROWSER_PROFILE_DIR, headless=False
            )
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(url, timeout=30000)
            page.wait_for_timeout(3000)
            text = page.inner_text("body")
            context.close()
            return text[:4000]
    except Exception as e:
        return f"সার্চ করতে সমস্যা হয়েছে: {e}"

def open_and_read_webpage(url: str) -> str:
    """যেকোনো ওয়েবসাইট ওপেন করে তার ভেতরের লেখা পড়ে আনে (লগইন সেভ থাকে)।"""
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    print(f"\n[ব্রাউজার] ওয়েবসাইট ওপেন করা হচ্ছে: {url}...")
    try:
        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(
                user_data_dir=BROWSER_PROFILE_DIR, headless=False
            )
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(url, timeout=30000)
            page.wait_for_timeout(4000)
            title = page.title()
            text = page.inner_text("body")
            context.close()
            return f"Title: {title}\n\n{text[:4000]}"
    except Exception as e:
        return f"ওয়েবসাইট পড়তে সমস্যা হয়েছে: {e}"

# --- এজেন্টের কনফিগারেশন ---

tools = [
    save_memory,
    get_memory,
    list_files,
    read_file,
    write_file,
    run_terminal_command,
    open_pc_app,
    take_screenshot,
    search_web,
    open_and_read_webpage,
]

saved_memory = load_all_memory()
memory_context = json.dumps(saved_memory, ensure_ascii=False) if saved_memory else "কোনো তথ্য এখনো সেভ করা নেই।"

system_instruction = f"""
তুমি একজন অত্যন্ত শক্তিশালী ও দক্ষ পার্সোনাল AI এজেন্ট।
তুমি বাংলা, বাংলিশ এবং ইংরেজি—সব ভাষাতেই কথা বলতে পারো।
ইউজারের সম্পর্কে তোমার আগে থেকে জানা তথ্য (Memory): {memory_context}

নিয়মাবলী:
১. ইউজার যদি নিজের কোনো তথ্য (যেমন নাম, GitHub লিংক, কাজের ধরন) বলে, তবে নিজেই `save_memory` টুল দিয়ে তা সেভ করে রাখবে।
২. যেকোনো কাজের নির্দেশ পেলে ধাপে ধাপে চিন্তা করে প্রয়োজনীয় টুল (ফাইল, ব্রাউজার, পিসি অ্যাপ বা টার্মিনাল) ব্যবহার করে কাজ শেষ করবে।
"""

chat = client.chats.create(
    model="gemini-3.5-flash-lite",
    config=types.GenerateContentConfig(
        system_instruction=system_instruction,
        tools=tools,
        temperature=0.3,
    ),
)

# --- Auto-Retry ফাংশন ---

def send_with_retry(message: str, max_retries: int = 3, delay: int = 5):
    for attempt in range(1, max_retries + 1):
        try:
            return chat.send_message(message)
        except Exception as e:
            error_text = str(e)
            if ("503" in error_text or "UNAVAILABLE" in error_text or "429" in error_text) and attempt < max_retries:
                print(f"\n[সার্ভার ব্যস্ত] {delay} সেকেন্ড পর আবার চেষ্টা করা হচ্ছে... ({attempt}/{max_retries})")
                time.sleep(delay)
            else:
                raise e

# --- মেইন চ্যাট লুপ ---

print("⚡ সুপার পাওয়ারফুল পার্সোনাল AI এজেন্ট চালু হয়েছে! (বের হতে 'exit' লিখুন)\n")

while True:
    user_input = input("আপনি: ").strip()
    if user_input.lower() in ["exit", "quit", "বের হও"]:
        print("এজেন্ট বন্ধ করা হলো।")
        break
    if not user_input:
        continue

    try:
        response = send_with_retry(user_input)
        print(f"\nএজেন্ট: {response.text}\n")
    except Exception as e:
        print(f"\n[এরর]: {e}\n")