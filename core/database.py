import json
import os
import sqlite3
import threading
import time
import uuid
from typing import Optional

from core.config import DB_PATH, MEMORY_FILE, WORKSPACE_ROOT

_db_lock = threading.Lock()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with _db_lock:
        conn = _connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    provider TEXT DEFAULT 'gemini',
                    model TEXT DEFAULT 'gemini-3.5-flash-lite',
                    workspace TEXT DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    agent_name TEXT DEFAULT 'orchestrator',
                    created_at REAL NOT NULL,
                    FOREIGN KEY(conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS memories (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    scope TEXT DEFAULT 'global',
                    category TEXT DEFAULT 'general',
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS task_history (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT,
                    goal TEXT NOT NULL,
                    agent_used TEXT,
                    status TEXT NOT NULL,
                    summary TEXT,
                    created_at REAL NOT NULL,
                    finished_at REAL
                );

                CREATE TABLE IF NOT EXISTS file_checkpoints (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    filepath TEXT NOT NULL,
                    action TEXT NOT NULL,
                    previous_content TEXT,
                    existed INTEGER NOT NULL,
                    created_at REAL NOT NULL
                );
                """
            )
            conn.commit()
        finally:
            conn.close()

    _migrate_legacy_memory_json()


def _migrate_legacy_memory_json() -> None:
    if not os.path.exists(MEMORY_FILE):
        return
    try:
        with open(MEMORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not data:
            return
        with _db_lock:
            conn = _connect()
            try:
                now = time.time()
                for k, v in data.items():
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO memories (key, value, scope, category, updated_at)
                        VALUES (?, ?, 'global', 'legacy', ?)
                        """,
                        (str(k), str(v), now),
                    )
                conn.commit()
            finally:
                conn.close()
    except Exception:
        pass


# --- Conversations & Messages ---

def create_conversation(title: str = "New Chat", provider: str = "gemini", model: str = "gemini-3.5-flash-lite") -> dict:
    cid = str(uuid.uuid4())[:8]
    now = time.time()
    with _db_lock:
        conn = _connect()
        try:
            conn.execute(
                "INSERT INTO conversations (id, title, provider, model, workspace, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (cid, title, provider, model, WORKSPACE_ROOT, now, now),
            )
            conn.commit()
        finally:
            conn.close()
    return {"id": cid, "title": title, "provider": provider, "model": model, "created_at": now, "updated_at": now}


def list_conversations(limit: int = 40) -> list[dict]:
    with _db_lock:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT id, title, provider, model, created_at, updated_at FROM conversations ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def delete_conversation(cid: str) -> bool:
    with _db_lock:
        conn = _connect()
        try:
            conn.execute("DELETE FROM messages WHERE conversation_id = ?", (cid,))
            cur = conn.execute("DELETE FROM conversations WHERE id = ?", (cid,))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def add_message(conversation_id: str, role: str, content: str, agent_name: str = "orchestrator") -> None:
    now = time.time()
    with _db_lock:
        conn = _connect()
        try:
            exists = conn.execute("SELECT id, title FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
            if not exists:
                conn.execute(
                    "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                    (conversation_id, content[:40] or "New Chat", now, now),
                )
            elif exists["title"] == "New Chat" and role == "user" and content.strip():
                conn.execute(
                    "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
                    (content.strip()[:45], now, conversation_id),
                )
            else:
                conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (now, conversation_id))

            conn.execute(
                "INSERT INTO messages (conversation_id, role, content, agent_name, created_at) VALUES (?, ?, ?, ?, ?)",
                (conversation_id, role, content, agent_name, now),
            )
            conn.commit()
        finally:
            conn.close()


def get_messages(conversation_id: str, limit: int = 40) -> list[dict]:
    with _db_lock:
        conn = _connect()
        try:
            rows = conn.execute(
                """
                SELECT role, content, agent_name, created_at
                FROM messages
                WHERE conversation_id = ?
                ORDER BY id DESC LIMIT ?
                """,
                (conversation_id, limit),
            ).fetchall()
            return [dict(r) for r in reversed(rows)]
        finally:
            conn.close()


# --- Memories ---

def db_save_memory(key: str, value: str, scope: str = "global", category: str = "general") -> None:
    now = time.time()
    with _db_lock:
        conn = _connect()
        try:
            conn.execute(
                """
                INSERT INTO memories (key, value, scope, category, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, scope=excluded.scope, category=excluded.category, updated_at=excluded.updated_at
                """,
                (key, value, scope, category, now),
            )
            conn.commit()
        finally:
            conn.close()


def db_get_all_memories(scope: Optional[str] = None) -> dict:
    with _db_lock:
        conn = _connect()
        try:
            if scope:
                rows = conn.execute("SELECT key, value FROM memories WHERE scope = ? ORDER BY updated_at DESC", (scope,)).fetchall()
            else:
                rows = conn.execute("SELECT key, value FROM memories ORDER BY updated_at DESC").fetchall()
            return {r["key"]: r["value"] for r in rows}
        finally:
            conn.close()


def db_list_memories_detailed() -> list[dict]:
    with _db_lock:
        conn = _connect()
        try:
            rows = conn.execute("SELECT key, value, scope, category, updated_at FROM memories ORDER BY updated_at DESC").fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def db_delete_memory(key: str) -> bool:
    with _db_lock:
        conn = _connect()
        try:
            cur = conn.execute("DELETE FROM memories WHERE key = ?", (key,))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def db_search_memories(query: str) -> dict:
    q = f"%{query.strip().lower()}%"
    with _db_lock:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT key, value FROM memories WHERE lower(key) LIKE ? OR lower(value) LIKE ? ORDER BY updated_at DESC",
                (q, q),
            ).fetchall()
            return {r["key"]: r["value"] for r in rows}
        finally:
            conn.close()


# --- File Checkpoints ---

def save_checkpoint(filepath: str, action: str, previous_content: Optional[str], existed: bool) -> int:
    now = time.time()
    with _db_lock:
        conn = _connect()
        try:
            cur = conn.execute(
                "INSERT INTO file_checkpoints (filepath, action, previous_content, existed, created_at) VALUES (?, ?, ?, ?, ?)",
                (os.path.abspath(filepath), action, previous_content, 1 if existed else 0, now),
            )
            conn.commit()
            return int(cur.lastrowid)
        finally:
            conn.close()


def list_checkpoints(limit: int = 30) -> list[dict]:
    with _db_lock:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT id, filepath, action, existed, created_at FROM file_checkpoints ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def get_checkpoint(checkpoint_id: int) -> Optional[dict]:
    with _db_lock:
        conn = _connect()
        try:
            row = conn.execute("SELECT * FROM file_checkpoints WHERE id = ?", (checkpoint_id,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()


# --- Task History ---

def record_task(task_id: str, conversation_id: str, goal: str, agent_used: str, status: str, summary: str = "") -> None:
    now = time.time()
    with _db_lock:
        conn = _connect()
        try:
            conn.execute(
                """
                INSERT INTO task_history (id, conversation_id, goal, agent_used, status, summary, created_at, finished_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET status=excluded.status, summary=excluded.summary, agent_used=excluded.agent_used, finished_at=excluded.finished_at
                """,
                (task_id, conversation_id, goal, agent_used, status, summary, now, now if status in ("done", "failed", "stopped") else None),
            )
            conn.commit()
        finally:
            conn.close()


def list_task_history(limit: int = 25) -> list[dict]:
    with _db_lock:
        conn = _connect()
        try:
            rows = conn.execute("SELECT * FROM task_history ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


init_db()
