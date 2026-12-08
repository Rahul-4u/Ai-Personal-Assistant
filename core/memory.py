import json
from core.database import db_delete_memory, db_get_all_memories, db_save_memory, db_search_memories
from live_bus import emit_event


def load_all_memory() -> dict:
    return db_get_all_memories()


def save_memory(key: str, value: str, scope: str = "global", category: str = "general") -> str:
    """ইউজারের গুরুত্বপূর্ণ তথ্য, প্রজেক্ট নলেজ ও পছন্দ স্থায়ীভাবে SQLite ডাটাবেজে সেভ করে।"""
    clean_key = key.strip()
    if not clean_key:
        return "⚠️ মেমোরি সেভ করতে একটি key দিন।"
    emit_event("tool", f"🧠 মেমোরি সেভ হচ্ছে: {clean_key}")
    db_save_memory(clean_key, value, scope=scope, category=category)
    return f"✅ মনে রাখা হয়েছে: {clean_key} = {value}"


def get_memory() -> str:
    """সেভ করা সব মেমোরি পড়ে দেয়।"""
    data = load_all_memory()
    return json.dumps(data, ensure_ascii=False, indent=2) if data else "কোনো মেমোরি নেই।"


def delete_memory(key: str) -> str:
    """নির্দিষ্ট একটি মেমোরি কী মুছে ফেলে।"""
    clean_key = key.strip()
    if db_delete_memory(clean_key):
        emit_event("info", f"🗑️ মেমোরি মুছে ফেলা হয়েছে: {clean_key}")
        return f"✅ '{clean_key}' মেমোরি থেকে মুছে ফেলা হয়েছে।"
    return f"⚠️ '{clean_key}' নামে কোনো মেমোরি পাওয়া যায়নি।"


def search_memory(query: str) -> str:
    """মেমোরিতে নির্দিষ্ট শব্দ বা নাম খুঁজে বের করে।"""
    q = query.strip()
    if not q:
        return get_memory()
    matches = db_search_memories(q)
    return (
        json.dumps(matches, ensure_ascii=False, indent=2)
        if matches
        else f"'{query}' সম্পর্কিত কোনো মেমোরি পাওয়া যায়নি।"
    )
