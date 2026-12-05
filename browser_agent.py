import os
import sys
import time
import json
import base64
from dotenv import load_dotenv
from google import genai
from google.genai import types
from playwright.sync_api import sync_playwright

sys.stdout.reconfigure(encoding="utf-8")

load_dotenv()
client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
BROWSER_PROFILE_DIR = os.path.abspath("browser_profile")
BROWSER_MODEL = "gemini-3.5-flash-lite"

TAG_ELEMENTS_JS = """
() => {
    document.querySelectorAll('.ai-badge').forEach(el => el.remove());
    document.querySelectorAll('[data-ai-id]').forEach(el => el.removeAttribute('data-ai-id'));

    const selectors = 'a, button, input, textarea, select, [role="button"], [role="menuitem"], [draggable="true"], .elementor-element, .elementor-panel-navigation-tab';
    const elements = Array.from(document.querySelectorAll(selectors)).filter(el => {
        const rect = el.getBoundingClientRect();
        const style = window.getComputedStyle(el);
        return rect.width > 8 && rect.height > 8 &&
               rect.top >= 0 && rect.top <= window.innerHeight &&
               style.visibility !== 'hidden' && style.display !== 'none';
    });

    let id = 1;
    let map = [];
    elements.forEach(el => {
        el.setAttribute('data-ai-id', id);
        const rect = el.getBoundingClientRect();
        const badge = document.createElement('div');
        badge.className = 'ai-badge';
        badge.textContent = id;
        badge.style.position = 'fixed';
        badge.style.left = Math.max(0, rect.left) + 'px';
        badge.style.top = Math.max(0, rect.top) + 'px';
        badge.style.background = '#e11d48';
        badge.style.color = '#ffffff';
        badge.style.fontSize = '10px';
        badge.style.fontWeight = 'bold';
        badge.style.padding = '1px 3px';
        badge.style.borderRadius = '3px';
        badge.style.zIndex = '2147483647';
        badge.style.pointerEvents = 'none';
        document.body.appendChild(badge);

        const label = (el.innerText || el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('title') || el.value || '').trim().replace(/\\s+/g, ' ').slice(0, 45);
        if (label || el.tagName === 'INPUT') {
            map.push(`[${id}] ${el.tagName.toLowerCase()}: "${label}"`);
        }
        id++;
    });
    return map.slice(0, 100).join('\\n');
}
"""

def send_live(event_type: str, message: str, image_b64: str = None):
    payload = json.dumps({"type": event_type, "message": message, "image": image_b64}, ensure_ascii=False)
    print(f"LIVE_EVENT:{payload}", flush=True)

def send_final(summary: str):
    payload = json.dumps({"summary": summary}, ensure_ascii=False)
    print(f"FINAL_RESULT:{payload}", flush=True)

def run_human_like_browser_task(start_url: str, goal: str, max_steps: int = 35):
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
            send_live("browser", f"🌐 ফাস্ট মোডে ওপেন হচ্ছে ({BROWSER_MODEL}): {start_url}")
            page.goto(start_url, timeout=35000, wait_until="domcontentloaded")
            page.wait_for_timeout(1500)

            for step in range(1, max_steps + 1):
                elements_map = page.evaluate(TAG_ELEMENTS_JS)
                page.wait_for_timeout(150)

                screenshot_bytes = page.screenshot(type="jpeg", quality=50)

                prompt = f"""
                তুমি একজন সুপার-ফাস্ট WordPress ও Elementor ডেভেলপার।
                মূল লক্ষ্য: {goal}
                বর্তমান URL: {page.url}
                ধাপ: {step}/{max_steps}
                আগের ধাপগুলো: {history[-6:]}

                স্ক্রিনের এলিমেন্ট লিস্ট:
                {elements_map}

                নিয়ম:
                ১. দ্রুত কাজের জন্য একই পেজে যেসব কাজ একসাথে করা যাবে (যেমন: ইউজারনেম টাইপ + পাসওয়ার্ড টাইপ + লগইন ক্লিক), সেগুলো `actions` অ্যারের ভেতর একসাথে দাও।
                ২. পেজ নেভিগেট বা বড় পপআপ ওপেন হবে এমন ক্লিকের পর আর বাড়তি অ্যাকশন দিও না—পরের ধাপে নতুন স্ক্রিন দেখে সিদ্ধান্ত নাও।
                ৩. কাজ শেষে অবশ্যই Publish/Update করবে (Display Conditions এলে Add Condition -> Save & Close)। Publish না করে "done" দেবে না।

                অবশ্যই নিচের JSON ফরম্যাটে উত্তর দাও:
                {{
                  "actions": [
                    {{"action": "type", "id": 3, "text": "abc", "press_enter": false, "reason": "ইউজারনেম"}},
                    {{"action": "click", "id": 5, "reason": "লগইন ক্লিক"}}
                  ]
                }}

                সাপোর্টেড অ্যাকশনগুলো:
                - {{"action": "click", "id": 5, "reason": "কেন"}}
                - {{"action": "click_xy", "x": 750, "y": 400, "reason": "কেন"}}
                - {{"action": "drag_to_xy", "from_id": 12, "to_x": 750, "to_y": 300, "reason": "উইজেট ড্রপ"}}
                - {{"action": "type", "id": 8, "text": "লেখা", "press_enter": false, "reason": "কেন"}}
                - {{"action": "scroll", "direction": "down", "reason": "কেন"}}
                - {{"action": "wait", "reason": "লোড হচ্ছে"}}
                - {{"action": "done", "summary": "কী কী করা হলো এবং Publish হয়েছে কি না"}}
                """

                response = None
                for attempt in range(1, 4):
                    try:
                        response = client.models.generate_content(
                            model=BROWSER_MODEL,
                            contents=[
                                prompt,
                                types.Part.from_bytes(data=screenshot_bytes, mime_type="image/jpeg")
                            ],
                            config=types.GenerateContentConfig(
                                response_mime_type="application/json",
                                temperature=0.1
                            )
                        )
                        break
                    except Exception as e:
                        if ("503" in str(e) or "429" in str(e)) and attempt < 3:
                            send_live("info", f"⏳ সার্ভার ব্যস্ত, ৩ সেকেন্ড পর আবার চেষ্টা হচ্ছে ({attempt}/3)...")
                            time.sleep(3)
                        else:
                            raise e

                parsed = json.loads(response.text.strip())
                actions = parsed.get("actions", [parsed] if "action" in parsed else [])

                img_b64 = base64.b64encode(screenshot_bytes).decode("utf-8")
                summary_text = " → ".join([f"[{a.get('action')}] {a.get('reason', '')}" for a in actions])
                send_live("browser", f"ধাপ {step}: {summary_text}", img_b64)

                for act in actions:
                    action = act.get("action")
                    reason = act.get("reason", "")
                    history.append(f"Step {step}: {action} ({reason})")

                    try:
                        if action == "done":
                            summary = act.get("summary", "কাজ সম্পন্ন হয়েছে।")
                            context.close()
                            send_final(f"✅ কাজ সম্পন্ন হয়েছে:\n{summary}")
                            return

                        elif action == "click":
                            page.locator(f'[data-ai-id="{act.get("id")}"]').first.click(timeout=6000)
                            page.wait_for_timeout(1000)

                        elif action == "click_xy":
                            page.mouse.click(act.get("x", 640), act.get("y", 400))
                            page.wait_for_timeout(800)

                        elif action == "drag_to_xy":
                            el = page.locator(f'[data-ai-id="{act.get("from_id")}"]').first
                            box = el.bounding_box()
                            if box:
                                start_x = box["x"] + box["width"] / 2
                                start_y = box["y"] + box["height"] / 2
                                to_x = act.get("to_x", 750)
                                to_y = act.get("to_y", 300)

                                page.mouse.move(start_x, start_y)
                                page.mouse.down()
                                page.mouse.move(to_x, to_y, steps=10)
                                page.wait_for_timeout(250)
                                page.mouse.up()
                                page.wait_for_timeout(1200)

                        elif action == "type":
                            loc = page.locator(f'[data-ai-id="{act.get("id")}"]').first
                            loc.click(timeout=6000)
                            loc.fill(act.get("text", ""))
                            if act.get("press_enter"):
                                page.keyboard.press("Enter")
                                page.wait_for_timeout(1000)
                            else:
                                page.wait_for_timeout(300)

                        elif action == "scroll":
                            delta = 600 if act.get("direction", "down") == "down" else -600
                            page.mouse.wheel(0, delta)
                            page.wait_for_timeout(600)

                        elif action == "wait":
                            page.wait_for_timeout(2000)

                    except Exception as step_err:
                        send_live("info", f"⚠️ ধাপ {step} এ সমস্যা: {str(step_err)[:80]}")
                        history.append(f"Step {step} FAILED: {str(step_err)[:60]}")
                        break

            context.close()
            send_final(f"⚠️ সর্বোচ্চ {max_steps} ধাপ শেষ হয়েছে।\n" + "\n".join(history[-10:]))

    except Exception as e:
        send_final(f"❌ ব্রাউজার এজেন্ট এরর: {e}")

if __name__ == "__main__":
    if len(sys.argv) >= 3:
        run_human_like_browser_task(sys.argv[1], sys.argv[2])