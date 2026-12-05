import os
import re
import time
import wave
import math
import struct
import ctypes
import asyncio
import tempfile
import threading
import edge_tts
from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv()
_stt_client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
STT_MODEL = "gemini-3.5-flash-lite"

_speak_lock = threading.Lock()

def _clean_text_for_speech(text: str) -> str:
    """কোড ব্লক, লিংক ও মার্কডাউন বাদ দিয়ে শুধু বলার মতো অংশ পরিষ্কার করে।"""
    text = re.sub(r"```[\s\S]*?```", " Code generated. ", text)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"[*_#`~>|]", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:450]

def _pick_voice(text: str) -> str:
    """বাংলা অক্ষর থাকলে বাংলা ভয়েস, আর ইংরেজি হলে Jarvis-স্টাইল ইংরেজি ভয়েস বেছে নেয়।"""
    bn_chars = re.findall(r"[\u0980-\u09FF]", text)
    if len(bn_chars) >= 3:
        return "bn-BD-PradeepNeural"   # বাংলা (মেয়ে কণ্ঠ চাইলে: bn-BD-NabanitaNeural)
    return "en-GB-RyanNeural"          # ইংরেজি Jarvis কণ্ঠ (US চাইলে: en-US-GuyNeural)

def _play_mp3_windows(filepath: str):
    """Windows-এর নিজস্ব অডিও ইঞ্জিন (winmm) দিয়ে pygame ছাড়াই MP3 চালায়।"""
    mci = ctypes.windll.winmm.mciSendStringW
    alias = f"jarvis_{int(time.time() * 1000)}"
    mci(f'open "{filepath}" type mpegvideo alias {alias}', None, 0, None)
    mci(f'play {alias} wait', None, 0, None)
    mci(f'close {alias}', None, 0, None)

def _record_wav_windows(filepath: str, duration: int = 5):
    """Windows winmm দিয়ে নির্দিষ্ট সময় পর্যন্ত মাইক্রোফোন থেকে WAV রেকর্ড করে।"""
    mci = ctypes.windll.winmm.mciSendStringW
    alias = f"rec_{int(time.time() * 1000)}"
    mci(f"open new type waveaudio alias {alias}", None, 0, None)
    mci(f"set {alias} bitspersample 16", None, 0, None)
    mci(f"set {alias} channels 1", None, 0, None)
    mci(f"set {alias} samplespersec 16000", None, 0, None)
    mci(f"set {alias} alignment 2", None, 0, None)
    mci(f"set {alias} bytespersec 32000", None, 0, None)
    mci(f"record {alias}", None, 0, None)
    time.sleep(duration)
    mci(f"stop {alias}", None, 0, None)
    mci(f'save {alias} "{filepath}"', None, 0, None)
    mci(f"close {alias}", None, 0, None)

def record_until_enter(filepath: str):
    """টার্বো মোড: কথা শেষ হওয়া মাত্র Enter চাপলেই রেকর্ডিং থেমে সাথে সাথে প্রসেস শুরু হবে।"""
    mci = ctypes.windll.winmm.mciSendStringW
    alias = f"rec_{int(time.time() * 1000)}"
    mci(f"open new type waveaudio alias {alias}", None, 0, None)
    mci(f"set {alias} bitspersample 16", None, 0, None)
    mci(f"set {alias} channels 1", None, 0, None)
    mci(f"set {alias} samplespersec 16000", None, 0, None)
    mci(f"set {alias} alignment 2", None, 0, None)
    mci(f"set {alias} bytespersec 32000", None, 0, None)
    mci(f"record {alias}", None, 0, None)
    input("🔴 বলুন... (কথা শেষ হলেই Enter চাপুন) ")
    mci(f"stop {alias}", None, 0, None)
    mci(f'save {alias} "{filepath}"', None, 0, None)
    mci(f"close {alias}", None, 0, None)

def _has_speech(filepath: str, threshold: int = 250) -> bool:
    """মাইক্রোফোনে আসলেই কথা বলা হয়েছে কি না চেক করে (চুপ থাকলে API কল বাঁচায়)।"""
    try:
        with wave.open(filepath, "rb") as wf:
            frames = wf.readframes(wf.getnframes())
        if len(frames) < 200:
            return False
        samples = struct.unpack(f"<{len(frames) // 2}h", frames)[::10]
        rms = math.sqrt(sum(s * s for s in samples) / len(samples))
        return rms > threshold
    except Exception:
        return True

def speak(text: str, voice: str = None, blocking: bool = False):
    """অটোমেটিক বাংলা বা ইংরেজি ভয়েস বেছে নিয়ে ন্যাচারাল কণ্ঠে কথা বলে।"""
    clean = _clean_text_for_speech(text)
    if not clean:
        return
    chosen_voice = voice or _pick_voice(clean)

    def _run():
        with _speak_lock:
            tmp_path = os.path.join(tempfile.gettempdir(), f"jarvis_{int(time.time()*1000)}.mp3")
            try:
                asyncio.run(edge_tts.Communicate(clean, chosen_voice).save(tmp_path))
                _play_mp3_windows(tmp_path)
            except Exception as e:
                print(f"Voice output error: {e}")
            finally:
                if os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except Exception:
                        pass

    if blocking:
        _run()
    else:
        threading.Thread(target=_run, daemon=True).start()

def listen_from_mic(lang: str = "auto", duration: int = 5) -> str:
    """বাংলা, ইংরেজি ও বাংলিশ—যেকোনো ভাষার কথা শুনে নির্ভুল টেক্সটে রূপান্তর করে।"""
    tmp_wav = os.path.join(tempfile.gettempdir(), f"jarvis_in_{int(time.time()*1000)}.wav")
    try:
        _record_wav_windows(tmp_wav, duration=duration)
        if not os.path.exists(tmp_wav) or not _has_speech(tmp_wav):
            return ""

        with open(tmp_wav, "rb") as f:
            wav_bytes = f.read()

        prompt = (
            "Transcribe the spoken audio accurately in its original language "
            "(English, Bengali, or mixed Banglish). Output ONLY the transcribed text. "
            "If there is no clear human speech or only background noise, output strictly: NONE"
        )
        res = _stt_client.models.generate_content(
            model=STT_MODEL,
            contents=[prompt, types.Part.from_bytes(data=wav_bytes, mime_type="audio/wav")],
            config=types.GenerateContentConfig(temperature=0.0),
        )
        heard = (res.text or "").strip()
        if not heard or heard.upper() == "NONE":
            return ""
        return heard
    except Exception as e:
        print(f"Mic error: {e}")
        return ""
    finally:
        if os.path.exists(tmp_wav):
            try:
                os.remove(tmp_wav)
            except Exception:
                pass