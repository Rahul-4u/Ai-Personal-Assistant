import os
import re
import subprocess
from typing import Optional

from core.config import COMMAND_TIMEOUT, WORKSPACE_ROOT
from core.logger import get_logger
from core.safety import approval_manager
from live_bus import emit_event

log = get_logger("terminal")

DANGEROUS_PATTERNS = [
    r"\brm\s+-rf\b",
    r"\bdel\s+/[sqf]",
    r"\brmdir\s+/s",
    r"\bformat\b",
    r"\bshutdown\b",
    r"\bmkfs\b",
    r"\breg\s+delete\b",
    r"\bdiskpart\b",
    r"\bremove-item\b.*-recurse",
]


def is_dangerous_command(command: str) -> bool:
    low = command.lower().strip()
    return any(re.search(pat, low) for pat in DANGEROUS_PATTERNS)


def run_dev_command(command: str, cwd: Optional[str] = None) -> str:
    """টার্মিনাল কমান্ড চালায় (বিপজ্জনক কমান্ডে ইউজারের অনুমতি নেয় এবং আউটপুট যাচাই করে)।"""
    cmd = (command or "").strip()
    if not cmd:
        return "⚠️ কোনো কমান্ড দেওয়া হয়নি।"

    if is_dangerous_command(cmd):
        if not approval_manager.request_approval("terminal_command", f"Execute dangerous command: {cmd}"):
            emit_event("info", f"⛔ বিপজ্জনক কমান্ড ব্লক করা হয়েছে: {cmd}")
            return "⛔ নিরাপত্তার কারণে কমান্ডটি চালানোর অনুমতি দেওয়া হয়নি।"

    work_dir = os.path.abspath(cwd or WORKSPACE_ROOT)
    emit_event("tool", f"💻 টার্মিনাল চলছে: {cmd}")
    log.info("Running command in %s: %s", work_dir, cmd)

    try:
        result = subprocess.run(
            cmd,
            shell=True,
            cwd=work_dir,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=COMMAND_TIMEOUT,
        )
        out = (result.stdout or "").strip()
        err = (result.stderr or "").strip()
        combined = "\n".join(x for x in (out, err) if x)
        status_icon = "✅" if result.returncode == 0 else f"❌ (Exit {result.returncode})"
        emit_event("success" if result.returncode == 0 else "info", f"{status_icon} কমান্ড শেষ: {cmd}")
        return f"[Exit Code: {result.returncode}]\n{combined[:8000] or '(no output)'}"
    except subprocess.TimeoutExpired:
        return f"⏱️ কমান্ড {COMMAND_TIMEOUT} সেকেন্ডের বেশি সময় নেওয়ায় টাইমআউট হয়েছে।"
    except Exception as e:
        return f"❌ কমান্ড এরর: {e}"


def run_tests(test_command: str = "pytest -q") -> str:
    """প্রজেক্টের অটোমেটেড টেস্ট চালিয়ে ফলাফল যাচাই করে।"""
    emit_event("tool", f"🧪 টেস্ট চলছে: {test_command}")
    return run_dev_command(test_command)
