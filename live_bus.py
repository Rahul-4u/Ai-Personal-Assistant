import queue
import json

subscribers = []

def emit_event(event_type: str, message: str, image_b64: str = None):
    """এজেন্টের প্রতিটি লাইভ স্টেপ এবং স্ক্রিনশট ড্যাশবোর্ডে পাঠায়।"""
    payload = json.dumps(
        {"type": event_type, "message": message, "image": image_b64},
        ensure_ascii=False
    )
    for q in list(subscribers):
        try:
            q.put_nowait(payload)
        except Exception:
            pass