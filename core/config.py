import os
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
PRIMARY_MODEL = os.getenv("JARVIS_MODEL", "gemini-3.5-flash-lite").strip()

HOST = os.getenv("HOST", "0.0.0.0").strip()
PORT = int(os.getenv("PORT", "8000"))

# Security & Cross-Device Access
JARVIS_ACCESS_TOKEN = os.getenv("JARVIS_ACCESS_TOKEN", "").strip()
BRIDGE_SECRET = os.getenv("BRIDGE_SECRET", "").strip() or JARVIS_ACCESS_TOKEN
ALLOWED_ORIGINS = [
    o.strip()
    for o in os.getenv("ALLOWED_ORIGINS", "*").split(",")
    if o.strip()
]

# Local Device Bridge Fallback (true when running directly on your Windows PC)
ENABLE_LOCAL_FALLBACK = os.getenv("ENABLE_LOCAL_FALLBACK", "true").strip().lower() in (
    "1", "true", "yes", "on"
)

# Storage Paths (relative to project root, portable across OS)
MEMORY_FILE = os.path.abspath(os.getenv("MEMORY_FILE", os.path.join(BASE_DIR, "memory.json")))
VOICE_PROFILE_FILE = os.path.abspath(
    os.getenv("VOICE_PROFILE_FILE", os.path.join(BASE_DIR, "voice_profile.json"))
)
REMINDERS_FILE = os.path.abspath(
    os.getenv("REMINDERS_FILE", os.path.join(BASE_DIR, "reminders.json"))
)
BROWSER_PROFILE_DIR = os.path.abspath(
    os.getenv("BROWSER_PROFILE_DIR", os.path.join(BASE_DIR, "browser_profile"))
)
UPLOAD_DIR = os.path.abspath(
    os.getenv("UPLOAD_DIR", os.path.join(BASE_DIR, "temp_uploads"))
)
CREATED_SITES_DIR = os.path.abspath(
    os.getenv("CREATED_SITES_DIR", os.path.join(BASE_DIR, "created_sites"))
)
ELEMENTOR_TEMPLATES_DIR = os.path.abspath(
    os.getenv("ELEMENTOR_TEMPLATES_DIR", os.path.join(BASE_DIR, "elementor_templates"))
)

os.makedirs(UPLOAD_DIR, exist_ok=True)
LATEST_IMAGE_PATH = os.path.join(UPLOAD_DIR, "latest_upload.png")
