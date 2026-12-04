import os
import sys
import time
import json
import base64
from dotenv import load_dotenv
from google import genai
from google.genai import types
from playwright.sync_api import sync_playwright

# Windows-এ বাংলা টেক্সট প্রিন্ট এরর এড়াতে UTF-8 সেট করা
sys.stdout.reconfigure(encoding="utf-8")

load_dotenv()
client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
BROWSER_PROFILE_DIR = os.path.abspath("browser_profile")

TAG_ELEMENTS_JS = """
() => {
    document.querySelectorAll('.ai-badge').forEach(el => el.remove());
    document.querySelectorAll('[data-ai-id]').forEach(el => el.removeAttribute('data-ai-id'));

    const selectors = 'a, button, input, textarea, select, [role="button"], [draggable="true"], .elementor-element, .elementor-panel-navigation-tab';
    const elements = Array.from(document.querySelectorAll(selectors)).filter(el => {
        const rect = el.getBoundingClientRect();
        return rect.width > 8 && rect.height > 8 && rect.top >= 0 && rect.top <= window.innerHeight;
    });

    let id = 1;
    elements.forEach(el => {
        el.setAttribute('data-ai-id', id);
        const rect = el.getBoundingClientRect();
        const badge = document.createElement('div');
        badge.className = 'ai-badge';
        badge.textContent = id;
        badge.style.position = 'fixed';
        badge.style.left = Math.max(0, rect.left) + 'px';
        badge.style.top = Math.max(0, rect.top) + 'px';
        badge.style.background = '#ff0000';
        badge.style.color = '#ffffff';
        badge.style.fontSize = '10px';
        badge.style.fontWeight = 'bold';
        badge.style.padding = '1px 3px';
        badge.style.borderRadius = '3px';
        badge.style.zIndex = '2147483647';
        badge.style.pointerEvents = 'none';
        document.body.appendChild(badge);
        id++;
    });
    return id - 1;
}
"""

def send_live(event_type: str, message: str, image_b64: str = None):
    payload = json.dumps({"type": event_type, "message": message, "image": image_b64}, ensure_ascii=False)
    print(f"LIVE_EVENT:{payload}", flush=True)

def send_final(summary: str):
    payload = json.dumps({"summary": summary}, ensure_ascii=False)
    print(f"FINAL_RESULT:{payload}", flush=True)

def run_human_like_browser_task(start_url: str, goal: str, max_steps: int = 25):
    if not start_url.startswith(("http://", "https://")):
        start_url = "https://" + start_url

    history = []

    try:
        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(
                user_data_dir=BROWSER_PROFILE_DIR,
                headless=False,
                viewport={"width": 1280, "height": 800}
            )
            page = context.pages[0] if context.pages else context.new_page()
            send_live("browser", f"🌐 পেজ ওপেন হচ্ছে: {start_url}")
            page.goto(start_url, timeout=45000, wait_until="domcontentloaded")
            page.wait_for_timeout(4000)

            for step in range(1, max_steps + 1):
                page.evaluate(TAG_ELEMENTS_JS)
                page.wait_for_timeout(500)
                screenshot_bytes = page.screenshot(type="png")

                prompt = f"""
                তুমি একজন প্রফেশনাল WordPress, Elementor, Squarespace ও Wix ডেভেলপার।
                তোমার লক্ষ্য (Goal): {goal}
                বর্তমান URL: {page.url}
                স্ক্রিনের সাইজ: 1280x800 পিক্সেল।
                আগের ধাপগুলো: {history[-6:]}

                স্ক্রিনশট দেখে কাজটি এগিয়ে নিতে নিচের যেকোনো একটি JSON অ্যাকশন দাও:
                - লাল নম্বর দেওয়া বাটনে ক্লিক: {{"action": "click", "id": 5, "reason": "কেন"}}
                - স্ক্রিনের নির্দিষ্ট (x, y) জায়গায় ক্লিক: {{"action": "click_xy", "x": 750, "y": 400, "reason": "কেন"}}
                - উইজেট Drag & Drop করতে: {{"action": "drag_to_xy", "from_id": 12, "to_x": 750, "to_y": 350, "reason": "উইজেট ড্রপ করতে"}}
                - টাইপ করতে: {{"action": "type", "id": 8, "text": "লেখা", "press_enter": false, "reason": "কেন"}}
                - স্ক্রল করতে: {{"action": "scroll", "direction": "down", "reason": "কেন"}}
                - অপেক্ষা করতে: {{"action": "wait", "reason": "লোড হচ্ছে"}}
                - কাজ শেষ হলে: {{"action": "done", "summary": "কী কী করা হলো"}}
                """

                # 503/429 এরর হলে Auto-Retry
                response = None
                for attempt in range(1, 4):
                    try:
                        response = client.models.generate_content(
                            model="gemini-3.5-flash-lite",
                            contents=[
                                prompt,
                                types.Part.from_bytes(data=screenshot_bytes, mime_type="image/png")
                            ],
                            config=types.GenerateContentConfig(
                                response_mime_type="application/json",
                                temperature=0.1
                            )
                        )
                        break
                    except Exception as e:
                        if ("503" in str(e) or "429" in str(e)) and attempt < 3:
                            send_live("info", f"⏳ সার্ভার ব্যস্ত, ৫ সেকেন্ড পর আবার চেষ্টা হচ্ছে ({attempt}/3)...")
                            time.sleep(5)
                        else:
                            raise e

                decision = json.loads(response.text.strip())
                action = decision.get("action")
                reason = decision.get("reason", "")

                img_b64 = base64.b64encode(screenshot_bytes).decode("utf-8")
                send_live("browser", f"ধাপ {step}: [{action}] {reason}", img_b64)
                history.append(f"Step {step}: {action} ({reason})")

                if action == "done":
                    summary = decision.get("summary", "কাজ সম্পন্ন হয়েছে।")
                    context.close()
                    send_final(f"✅ কাজ সম্পন্ন হয়েছে:\n{summary}")
                    return

                elif action == "click":
                    page.locator(f'[data-ai-id="{decision.get("id")}"]').first.click(timeout=8000)
                    page.wait_for_timeout(2000)

                elif action == "click_xy":
                    page.mouse.click(decision.get("x", 640), decision.get("y", 400))
                    page.wait_for_timeout(2000)

                elif action == "drag_to_xy":
                    el = page.locator(f'[data-ai-id="{decision.get("from_id")}"]').first
                    box = el.bounding_box()
                    if box:
                        start_x = box["x"] + box["width"] / 2
                        start_y = box["y"] + box["height"] / 2
                        to_x = decision.get("to_x", 750)
                        to_y = decision.get("to_y", 350)

                        page.mouse.move(start_x, start_y)
                        page.mouse.down()
                        page.mouse.move(to_x, to_y, steps=20)
                        page.wait_for_timeout(500)
                        page.mouse.up()
                        page.wait_for_timeout(2500)

                elif action == "type":
                    loc = page.locator(f'[data-ai-id="{decision.get("id")}"]').first
                    loc.click(timeout=8000)
                    loc.fill(decision.get("text", ""))
                    if decision.get("press_enter"):
                        page.keyboard.press("Enter")
                    page.wait_for_timeout(1500)

                elif action == "scroll":
                    delta = 500 if decision.get("direction", "down") == "down" else -500
                    page.mouse.wheel(0, delta)
                    page.wait_for_timeout(1500)

                elif action == "wait":
                    page.wait_for_timeout(3000)

            context.close()
            send_final(f"সর্বোচ্চ {max_steps} ধাপ শেষ হয়েছে।\n" + "\n".join(history))

    except Exception as e:
        send_final(f"❌ ব্রাউজার এজেন্ট এরর: {e}")

if __name__ == "__main__":
    if len(sys.argv) >= 3:
        run_human_like_browser_task(sys.argv[1], sys.argv[2])