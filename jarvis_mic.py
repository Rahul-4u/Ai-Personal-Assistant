import os
import time
import tempfile
import requests
from voice_engine import record_until_enter, speak

VOICE_API_URL = "http://127.0.0.1:8000/api/voice"

print("⚡ Jarvis Turbo Voice Mode চালু হয়েছে! (বন্ধ করতে Ctrl+C)")
speak("Jarvis ready.", blocking=True)

while True:
    input("\n🎙️ কথা বলতে Enter চাপুন...")
    tmp_wav = os.path.join(tempfile.gettempdir(), f"jarvis_fast_{int(time.time()*1000)}.wav")
    try:
        record_until_enter(tmp_wav)
        if not os.path.exists(tmp_wav) or os.path.getsize(tmp_wav) < 1000:
            continue

        print("⚡ প্রসেস হচ্ছে...")
        with open(tmp_wav, "rb") as f:
            res = requests.post(VOICE_API_URL, files={"audio": ("cmd.wav", f, "audio/wav")}, timeout=60)
        reply = res.json().get("reply", "Done.")
        print(f"🤖 Jarvis: {reply}")
    except Exception as e:
        print(f"❌ এরর: {e}")
    finally:
        if os.path.exists(tmp_wav):
            try:
                os.remove(tmp_wav)
            except Exception:
                pass