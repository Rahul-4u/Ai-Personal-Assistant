import csv
import io
import json
import os
import re
import shutil
from typing import Optional

from core.config import WORKSPACE_ROOT
from core.database import get_checkpoint, list_checkpoints, save_checkpoint
from core.safety import approval_manager
from live_bus import emit_event

IGNORE_DIRS = {"venv", "node_modules", ".git", "__pycache__", "browser_profile", ".next", "temp_uploads", "build", "dist", "logs"}


def resolve_safe_path(filepath: str, workspace_root: Optional[str] = None) -> str:
    root = os.path.abspath(workspace_root or WORKSPACE_ROOT)
    candidate = os.path.abspath(filepath if os.path.isabs(filepath) else os.path.join(root, filepath))
    try:
        common = os.path.commonpath([root, candidate])
    except ValueError:
        common = ""
    if common != root:
        raise PermissionError(f"Access denied outside approved workspace: {filepath}")
    return candidate


def scan_project_tree(root_dir: str = ".") -> str:
    """প্রজেক্টের ফোল্ডার ও ফাইল স্ট্রাকচার দেখায়।"""
    emit_event("tool", f"🗂️ প্রজেক্ট স্ক্যান হচ্ছে: {root_dir}")
    try:
        safe_root = resolve_safe_path(root_dir)
    except PermissionError as e:
        return f"❌ {e}"

    tree = []
    for root, dirs, files in os.walk(safe_root):
        dirs[:] = sorted([d for d in dirs if d not in IGNORE_DIRS])
        rel = os.path.relpath(root, safe_root)
        level = 0 if rel == "." else rel.count(os.sep) + 1
        indent = "  " * level
        tree.append(f"{indent}📁 {os.path.basename(root) or root}/")
        for f in sorted(files):
            tree.append(f"{indent}  📄 {f}")
        if len(tree) > 220:
            tree.append("... (truncated)")
            break
    return "\n".join(tree)


def build_tree_json(root_dir: str = ".") -> list[dict]:
    """Returns structured file list for the IDE File Explorer."""
    safe_root = resolve_safe_path(root_dir)
    items = []
    for root, dirs, files in os.walk(safe_root):
        dirs[:] = sorted([d for d in dirs if d not in IGNORE_DIRS])
        rel_dir = os.path.relpath(root, safe_root)
        if rel_dir != ".":
            items.append({"path": rel_dir.replace("\\", "/"), "name": os.path.basename(root), "type": "dir"})
        for f in sorted(files):
            full = os.path.join(root, f)
            rel_file = os.path.relpath(full, safe_root).replace("\\", "/")
            items.append({
                "path": rel_file,
                "name": f,
                "type": "file",
                "size": os.path.getsize(full),
            })
        if len(items) > 400:
            break
    return items


def search_in_files(query: str, root_dir: str = ".", file_ext: str = "") -> str:
    """প্রজেক্টের সব ফাইলের ভেতরে টেক্সট বা রেজেক্স খুঁজে বের করে।"""
    emit_event("tool", f"🔍 কোডে খোঁজা হচ্ছে: {query}")
    try:
        safe_root = resolve_safe_path(root_dir)
    except PermissionError as e:
        return f"❌ {e}"

    matches = []
    pattern = re.compile(query, re.I)
    for root, dirs, files in os.walk(safe_root):
        dirs[:] = [d for d in dirs if d not in IGNORE_DIRS]
        for fname in files:
            if file_ext and not fname.endswith(file_ext):
                continue
            fpath = os.path.join(root, fname)
            if os.path.getsize(fpath) > 512_000:
                continue
            try:
                with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                    for idx, line in enumerate(f, 1):
                        if pattern.search(line):
                            rel = os.path.relpath(fpath, safe_root).replace("\\", "/")
                            matches.append(f"{rel}:{idx}: {line.strip()[:120]}")
                            if len(matches) >= 60:
                                return "\n".join(matches)
            except Exception:
                pass
    return "\n".join(matches) if matches else f"'{query}' কোনো ফাইলে পাওয়া যায়নি।"


def read_file(filepath: str, start_line: int = 1, end_line: int = 0) -> str:
    """ফাইলের কোড পড়ে দেয় (ঐচ্ছিকভাবে start_line ও end_line সহ)।"""
    emit_event("tool", f"📖 ফাইল পড়া হচ্ছে: {filepath}")
    try:
        safe_path = resolve_safe_path(filepath)
        with open(safe_path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
        if start_line > 1 or end_line > 0:
            s = max(0, int(start_line) - 1)
            e = int(end_line) if end_line > 0 else len(lines)
            return "".join(lines[s:e])
        return "".join(lines)
    except Exception as e:
        return f"❌ ফাইল পড়তে সমস্যা: {e}"


def write_file(filepath: str, content: str) -> str:
    """নতুন ফাইল তৈরি করে বা আপডেট করে (আগের ভার্সন Checkpoint-এ সেভ রাখে)।"""
    emit_event("tool", f"✍️ ফাইল লেখা হচ্ছে: {filepath}")
    try:
        safe_path = resolve_safe_path(filepath)
        existed = os.path.exists(safe_path)
        prev = None
        if existed:
            try:
                with open(safe_path, "r", encoding="utf-8", errors="replace") as f:
                    prev = f.read()
            except Exception:
                pass
        cp_id = save_checkpoint(safe_path, "write", prev, existed)

        folder = os.path.dirname(safe_path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        with open(safe_path, "w", encoding="utf-8") as f:
            f.write(content)
        emit_event("success", f"✅ সেভ সম্পন্ন: {filepath} (Checkpoint #{cp_id})")
        return f"✅ সফলভাবে '{filepath}' সেভ হয়েছে (Checkpoint #{cp_id})।"
    except Exception as e:
        return f"❌ ফাইল লিখতে সমস্যা: {e}"


def patch_file(filepath: str, old_code: str, new_code: str) -> str:
    """পুরো ফাইল না মুছে শুধু নির্দিষ্ট কোড অংশ আপডেট করে (Checkpoint সহ)।"""
    emit_event("tool", f"🔧 সার্জিক্যাল এডিট হচ্ছে: {filepath}")
    try:
        safe_path = resolve_safe_path(filepath)
        with open(safe_path, "r", encoding="utf-8") as f:
            content = f.read()
        if old_code not in content:
            return f"❌ '{filepath}' ফাইলে old_code পাওয়া যায়নি। আগে read_file দিয়ে দেখে নাও।"
        cp_id = save_checkpoint(safe_path, "patch", content, True)
        with open(safe_path, "w", encoding="utf-8") as f:
            f.write(content.replace(old_code, new_code, 1))
        emit_event("success", f"✅ প্যাচ সম্পন্ন: {filepath} (Checkpoint #{cp_id})")
        return f"✅ সফলভাবে '{filepath}' আপডেট হয়েছে (Checkpoint #{cp_id})।"
    except Exception as e:
        return f"❌ প্যাচ এরর: {e}"


def delete_file(filepath: str) -> str:
    """অনুমোদন নিয়ে ফাইল ডিলিট করে (এবং Checkpoint-এ ব্যাকআপ রাখে)।"""
    try:
        safe_path = resolve_safe_path(filepath)
        if not os.path.exists(safe_path):
            return f"⚠️ '{filepath}' পাওয়া যায়নি।"
        if not approval_manager.request_approval("delete_file", f"Delete file: {filepath}"):
            return "⛔ ইউজার ফাইল ডিলিট করার অনুমতি দেয়নি।"
        with open(safe_path, "r", encoding="utf-8", errors="replace") as f:
            prev = f.read()
        cp_id = save_checkpoint(safe_path, "delete", prev, True)
        os.remove(safe_path)
        emit_event("info", f"🗑️ ডিলিট সম্পন্ন: {filepath} (Checkpoint #{cp_id})")
        return f"✅ '{filepath}' ডিলিট হয়েছে (পুনরুদ্ধার করতে Checkpoint #{cp_id} ব্যবহার করা যাবে)।"
    except Exception as e:
        return f"❌ ডিলিট এরর: {e}"


def move_file(src_path: str, dst_path: str) -> str:
    """এক জায়গা থেকে অন্য জায়গায় ফাইল সরিয়ে নেয় বা রিনেম করে।"""
    try:
        s = resolve_safe_path(src_path)
        d = resolve_safe_path(dst_path)
        os.makedirs(os.path.dirname(d), exist_ok=True)
        shutil.move(s, d)
        emit_event("success", f"📦 সরানো হয়েছে: {src_path} -> {dst_path}")
        return f"✅ '{src_path}' -> '{dst_path}' সম্পন্ন হয়েছে।"
    except Exception as e:
        return f"❌ মুভ এরর: {e}"


def restore_checkpoint(checkpoint_id: int) -> str:
    """আগের সেভ করা Checkpoint থেকে ফাইল আগের অবস্থায় ফিরিয়ে আনে।"""
    cp = get_checkpoint(int(checkpoint_id))
    if not cp:
        return f"⚠️ Checkpoint #{checkpoint_id} পাওয়া যায়নি।"
    fpath = cp["filepath"]
    if cp["existed"]:
        os.makedirs(os.path.dirname(fpath), exist_ok=True)
        with open(fpath, "w", encoding="utf-8") as f:
            f.write(cp["previous_content"] or "")
        emit_event("success", f"⏪ Checkpoint #{checkpoint_id} রিস্টোর হয়েছে: {fpath}")
        return f"✅ '{fpath}' আগের অবস্থায় ফিরিয়ে আনা হয়েছে।"
    else:
        if os.path.exists(fpath):
            os.remove(fpath)
        return f"✅ নতুন তৈরি হওয়া '{fpath}' রোলব্যাক করে সরিয়ে ফেলা হয়েছে।"


def read_document(filepath: str) -> str:
    """PDF, DOCX, CSV, JSON, TXT এবং সোর্স কোড ফাইল পড়ে টেক্সট বের করে।"""
    emit_event("tool", f"📄 ডকুমেন্ট পড়া হচ্ছে: {filepath}")
    try:
        safe_path = resolve_safe_path(filepath)
        ext = os.path.splitext(safe_path)[1].lower()
        if ext == ".pdf":
            from pypdf import PdfReader
            reader = PdfReader(safe_path)
            pages = [p.extract_text() or "" for p in reader.pages[:40]]
            return "\n\n".join(pages).strip()[:15000] or "PDF থেকে কোনো টেক্সট পাওয়া যায়নি।"
        if ext == ".docx":
            from docx import Document
            doc = Document(safe_path)
            return "\n".join(p.text for p in doc.paragraphs if p.text.strip())[:15000]
        if ext == ".csv":
            with open(safe_path, "r", encoding="utf-8", errors="replace") as f:
                rows = list(csv.reader(f))[:100]
            out = io.StringIO()
            csv.writer(out).writerows(rows)
            return out.getvalue()[:15000]
        if ext == ".json":
            with open(safe_path, "r", encoding="utf-8", errors="replace") as f:
                return json.dumps(json.load(f), ensure_ascii=False, indent=2)[:15000]
        with open(safe_path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()[:15000]
    except Exception as e:
        return f"❌ ডকুমেন্ট পড়তে সমস্যা: {e}"
