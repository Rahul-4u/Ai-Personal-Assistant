import threading
import time
import uuid
from typing import Optional

from live_bus import emit_event


class TaskController:
    """Controls stop/pause/resume state for the active autonomous agent run."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stopped = False
        self._paused = False
        self._active = False
        self._current_goal = ""

    def start(self, goal: str) -> None:
        with self._lock:
            self._stopped = False
            self._paused = False
            self._active = True
            self._current_goal = goal

    def finish(self) -> None:
        with self._lock:
            self._active = False
            self._paused = False

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            self._paused = False
        emit_event("info", "⏹️ টাস্ক থামানোর নির্দেশ দেওয়া হয়েছে।")

    def pause(self) -> None:
        with self._lock:
            self._paused = True
        emit_event("info", "⏸️ টাস্ক সাময়িকভাবে বিরতি (Paused) দেওয়া হয়েছে।")

    def resume(self) -> None:
        with self._lock:
            self._paused = False
        emit_event("info", "▶️ টাস্ক আবার চালু (Resumed) করা হয়েছে।")

    def is_stopped(self) -> bool:
        with self._lock:
            return self._stopped

    def wait_if_paused(self) -> bool:
        """Blocks while paused; returns False if stopped during pause."""
        while True:
            with self._lock:
                if self._stopped:
                    return False
                if not self._paused:
                    return True
            time.sleep(0.2)

    def status(self) -> dict:
        with self._lock:
            return {
                "active": self._active,
                "paused": self._paused,
                "stopped": self._stopped,
                "goal": self._current_goal,
            }


class ApprovalManager:
    """Human-in-the-loop permission gate for sensitive file, terminal, and browser actions."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: dict[str, dict] = {}
        self.auto_approve_for_tests = False

    def request_approval(self, action_type: str, detail: str, timeout: float = 60.0) -> bool:
        if self.auto_approve_for_tests:
            return True

        req_id = str(uuid.uuid4())[:8]
        ev = threading.Event()
        with self._lock:
            self._pending[req_id] = {
                "id": req_id,
                "action_type": action_type,
                "detail": detail,
                "event": ev,
                "approved": False,
                "created_at": time.time(),
            }

        emit_event("approval", json_msg := f"🔐 অনুমোদন প্রয়োজন ({action_type}): {detail}", None)
        # Also emit structured approval payload on live_bus
        from live_bus import subscribers
        import json
        payload = json.dumps({
            "type": "approval_request",
            "id": req_id,
            "action_type": action_type,
            "detail": detail,
            "message": json_msg,
        }, ensure_ascii=False)
        for q in list(subscribers):
            try:
                q.put_nowait(payload)
            except Exception:
                pass

        triggered = ev.wait(timeout=timeout)
        with self._lock:
            item = self._pending.pop(req_id, None)
        return bool(triggered and item and item.get("approved"))

    def resolve(self, req_id: str, approved: bool) -> bool:
        with self._lock:
            item = self._pending.get(req_id)
            if not item:
                return False
            item["approved"] = bool(approved)
            item["event"].set()
            return True

    def list_pending(self) -> list[dict]:
        with self._lock:
            return [
                {
                    "id": v["id"],
                    "action_type": v["action_type"],
                    "detail": v["detail"],
                    "created_at": v["created_at"],
                }
                for v in self._pending.values()
            ]


task_controller = TaskController()
approval_manager = ApprovalManager()
