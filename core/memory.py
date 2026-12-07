import json
import os
import threading
from core.config import MEMORY_FILE
from live_bus import emit_event

_memory_lock = threading.Lock()


def load_all_memory() -> dict:
    with _memory_lock:
        if os.path.exists(MEMORY_FILE):
            try:
                with open(MEMORY_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    return data if isinstance(data, dict) else {}
            except Exception:
                return {}
        return {}


def _write_all_memory(data: dict) -> None:
    folder = os.path.dirname(MEMORY_FILE)
    if folder:
        os.makedirs(folder, exist_ok=True)
    with open(MEMORY_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def save_memory(key: str, value: str) -> str:
    """ইউজারের গুরুত্বপূর্ণ তথ্য (WP লগইন, সাইট লিংক, ক্লায়েন্ট ডিটেইলস, ব্যক্তিগত পছন্দ, নোট) স্থায়ীভাবে সেভ করে।"""
    clean_key = key.strip()
    if not clean_key:
        return "⚠️ মেমোরি সেভ করতে একটি key দিন।"
    emit_event("tool", f"🧠 মেমোরি সেভ হচ্ছে: {clean_key}")
    with _memory_lock:
        data = {}
        if os.path.exists(MEMORY_FILE):
            try:
                with open(MEMORY_FILE, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                    if isinstance(loaded, dict):
                        data = loaded
            except Exception:
                pass
        data[clean_key] = value
        _write_all_memory(data)
    return f"✅ মনে রাখা হয়েছে: {clean_key} = {value}"


def get_memory() -> str:
    """সেভ করা সব মেমোরি পড়ে দেয়।"""
    data = load_all_memory()
    return json.dumps(data, ensure_ascii=False, indent=2) if data else "কোনো মেমোরি নেই।"


def delete_memory(key: str) -> str:
    """নির্দিষ্ট একটি মেমোরি কী মুছে ফেলে।"""
    clean_key = key.strip()
    with _memory_lock:
        data = {}
        if os.path.exists(MEMORY_FILE):
            try:
                with open(MEMORY_FILE, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                    if isinstance(loaded, dict):
                        data = loaded
            except Exception:
                pass
        if clean_key in data:
            del data[clean_key]
            _write_all_memory(data)
            emit_event("info", f"🗑️ মেমোরি মুছে ফেলা হয়েছে: {clean_key}")
            return f"✅ '{clean_key}' মেমোরি থেকে মুছে ফেলা হয়েছে।"
        return f"⚠️ '{clean_key}' নামে কোনো মেমোরি পাওয়া যায়নি।"


def search_memory(query: str) -> str:
    """মেমোরিতে নির্দিষ্ট শব্দ বা নাম খুঁজে বের করে।"""
    q = query.strip().lower()
    data = load_all_memory()
    if not q:
        return get_memory()
    matches = {
        k: v
        for k, v in data.items()
        if q in str(k).lower() or q in str(v).lower()
    }
    return (
        json.dumps(matches, ensure_ascii=False, indent=2)
        if matches
        else f"'{query}' সম্পর্কিত কোনো মেমোরি পাওয়া যায়নি।"
    )
