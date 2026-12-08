"""
Jarvis Local Device Bridge (Standalone / Compiled Executable Ready)
Runs on any Windows PC without requiring Python or source code files.
Prompts once via a clean GUI for Server URL & Token (saved in %APPDATA%/JarvisBridge/config.json),
then connects outbound over WebSocket so Jarvis Cloud/PWA can control this PC.
"""
import asyncio
import base64
import json
import os
import platform
import random
import socket
import sys
import threading
import tkinter as tk
from tkinter import messagebox

from dotenv import load_dotenv
import websockets

import os_tools

load_dotenv()

CONFIG_DIR = os.path.join(os.getenv("APPDATA") or os.path.expanduser("~"), "JarvisBridge")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")

TOOL_DISPATCH = {
    "open_pc_app": os_tools.open_pc_app,
    "send_whatsapp_message": os_tools.send_whatsapp_message,
    "make_whatsapp_call": os_tools.make_whatsapp_call,
    "play_youtube": os_tools.play_youtube,
    "control_volume": os_tools.control_volume,
    "control_media": os_tools.control_media,
    "show_pc_alert": os_tools.show_pc_alert,
    "take_pc_screenshot": os_tools.take_pc_screenshot,
    "list_open_windows": os_tools.list_open_windows,
    "focus_window": os_tools.focus_window,
    "pc_mouse_click": os_tools.pc_mouse_click,
    "pc_keyboard_type": os_tools.pc_keyboard_type,
    "pc_hotkey": os_tools.pc_hotkey,
    "pc_quick_action": os_tools.pc_quick_action,
}


def _gen_pairing_code() -> str:
    return str(random.randint(100000, 999999))


def load_bridge_config() -> dict:
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict) and data.get("server_url"):
                    if not data.get("pairing_code"):
                        data["pairing_code"] = _gen_pairing_code()
                        save_bridge_config(data)
                    return data
        except Exception:
            pass
    env_url = os.getenv("JARVIS_BRIDGE_URL", "").strip()
    if env_url:
        return {
            "server_url": env_url,
            "token": os.getenv("BRIDGE_SECRET", "").strip() or os.getenv("JARVIS_ACCESS_TOKEN", "").strip(),
            "device_name": os.getenv("DEVICE_NAME", socket.gethostname()).strip(),
            "pairing_code": os.getenv("BRIDGE_PAIRING_CODE", "").strip() or _gen_pairing_code(),
        }
    return {}


def save_bridge_config(cfg: dict) -> None:
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def prompt_config_gui(existing: dict = None) -> dict:
    existing = existing or {}
    result = {}

    root = tk.Tk()
    root.title("JARVIS // PC Connector Setup")
    root.geometry("430x290")
    root.configure(bg="#040911")
    root.resizable(False, False)

    tk.Label(
        root, text="JARVIS PC CONNECTOR", font=("Segoe UI", 13, "bold"),
        fg="#00f0ff", bg="#040911"
    ).pack(pady=(14, 4))
    tk.Label(
        root, text="Connect this Windows PC to your Jarvis Cloud / PWA",
        font=("Segoe UI", 9), fg="#7a94b0", bg="#040911"
    ).pack(pady=(0, 10))

    frame = tk.Frame(root, bg="#040911")
    frame.pack(padx=20, fill="x")

    tk.Label(frame, text="Jarvis Server WebSocket URL:", fg="#e2f1ff", bg="#040911", anchor="w").pack(fill="x")
    url_var = tk.StringVar(value=existing.get("server_url", "ws://127.0.0.1:8000/ws/bridge"))
    tk.Entry(frame, textvariable=url_var, bg="#071322", fg="#e2f1ff", insertbackground="#00f0ff").pack(fill="x", pady=(2, 8))

    tk.Label(frame, text="Access Token (optional):", fg="#e2f1ff", bg="#040911", anchor="w").pack(fill="x")
    tok_var = tk.StringVar(value=existing.get("token", ""))
    tk.Entry(frame, textvariable=tok_var, show="*", bg="#071322", fg="#e2f1ff", insertbackground="#00f0ff").pack(fill="x", pady=(2, 8))

    tk.Label(frame, text="Device Name:", fg="#e2f1ff", bg="#040911", anchor="w").pack(fill="x")
    dev_var = tk.StringVar(value=existing.get("device_name", socket.gethostname()))
    tk.Entry(frame, textvariable=dev_var, bg="#071322", fg="#e2f1ff", insertbackground="#00f0ff").pack(fill="x", pady=(2, 12))

    def on_save():
        u = url_var.get().strip()
        if not u.startswith(("ws://", "wss://")):
            messagebox.showerror("Invalid URL", "URL must start with ws:// or wss://")
            return
        result["server_url"] = u
        result["token"] = tok_var.get().strip()
        result["device_name"] = dev_var.get().strip() or socket.gethostname()
        result["pairing_code"] = existing.get("pairing_code") or _gen_pairing_code()
        save_bridge_config(result)
        root.destroy()

    tk.Button(
        root, text="Save & Connect", command=on_save,
        bg="#00f0ff", fg="#040911", font=("Segoe UI", 10, "bold"),
        relief="flat", padx=18, pady=6, cursor="hand2"
    ).pack()

    root.mainloop()
    return result


def _run_tool(tool_name: str, args: dict) -> dict:
    fn = TOOL_DISPATCH.get(tool_name)
    if not fn:
        return {"output": f"⚠️ Unknown bridge tool: {tool_name}"}
    output = fn(**(args or {}))
    payload = {"output": output}

    if tool_name == "take_pc_screenshot" and isinstance(output, str) and ":" in output:
        try:
            path = output.split(": ", 1)[-1].strip()
            if os.path.exists(path):
                with open(path, "rb") as f:
                    payload["image"] = base64.b64encode(f.read()).decode("utf-8")
                payload["message"] = f"📸 Remote PC Screenshot ({socket.gethostname()})"
        except Exception:
            pass
    return payload


async def bridge_loop(cfg: dict, status_cb=None):
    url = cfg["server_url"]
    token = cfg.get("token", "")
    device_name = cfg.get("device_name", socket.gethostname())
    headers = {"Authorization": f"Bearer {token}"} if token else {}

    while True:
        try:
            if status_cb:
                status_cb(f"🔗 Connecting to {url}...")
            async with websockets.connect(url, additional_headers=headers, ping_interval=20, ping_timeout=20) as ws:
                await ws.send(json.dumps({
                    "type": "register",
                    "device_id": device_name,
                    "device_name": device_name,
                    "platform": platform.system(),
                    "pairing_code": cfg.get("pairing_code", ""),
                    "capabilities": list(TOOL_DISPATCH.keys()),
                }))
                if status_cb:
                    status_cb(f"✅ CONNECTED ({device_name}) — Ready for remote commands!")

                async for raw in ws:
                    msg = json.loads(raw)
                    if msg.get("type") == "tool_call":
                        req_id = msg.get("request_id")
                        tool_name = msg.get("tool")
                        args = msg.get("args") or {}
                        if status_cb:
                            status_cb(f"⚡ Running: {tool_name}")
                        try:
                            result = await asyncio.to_thread(_run_tool, tool_name, args)
                        except Exception as e:
                            result = {"output": f"❌ Bridge tool error: {e}"}
                        await ws.send(json.dumps({
                            "type": "tool_result",
                            "request_id": req_id,
                            "result": result,
                        }))
                        if status_cb:
                            status_cb(f"✅ CONNECTED ({device_name}) — Ready")
        except Exception as e:
            if status_cb:
                status_cb(f"⚠️ Disconnected ({str(e)[:45]}). Retrying in 4s...")
            await asyncio.sleep(4)


def run_with_status_window(cfg: dict):
    win = tk.Tk()
    win.title("JARVIS // PC Connector Active")
    win.geometry("430x195")
    win.configure(bg="#040911")
    win.resizable(False, False)

    tk.Label(
        win, text=f"JARVIS PC CONNECTOR // {cfg.get('device_name', 'PC')}",
        font=("Segoe UI", 11, "bold"), fg="#00f0ff", bg="#040911"
    ).pack(pady=(12, 4))

    tk.Label(
        win, text=f"🔑 Pairing Code: {cfg.get('pairing_code', '------')}",
        font=("Consolas", 14, "bold"), fg="#ff9f1c", bg="#071322", padx=12, pady=4
    ).pack(pady=(2, 6))

    status_var = tk.StringVar(value="Starting...")
    tk.Label(
        win, textvariable=status_var, font=("Segoe UI", 9),
        fg="#10f981", bg="#040911", wraplength=390
    ).pack(pady=6)

    def update_status(text: str):
        try:
            win.after(0, lambda: status_var.set(text))
        except Exception:
            pass

    def reconfigure():
        new_cfg = prompt_config_gui(cfg)
        if new_cfg:
            messagebox.showinfo("Saved", "Settings saved! Restart JarvisBridge to apply.")

    btn_row = tk.Frame(win, bg="#040911")
    btn_row.pack(pady=10)
    tk.Button(
        btn_row, text="⚙️ Settings", command=reconfigure,
        bg="#0b1a2c", fg="#e2f1ff", relief="flat", padx=12, pady=4
    ).pack(side="left", padx=6)
    tk.Button(
        btn_row, text="Minimize", command=win.iconify,
        bg="#0b1a2c", fg="#00f0ff", relief="flat", padx=12, pady=4
    ).pack(side="left", padx=6)

    threading.Thread(
        target=lambda: asyncio.run(bridge_loop(cfg, update_status)),
        daemon=True,
    ).start()

    win.mainloop()


if __name__ == "__main__":
    try:
        config = load_bridge_config()
        if not config:
            config = prompt_config_gui()
        if not config or not config.get("server_url"):
            sys.exit(0)
        run_with_status_window(config)
    except KeyboardInterrupt:
        sys.exit(0)
    except Exception as exc:
        try:
            messagebox.showerror("JarvisBridge Error", str(exc))
        except Exception:
            pass
        sys.exit(1)
