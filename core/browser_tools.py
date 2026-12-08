import base64
import threading
from typing import Optional

from core.config import BROWSER_PROFILE_DIR
from core.safety import approval_manager
from live_bus import emit_event


class BrowserController:
    """Multi-tab Playwright browser automation controller."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pw = None
        self._context = None
        self._pages: dict[str, object] = {}

    def _ensure_browser(self):
        if self._context is not None:
            return
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        self._context = self._pw.chromium.launch_persistent_context(
            user_data_dir=BROWSER_PROFILE_DIR,
            headless=True,
            viewport={"width": 1280, "height": 800},
        )
        if self._context.pages:
            self._pages["tab1"] = self._context.pages[0]

    def _get_page(self, tab_id: str = "tab1"):
        self._ensure_browser()
        if tab_id not in self._pages or self._pages[tab_id].is_closed():
            self._pages[tab_id] = self._context.new_page()
        return self._pages[tab_id]

    def open_url(self, url: str, tab_id: str = "tab1") -> str:
        with self._lock:
            if not url.startswith(("http://", "https://")):
                url = "https://" + url
            emit_event("browser", f"🌐 ব্রাউজার ওপেন হচ্ছে ({tab_id}): {url}")
            page = self._get_page(tab_id)
            page.goto(url, timeout=30000, wait_until="domcontentloaded")
            page.wait_for_timeout(1000)
            shot = base64.b64encode(page.screenshot(type="jpeg", quality=60)).decode("utf-8")
            emit_event("browser", f"📸 লোড হয়েছে: {page.title()}", shot)
            return f"✅ '{page.title()}' ({url}) ট্যাব '{tab_id}'-এ লোড হয়েছে।"

    def click(self, selector: str, tab_id: str = "tab1", sensitive: bool = False) -> str:
        with self._lock:
            if sensitive:
                if not approval_manager.request_approval("browser_click", f"Click sensitive element '{selector}' on {tab_id}"):
                    return "⛔ ইউজার সেন্সিটিভ বাটনে ক্লিক করার অনুমতি দেয়নি।"
            page = self._get_page(tab_id)
            page.locator(selector).first.click(timeout=8000)
            page.wait_for_timeout(800)
            shot = base64.b64encode(page.screenshot(type="jpeg", quality=60)).decode("utf-8")
            emit_event("browser", f"🖱️ ক্লিক: {selector}", shot)
            return f"✅ '{selector}' ক্লিক করা হয়েছে।"

    def type_text(self, selector: str, text: str, submit: bool = False, tab_id: str = "tab1") -> str:
        with self._lock:
            if submit:
                if not approval_manager.request_approval("browser_submit", f"Submit form via '{selector}' on {tab_id}"):
                    return "⛔ ইউজার ফর্ম সাবমিট করার অনুমতি দেয়নি।"
            page = self._get_page(tab_id)
            loc = page.locator(selector).first
            loc.fill(text, timeout=8000)
            if submit:
                loc.press("Enter")
                page.wait_for_timeout(1200)
            shot = base64.b64encode(page.screenshot(type="jpeg", quality=60)).decode("utf-8")
            emit_event("browser", f"⌨️ টাইপ করা হয়েছে: {selector}", shot)
            return f"✅ '{selector}'-এ টেক্সট দেওয়া হয়েছে।"

    def inspect(self, tab_id: str = "tab1") -> str:
        with self._lock:
            page = self._get_page(tab_id)
            shot = base64.b64encode(page.screenshot(type="jpeg", quality=60)).decode("utf-8")
            emit_event("browser", f"🔍 ইনস্পেক্ট: {page.title()}", shot)
            text = page.inner_text("body")[:3000]
            return f"Title: {page.title()}\nURL: {page.url}\n\nContent:\n{text}"

    def list_tabs(self) -> str:
        with self._lock:
            active = [f"{tid}: {p.url}" for tid, p in self._pages.items() if not p.is_closed()]
            return "\n".join(active) if active else "কোনো ব্রাউজার ট্যাব খোলা নেই।"

    def close_tab(self, tab_id: str = "tab1") -> str:
        with self._lock:
            p = self._pages.pop(tab_id, None)
            if p and not p.is_closed():
                p.close()
                return f"✅ ট্যাব '{tab_id}' বন্ধ করা হয়েছে।"
            return f"⚠️ ট্যাব '{tab_id}' পাওয়া যায়নি।"


browser_ctrl = BrowserController()


def browser_open(url: str, tab_id: str = "tab1") -> str:
    """রিয়েল ব্রাউজারে যেকোনো ওয়েবসাইট ওপেন করে ও স্ক্রিনশট নেয় (মাল্টি-ট্যাব সাপোর্ট)।"""
    try:
        return browser_ctrl.open_url(url, tab_id=tab_id)
    except Exception as e:
        return f"❌ ব্রাউজার ওপেন এরর: {e}"


def browser_click(selector: str, tab_id: str = "tab1", sensitive: bool = False) -> str:
    """ওয়েবপেজের বাটন বা লিংকে ক্লিক করে (sensitive=True হলে অনুমতি নেয়)।"""
    try:
        return browser_ctrl.click(selector, tab_id=tab_id, sensitive=sensitive)
    except Exception as e:
        return f"❌ ব্রাউজার ক্লিক এরর: {e}"


def browser_type(selector: str, text: str, submit: bool = False, tab_id: str = "tab1") -> str:
    """ফর্ম বা ইনপুট বক্সে লেখা দেয় (submit=True হলে অনুমোদন নেয়)।"""
    try:
        return browser_ctrl.type_text(selector, text, submit=submit, tab_id=tab_id)
    except Exception as e:
        return f"❌ ব্রাউজার টাইপ এরর: {e}"


def browser_inspect(tab_id: str = "tab1") -> str:
    """বর্তমান পেজের স্ক্রিনশট ও টেক্সট কনটেন্ট যাচাই করে।"""
    try:
        return browser_ctrl.inspect(tab_id=tab_id)
    except Exception as e:
        return f"❌ ব্রাউজার ইনস্পেক্ট এরর: {e}"


def browser_tabs() -> str:
    """খোলা থাকা সব ব্রাউজার ট্যাবের তালিকা দেয়।"""
    return browser_ctrl.list_tabs()
