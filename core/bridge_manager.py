import asyncio
import platform
import time
import uuid
from typing import Any, Optional
from fastapi import WebSocket

from core.config import ENABLE_LOCAL_FALLBACK
from live_bus import emit_event


class BridgeManager:
    """Manages connected Local Device Bridges over WebSocket with optional local PC fallback."""

    def __init__(self) -> None:
        self._bridges: dict[str, dict[str, Any]] = {}
        self._pending: dict[str, asyncio.Future] = {}
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def set_event_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def register(self, device_id: str, websocket: WebSocket, meta: dict) -> None:
        self._bridges[device_id] = {
            "ws": websocket,
            "device_name": meta.get("device_name", device_id),
            "platform": meta.get("platform", "unknown"),
            "capabilities": meta.get("capabilities", []),
            "pairing_code": str(meta.get("pairing_code", "")).strip(),
            "connected_at": time.time(),
        }
        emit_event("success", f"🔗 Local Device Bridge connected: {meta.get('device_name', device_id)}")

    def find_by_pairing_code(self, code: str) -> Optional[dict]:
        clean = (code or "").strip()
        if not clean:
            return None
        for did, info in self._bridges.items():
            if info.get("pairing_code") == clean:
                return {"device_id": did, "device_name": info["device_name"], "platform": info["platform"]}
        return None

    def unregister(self, device_id: str) -> None:
        info = self._bridges.pop(device_id, None)
        if info:
            emit_event("info", f"🔌 Local Device Bridge disconnected: {info.get('device_name', device_id)}")

    def resolve_response(self, request_id: str, result: Any) -> None:
        fut = self._pending.pop(request_id, None)
        if fut and not fut.done():
            fut.set_result(result)

    def get_status(self) -> dict:
        connected = [
            {
                "device_id": did,
                "device_name": info["device_name"],
                "platform": info["platform"],
                "capabilities": info["capabilities"],
                "connected_at": info["connected_at"],
            }
            for did, info in self._bridges.items()
        ]
        local_available = ENABLE_LOCAL_FALLBACK and platform.system().lower() == "windows"
        mode = "REMOTE-BRIDGE" if connected else ("LOCAL-DIRECT" if local_available else "CLOUD-ONLY")
        return {
            "mode": mode,
            "connected_bridges": connected,
            "local_fallback_available": local_available,
        }

    def _pick_bridge(self) -> Optional[tuple[str, dict[str, Any]]]:
        if not self._bridges:
            return None
        did = next(iter(self._bridges))
        return did, self._bridges[did]

    async def _send_to_bridge_async(self, tool_name: str, args: dict, timeout: float = 35.0) -> str:
        picked = self._pick_bridge()
        if not picked:
            raise RuntimeError("NO_BRIDGE_CONNECTED")
        did, info = picked
        ws: WebSocket = info["ws"]
        req_id = str(uuid.uuid4())
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._pending[req_id] = fut

        try:
            await ws.send_json({
                "type": "tool_call",
                "request_id": req_id,
                "tool": tool_name,
                "args": args,
            })
            result = await asyncio.wait_for(fut, timeout=timeout)
            if isinstance(result, dict):
                if result.get("image"):
                    emit_event("browser", result.get("message", "📸 Remote device capture"), result["image"])
                return str(result.get("output", result.get("message", "Done.")))
            return str(result)
        except asyncio.TimeoutError:
            self._pending.pop(req_id, None)
            return f"⏱️ Local Device Bridge ({info['device_name']}) timed out executing `{tool_name}`."
        except Exception as e:
            self._pending.pop(req_id, None)
            return f"❌ Bridge error ({info['device_name']}): {e}"

    def execute_device_tool(self, tool_name: str, args: dict, local_fn=None) -> str:
        """
        Executes a device-specific tool.
        1. If a remote Local Device Bridge is connected via WebSocket, dispatches to it.
        2. Otherwise, if local Windows fallback is enabled and `local_fn` is provided, runs locally.
        3. Otherwise returns a clear cloud-mode guidance message.
        """
        if self._bridges and self._loop and self._loop.is_running():
            try:
                future = asyncio.run_coroutine_threadsafe(
                    self._send_to_bridge_async(tool_name, args),
                    self._loop,
                )
                return future.result(timeout=40.0)
            except Exception as e:
                return f"❌ Remote bridge execution failed: {e}"

        if ENABLE_LOCAL_FALLBACK and platform.system().lower() == "windows" and local_fn is not None:
            return local_fn(**args)

        return (
            f"⚠️ '{tool_name}' একটি Local Device অ্যাকশন, কিন্তু কোনো PC/Device Bridge কানেক্টেড নেই। "
            f"আপনার পিসিতে `local_bridge.py` চালু করলে মোবাইল থেকেও এই কমান্ডটি চলবে।"
        )


bridge_manager = BridgeManager()
