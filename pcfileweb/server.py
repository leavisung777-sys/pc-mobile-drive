import asyncio
import base64
import hashlib
import heapq
import hmac
import io
import json
import mimetypes
import os
import re
import secrets
import shutil
import socket
import string
import struct
import subprocess
import sys
import tarfile
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

import aiohttp
import qrcode
import qrcode.image.svg
from fastapi import Cookie, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from PIL import Image, ImageDraw, ImageOps
from pydantic import BaseModel

try:
    import numpy as np
except Exception:
    np = None

try:
    import psutil

    psutil.cpu_percent(interval=None)  # 预热一次，后续调用 0ms 非阻塞
except Exception:
    psutil = None

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
ACTIVITY_LOG_PATH = BASE_DIR / "activity.json"
SESSIONS_PATH = BASE_DIR / "sessions.json"
INDEX_HTML_PATH = BASE_DIR / "index.html"
GALLERY_HTML_PATH = BASE_DIR / "gallery.html"
THUMB_CACHE_DIR = BASE_DIR / ".thumb_cache"
ZIP_TMP_DIR = BASE_DIR / ".zip_tmp"
CHUNK_UPLOAD_DIR = BASE_DIR / ".upload_chunks"
CHUNK_EXPIRE_SECONDS = 24 * 3600
MAX_CHUNK_SIZE = 16 * 1024 * 1024
MAX_TOTAL_CHUNKS = 2048
UPLOAD_DIR = Path.home() / "Downloads" / "PCMobileDriveUploads"

SW_JS_BYTES = r"""const SHELL_CACHE = 'pcmd-shell-v2';
const THUMB_CACHE = 'pcmd-thumbs-v1';
const MAX_THUMBS = 600;

self.addEventListener('install', (e) => {
  self.skipWaiting();
  e.waitUntil(
    caches.open(SHELL_CACHE).then((c) =>
      c.addAll(['/', '/gallery', '/manifest.json', '/apple-touch-icon.png?v=2']).catch(() => {})
    )
  );
});

self.addEventListener('activate', (e) => {
  e.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== SHELL_CACHE && k !== THUMB_CACHE).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

async function trimThumbCache() {
  try {
    const c = await caches.open(THUMB_CACHE);
    const keys = await c.keys();
    if (keys.length > MAX_THUMBS) {
      const over = keys.length - MAX_THUMBS;
      for (let i = 0; i < over; i++) await c.delete(keys[i]);
    }
  } catch (_) {}
}

self.addEventListener('fetch', (e) => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  const p = url.pathname;

  if (p === '/apple-touch-icon.png' || p === '/login-bg.webp' || p === '/manifest.json' || p === '/favicon.ico') {
    e.respondWith(
      caches.open(SHELL_CACHE).then(async (cache) => {
        const hit = await cache.match(req);
        const net = fetch(req).then((r) => { if (r && r.ok) cache.put(req, r.clone()); return r; }).catch(() => null);
        return hit || (await net) || new Response('', { status: 504 });
      })
    );
    return;
  }

  if (p === '/' || p === '/gallery' || p === '/gallery/') {
    e.respondWith(
      caches.open(SHELL_CACHE).then(async (cache) => {
        const key = p === '/gallery/' ? '/gallery' : p;
        const cached = await cache.match(key);
        const netP = fetch(req, { cache: 'no-cache' })
          .then((r) => { if (r && r.ok) cache.put(key, r.clone()); return r; })
          .catch(() => null);
        if (!cached) {
          const r = await netP;
          return r || new Response('Offline', { status: 503 });
        }
        let timer;
        const winner = await Promise.race([
          netP.then((r) => r || cached),
          new Promise((resolve) => { timer = setTimeout(() => resolve(cached), 380); }),
        ]);
        clearTimeout(timer);
        return winner;
      })
    );
    return;
  }

  if ((p === '/api/gallery/thumb' || p === '/api/thumb') && url.searchParams.get('v')) {
    e.respondWith(
      caches.open(THUMB_CACHE).then(async (cache) => {
        const hit = await cache.match(req);
        if (hit) return hit;
        const r = await fetch(req);
        if (r && r.ok) cache.put(req, r.clone()).then(trimThumbCache).catch(() => {});
        return r;
      })
    );
    return;
  }
});
""".encode("utf-8")
APP_VERSION = "2.2.0"
SERVER_START_TS = time.time()
SERVER_START_STR = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
CLOUD_LLBOT_DEFAULT_URL = ""
CLOUD_LLBOT_WEBUI_URL = ""
CLOUD_ASTRBOT_WEBUI_URL = ""
TAILSCALE_EXE = Path(r"C:\Program Files\Tailscale\tailscale.exe")
DEFAULT_QUICK_DIRS = [
    {"name": "桌面", "path": str(Path.home() / "Desktop")},
    {"name": "下载", "path": str(Path.home() / "Downloads")},
    {"name": "文档", "path": str(Path.home() / "Documents")},
]
LLBOT_CONFIG_PATH = Path("")
DEFAULT_QQ_TARGET_ID = 0
QQ_MAX_FILE_MB = 100
MAX_ZIP_FILES = 100
MAX_ZIP_TOTAL_BYTES = 1500 * 1024 * 1024  # 1.5GB
MAX_BATCH_QQ_FILES = 10
MAX_THUMB_CACHE_FILES = 600

COOKIE_NAME = "pcfileweb_session"
SESSION_TTL_SECONDS = 14 * 24 * 3600
MAX_LOGIN_FAILS = 10
LOGIN_WINDOW_SECONDS = 300

SKIP_LIST_NAMES = {
    "$recycle.bin",
    "system volume information",
    "recovery",
    "config.msi",
    "pagefile.sys",
    "hiberfil.sys",
    "swapfile.sys",
    "dumpstack.log",
    "dumpstack.log.tmp",
    "desktop.ini",
    "thumbs.db",
    "bootmgr",
    "bootnxt",
}

SKIP_SEARCH_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    ".idea",
    ".vscode",
    "$recycle.bin",
    "system volume information",
    "recovery",
    "config.msi",
    "windows",
    "programdata",
    "perflogs",
    "msocache",
    "winsxs",
    "appdata",
}

RAW_IMAGE_EXTS = {".nef", ".dng", ".arw", ".cr2", ".cr3", ".raf", ".orf", ".rw2", ".pef"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".ico", ".heic", ".avif"} | RAW_IMAGE_EXTS
THUMBNAILABLE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"} | RAW_IMAGE_EXTS
VIDEO_EXTS = {".mp4", ".webm", ".mov", ".m4v", ".mkv"}
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}
TEXT_EXTS = {
    ".txt",
    ".md",
    ".markdown",
    ".py",
    ".json",
    ".yaml",
    ".yml",
    ".csv",
    ".tsv",
    ".log",
    ".ini",
    ".cfg",
    ".toml",
    ".xml",
    ".html",
    ".htm",
    ".js",
    ".ts",
    ".css",
    ".sql",
    ".bat",
    ".ps1",
    ".sh",
}
OFFICE_EXTS = {".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx"}
ARCHIVE_EXTS = {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2"}
SHORTCUT_EXTS = {".lnk", ".url"}

mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("text/markdown", ".md")
mimetypes.add_type("video/mp4", ".mp4")
mimetypes.add_type("video/quicktime", ".mov")
mimetypes.add_type("audio/mp4", ".m4a")


def _hash_password(password: str, salt_hex: str | None = None) -> str:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 200_000)
    return f"pbkdf2_sha256${salt.hex()}${dk.hex()}"


def _verify_password(password: str, stored: str) -> bool:
    try:
        algo, salt_hex, _ = stored.split("$", 2)
        if algo != "pbkdf2_sha256":
            return False
        calc = _hash_password(password, salt_hex)
        return hmac.compare_digest(calc, stored)
    except Exception:
        return False


def _load_or_create_config() -> dict[str, Any]:
    alphabet = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKMNPQRSTUVWXYZ23456789"
    if CONFIG_PATH.exists():
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        changed = False
        if not str(cfg.get("secret_key") or "").strip():
            cfg["secret_key"] = secrets.token_hex(32)
            changed = True
        if not str(cfg.get("password_hash") or "").strip():
            init_password = "".join(secrets.choice(alphabet) for _ in range(12))
            cfg["password_hash"] = _hash_password(init_password)
            (BASE_DIR / "initial_password.txt").write_text(
                f"初始登录密码: {init_password}\n登录网页后可在右上角设置中修改为自己的密码，并删除此文件。\n",
                encoding="utf-8",
            )
            print(f"[PCFileWeb] 已生成初始登录密码，保存在: {BASE_DIR / 'initial_password.txt'}")
            changed = True
        if changed:
            CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        return cfg

    init_password = "".join(secrets.choice(alphabet) for _ in range(12))
    cfg = {
        "host": "0.0.0.0",
        "port": 8090,
        "site_name": "PC Mobile Drive",
        "site_icon": "📁",
        "password_hash": _hash_password(init_password),
        "secret_key": secrets.token_hex(32),
        "tailscale_only": False,
        "quick_dirs": list(DEFAULT_QUICK_DIRS),
        "upload_dir": str(UPLOAD_DIR),
    }
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    (BASE_DIR / "initial_password.txt").write_text(
        f"初始登录密码: {init_password}\n登录网页后可在右上角设置中修改为自己的密码，并删除此文件。\n",
        encoding="utf-8",
    )
    print(f"[PCFileWeb] 已生成初始登录密码，保存在: {BASE_DIR / 'initial_password.txt'}")
    return cfg


CONFIG = _load_or_create_config()
_login_failures: dict[str, list[float]] = {}
_zip_tokens: dict[str, dict[str, Any]] = {}
_llbot_fetch_tokens: dict[str, dict[str, Any]] = {}
_dl_tickets: dict[str, dict[str, Any]] = {}
_upload_tickets: dict[str, float] = {}
_ts_peers_cache: dict[str, Any] = {"ts": 0.0, "data": {}}
_thumb_semaphore = asyncio.Semaphore(6)
_status_cache: dict[str, Any] = {"ts": 0.0, "data": None}
_cloud_info_cache: dict[str, Any] = {"ts": 0.0, "data": None}
_settings_probe_cache: dict[str, Any] = {"ts": 0.0, "data": None}
_cache_stats_cache: dict[str, Any] = {"ts": 0.0, "data": None}
_tailscale_cache: dict[str, Any] = {"ts": 0.0, "data": None}
_http_session: aiohttp.ClientSession | None = None
_sessions_last_save: float = 0.0
_revoked_sids: set[str] = set()
_large_scan_cache: dict[str, dict[str, Any]] = {}
_net_prev: dict[str, Any] = {}
if psutil is not None:
    try:
        _nio = psutil.net_io_counters()
        if _nio is not None:
            _net_prev = {"ts": time.monotonic(), "recv": _nio.bytes_recv, "sent": _nio.bytes_sent}
    except Exception:
        pass


def _load_activity_log() -> list[dict[str, Any]]:
    try:
        if ACTIVITY_LOG_PATH.exists():
            data = json.loads(ACTIVITY_LOG_PATH.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data[:50]
    except Exception:
        pass
    return []


_activity_log: list[dict[str, Any]] = _load_activity_log()


def _record_activity(
    kind: str,
    title: str,
    detail: str = "",
    path: str = "",
    size: int = 0,
    status: str = "ok",
    extra: dict[str, Any] | None = None,
) -> None:
    now_dt = datetime.now()
    item: dict[str, Any] = {
        "id": secrets.token_hex(4),
        "kind": kind,
        "title": title,
        "detail": detail,
        "path": path,
        "size": int(size or 0),
        "status": status,
        "ts": int(time.time()),
        "time": now_dt.strftime("%m-%d %H:%M"),
        "full_time": now_dt.strftime("%Y-%m-%d %H:%M:%S"),
    }
    if extra:
        item["extra"] = extra
    _activity_log.insert(0, item)
    del _activity_log[50:]
    try:
        ACTIVITY_LOG_PATH.write_text(json.dumps(_activity_log, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _get_unified_shortcuts() -> list[dict[str, Any]]:
    raw_quick = list(CONFIG.get("quick_dirs", []))
    raw_favs = list(CONFIG.get("favorites", []))
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw_quick + raw_favs:
        p_str = (item.get("path") or "").strip()
        if not p_str:
            continue
        if p_str.lower().startswith("cloud://"):
            rel = p_str[8:].replace("\\", "/").strip("/")
            norm_cloud = f"cloud://{rel}" if rel else "cloud://"
            norm = norm_cloud.lower()
            if norm in seen:
                continue
            seen.add(norm)
            leaf = rel.split("/")[-1] if rel else "云端空间"
            is_f = bool(item.get("is_file"))
            rec: dict[str, Any] = {"name": (item.get("name") or leaf).strip(), "path": norm_cloud}
            if is_f:
                ext = Path(leaf).suffix.lower()
                rec.update({"is_file": True, "ext": ext, "kind": _classify_ext(ext), "size": int(item.get("size") or 0)})
            merged.append(rec)
            continue
        p = Path(p_str)
        if not p.exists():
            continue
        is_dir = p.is_dir()
        is_file = p.is_file()
        if not (is_dir or is_file):
            continue
        norm = os.path.normcase(str(p))
        if norm in seen:
            continue
        seen.add(norm)
        rec = {"name": (item.get("name") or p.name or str(p)).strip(), "path": str(p)}
        if is_file:
            ext = p.suffix.lower()
            try:
                fsize = int(p.stat().st_size)
            except OSError:
                fsize = 0
            rec.update({"is_file": True, "ext": ext, "kind": _classify_ext(ext), "size": fsize})
        merged.append(rec)
    return merged


def _save_config() -> None:
    CONFIG_PATH.write_text(json.dumps(CONFIG, ensure_ascii=False, indent=2), encoding="utf-8")


def _load_sessions() -> dict[str, dict[str, Any]]:
    try:
        if SESSIONS_PATH.exists():
            raw = json.loads(SESSIONS_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                now = int(time.time())
                return {k: v for k, v in raw.items() if isinstance(v, dict) and int(v.get("exp") or 0) > now}
    except Exception:
        pass
    return {}


_sessions: dict[str, dict[str, Any]] = _load_sessions()


def _save_sessions(force: bool = False) -> None:
    global _sessions_last_save
    now = time.time()
    if not force and now - _sessions_last_save < 60:
        return
    _sessions_last_save = now
    try:
        SESSIONS_PATH.write_text(json.dumps(_sessions, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _parse_device_name(ua: str) -> str:
    s = ua or ""
    low = s.lower()
    if "iphone" in low:
        os_name = "iPhone"
    elif "ipad" in low:
        os_name = "iPad"
    elif "android" in low:
        os_name = "Android"
    elif "windows" in low:
        os_name = "Windows"
    elif "macintosh" in low or "mac os x" in low:
        os_name = "Mac"
    elif "linux" in low:
        os_name = "Linux"
    else:
        os_name = "未知设备"

    if "micromessenger" in low:
        br = "微信"
    elif "qq/" in low:
        br = "QQ"
    elif "edg/" in low:
        br = "Edge"
    elif "crios/" in low or ("chrome/" in low and "safari/" in low):
        br = "Chrome"
    elif "firefox/" in low:
        br = "Firefox"
    elif "safari/" in low:
        br = "Safari"
    elif "powershell" in low or "curl" in low or "python" in low:
        return "脚本 / 接口"
    else:
        br = "浏览器"
    return f"{os_name} · {br}"


def _make_token(secret_key: str, client_ip: str = "", ua: str = "") -> str:
    now = int(time.time())
    exp = now + SESSION_TTL_SECONDS
    nonce = secrets.token_hex(8)
    payload = f"{exp}.{nonce}"
    sig = hmac.new(secret_key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    _sessions[nonce] = {
        "sid": nonce,
        "device": _parse_device_name(ua),
        "ip": client_ip or "未知",
        "login_at": now,
        "last_seen": now,
        "exp": exp,
    }
    _save_sessions(force=True)
    return f"{payload}.{sig}"


def _extract_sid(token: str | None) -> str | None:
    if not token:
        return None
    parts = token.split(".")
    if len(parts) != 3:
        return None
    exp_s, nonce, sig = parts
    try:
        exp = int(exp_s)
    except ValueError:
        return None
    if exp < int(time.time()):
        return None
    payload = f"{exp_s}.{nonce}"
    expected = hmac.new(
        CONFIG["secret_key"].encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    if nonce in _revoked_sids:
        return None
    return nonce


def _verify_token(token: str | None) -> bool:
    return _extract_sid(token) is not None


def _touch_session(token: str | None, request: Request | None = None) -> str | None:
    sid = _extract_sid(token)
    if not sid:
        return None
    now = int(time.time())
    rec = _sessions.get(sid)
    if rec is None:
        ua = request.headers.get("user-agent", "") if request else ""
        ip = request.client.host if (request and request.client) else "未知"
        _sessions[sid] = {
            "sid": sid,
            "device": _parse_device_name(ua),
            "ip": ip,
            "login_at": now,
            "last_seen": now,
            "exp": int(token.split(".")[0]) if token else now + SESSION_TTL_SECONDS,
        }
        _save_sessions(force=True)
    else:
        rec["last_seen"] = now
        if request and request.client and request.client.host:
            rec["ip"] = request.client.host
        _save_sessions(force=False)
    return sid


def _require_auth(session: str | None) -> None:
    if not _verify_token(session):
        raise HTTPException(status_code=401, detail="请先登录")


def _classify_ext(ext: str) -> str:
    e = ext.lower()
    if e in IMAGE_EXTS:
        return "image"
    if e == ".pdf":
        return "pdf"
    if e in VIDEO_EXTS:
        return "video"
    if e in AUDIO_EXTS:
        return "audio"
    if e == ".docx":
        return "docx"
    if e in TEXT_EXTS:
        return "text"
    if e in OFFICE_EXTS:
        return "office"
    if e in ARCHIVE_EXTS:
        return "archive"
    return "other"


def _get_drives() -> list[dict[str, Any]]:
    drives: list[dict[str, Any]] = []
    if os.name == "nt":
        for letter in string.ascii_uppercase:
            root = f"{letter}:\\"
            if os.path.exists(root):
                try:
                    usage = shutil.disk_usage(root)
                    pct = round((usage.used / usage.total) * 100, 1) if usage.total else 0.0
                    drives.append(
                        {
                            "name": f"本地磁盘 ({letter}:)",
                            "path": root,
                            "free": usage.free,
                            "used": usage.used,
                            "total": usage.total,
                            "used_percent": pct,
                        }
                    )
                except OSError:
                    drives.append(
                        {
                            "name": f"本地磁盘 ({letter}:)",
                            "path": root,
                            "free": 0,
                            "used": 0,
                            "total": 0,
                            "used_percent": 0.0,
                        }
                    )
    return drives


PROTECTED_APP_FILES = {"config.json", "sessions.json", "initial_password.txt"}
DANGEROUS_INLINE_MIMES = {
    "text/html",
    "application/xhtml+xml",
    "image/svg+xml",
    "text/xml",
    "application/xml",
    "text/javascript",
    "application/javascript",
    "application/x-javascript",
}
FORCE_ATTACHMENT_EXTS = {".html", ".htm", ".xhtml", ".mhtml", ".mht", ".js", ".mjs"}


def _json_for_script(val: Any) -> str:
    return (
        json.dumps(val, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


def _is_dangerous_inline(filename: str, media_type: str) -> tuple[bool, bool]:
    mime_base = (media_type or "").split(";", 1)[0].strip().lower()
    ext = Path(filename or "").suffix.lower()
    is_dangerous = mime_base in DANGEROUS_INLINE_MIMES or ext in FORCE_ATTACHMENT_EXTS or ext in {".svg", ".xml"}
    force_attach = ext in FORCE_ATTACHMENT_EXTS or mime_base in {"text/html", "application/xhtml+xml", "text/javascript", "application/javascript"}
    return is_dangerous, force_attach


def _resolve_existing_path(raw: str) -> Path:
    p_str = (raw or "").strip()
    if not p_str:
        raise HTTPException(status_code=400, detail="路径不能为空")
    if p_str.startswith("\\\\"):
        raise HTTPException(status_code=403, detail="禁止访问网络 UNC 或设备路径")
    p = Path(p_str)
    if not p.is_absolute():
        raise HTTPException(status_code=400, detail="必须提供绝对路径")
    try:
        real = Path(os.path.realpath(str(p)))
    except OSError as e:
        raise HTTPException(status_code=400, detail=f"无效路径: {e}")
    if not real.exists():
        raise HTTPException(status_code=404, detail="文件或文件夹不存在")
    try:
        if real.parent.resolve() == BASE_DIR.resolve() and real.name.lower() in PROTECTED_APP_FILES:
            raise HTTPException(status_code=403, detail="为保护账号与凭据安全，禁止通过网盘读取程序敏感配置文件")
    except HTTPException:
        raise
    except OSError:
        pass
    return real


def _build_breadcrumbs(dir_path: Path) -> list[dict[str, str]]:
    crumbs: list[dict[str, str]] = []
    parts = dir_path.parts
    if not parts:
        return crumbs
    cur = Path(parts[0])
    crumbs.append({"name": parts[0].rstrip("\\") or parts[0], "path": str(cur)})
    for part in parts[1:]:
        cur = cur / part
        crumbs.append({"name": part, "path": str(cur)})
    return crumbs


def _list_directory_sync(
    dir_path: Path,
    sort: str,
    order: str,
    show_hidden: bool,
) -> dict[str, Any]:
    if not dir_path.is_dir():
        raise HTTPException(status_code=400, detail="目标不是文件夹")

    folders: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    image_count = 0
    try:
        with os.scandir(dir_path) as it:
            for entry in it:
                name = entry.name
                low = name.lower()
                if not show_hidden:
                    if low in SKIP_LIST_NAMES or name.startswith("~$") or name.startswith("$"):
                        continue
                try:
                    st = entry.stat(follow_symlinks=False)
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    continue

                if is_dir:
                    folders.append(
                        {
                            "name": name,
                            "path": entry.path,
                            "is_dir": True,
                            "size": 0,
                            "mtime": int(st.st_mtime),
                            "kind": "folder",
                        }
                    )
                else:
                    ext = Path(name).suffix.lower()
                    if not show_hidden and ext in SHORTCUT_EXTS:
                        continue
                    kind = _classify_ext(ext)
                    if kind == "image":
                        image_count += 1
                    files.append(
                        {
                            "name": name,
                            "path": entry.path,
                            "is_dir": False,
                            "size": int(st.st_size),
                            "mtime": int(st.st_mtime),
                            "ext": ext,
                            "kind": kind,
                        }
                    )
    except PermissionError:
        raise HTTPException(status_code=403, detail="无权访问该系统保护目录")
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"读取目录失败: {e}")

    reverse = order == "desc"
    if sort == "mtime":
        folders.sort(key=lambda x: x["mtime"], reverse=reverse)
        files.sort(key=lambda x: x["mtime"], reverse=reverse)
    elif sort == "size":
        folders.sort(key=lambda x: x["name"].lower())
        files.sort(key=lambda x: x["size"], reverse=reverse)
    else:
        folders.sort(key=lambda x: x["name"].lower(), reverse=reverse)
        files.sort(key=lambda x: x["name"].lower(), reverse=reverse)

    parent = "" if dir_path.parent == dir_path else str(dir_path.parent)
    return {
        "path": str(dir_path),
        "parent": parent,
        "breadcrumbs": _build_breadcrumbs(dir_path),
        "items": folders + files,
        "total": len(folders) + len(files),
        "folder_count": len(folders),
        "file_count": len(files),
        "image_count": image_count,
    }


def _search_directory_sync(
    root_path: Path,
    query: str,
    max_depth: int = 5,
    limit: int = 100,
    deadline: float | None = None,
) -> list[dict[str, Any]]:
    kw = query.strip().lower()
    if not kw:
        return []
    results: list[dict[str, Any]] = []
    root_depth = len(root_path.parts)
    for cur_dir, dirnames, filenames in os.walk(root_path, onerror=lambda _: None):
        if deadline is not None and time.monotonic() > deadline:
            break
        cur_p = Path(cur_dir)
        rel_depth = len(cur_p.parts) - root_depth

        next_dirs: list[str] = []
        for d in dirnames:
            dl = d.lower()
            if dl in SKIP_SEARCH_DIRS or dl.startswith("$") or dl.startswith("."):
                continue
            next_dirs.append(d)
            if kw in dl:
                dp = cur_p / d
                try:
                    mtime = int(dp.stat().st_mtime)
                except OSError:
                    mtime = 0
                results.append(
                    {
                        "name": d,
                        "path": str(dp),
                        "parent": str(cur_p),
                        "is_dir": True,
                        "size": 0,
                        "mtime": mtime,
                        "kind": "folder",
                    }
                )
                if len(results) >= limit:
                    return results

        dirnames[:] = [] if rel_depth >= max_depth else next_dirs

        for fname in filenames:
            fl = fname.lower()
            if fl in SKIP_LIST_NAMES or fname.startswith("~$"):
                continue
            ext = Path(fname).suffix.lower()
            if ext in SHORTCUT_EXTS and ".lnk" not in kw and ".url" not in kw:
                continue
            if kw in fl:
                fp = cur_p / fname
                try:
                    st = fp.stat()
                    size, mtime = int(st.st_size), int(st.st_mtime)
                except OSError:
                    size, mtime = 0, 0
                results.append(
                    {
                        "name": fname,
                        "path": str(fp),
                        "parent": str(cur_p),
                        "is_dir": False,
                        "size": size,
                        "mtime": mtime,
                        "ext": ext,
                        "kind": _classify_ext(ext),
                    }
                )
                if len(results) >= limit:
                    return results
    return results


def _global_search_sync(query: str, scope: str = "quick", limit: int = 80) -> dict[str, Any]:
    kw = (query or "").strip()
    if not kw:
        return {"query": "", "scope": scope, "items": [], "total": 0, "truncated": False}

    deadline = time.monotonic() + 3.5
    roots: list[Path] = []
    max_depth = 4
    if scope == "quick":
        roots = [Path(s["path"]) for s in _get_unified_shortcuts()]
        max_depth = 4
    elif scope == "all":
        roots = [Path(s["path"]) for s in _get_unified_shortcuts()] + [Path(d["path"]) for d in _get_drives()]
        max_depth = 5
    else:
        roots = [_resolve_existing_path(scope)]
        max_depth = 5

    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    truncated = False
    for r in roots:
        if len(items) >= limit or time.monotonic() > deadline:
            truncated = True
            break
        if not (r.exists() and r.is_dir()):
            continue
        found = _search_directory_sync(r, kw, max_depth=max_depth, limit=limit - len(items), deadline=deadline)
        for it in found:
            norm = os.path.normcase(it["path"])
            if norm not in seen:
                seen.add(norm)
                items.append(it)
        if time.monotonic() > deadline:
            truncated = True
            break

    return {
        "query": kw,
        "scope": scope,
        "items": items[:limit],
        "total": len(items[:limit]),
        "truncated": truncated or len(items) >= limit,
    }


SKIP_LARGE_SCAN_DIRS = SKIP_SEARCH_DIRS | {
    "program files",
    "program files (x86)",
    "windowsapps",
    "$windows.~bt",
    "$windows.~ws",
    "onedrivetemp",
    "system32",
}


def _scan_large_files_sync(
    root_path: Path,
    min_mb: int = 50,
    limit: int = 30,
    max_seconds: float = 7.5,
) -> dict[str, Any]:
    t0 = time.monotonic()
    deadline = t0 + max_seconds
    min_bytes = max(1, min_mb) * 1024 * 1024
    fallback_bytes = 10 * 1024 * 1024
    top_heap: list[tuple[int, str, dict[str, Any]]] = []
    fallback_heap: list[tuple[int, str, dict[str, Any]]] = []
    folder_totals: dict[str, dict[str, Any]] = {}
    scanned_files = 0
    truncated = False
    root_parts_len = len(root_path.parts)

    for cur_dir, dirnames, filenames in os.walk(root_path, onerror=lambda _: None):
        if time.monotonic() > deadline:
            truncated = True
            break
        cur_p = Path(cur_dir)
        dirnames[:] = [
            d for d in dirnames
            if d.lower() not in SKIP_LARGE_SCAN_DIRS and not d.startswith("$")
        ]

        # 归类到磁盘下一级目录，用于输出“最占空间目录 Top 5”
        rel_parts = cur_p.parts[root_parts_len:]
        bucket_path = str(root_path / rel_parts[0]) if rel_parts else str(root_path)
        bucket_name = rel_parts[0] if rel_parts else str(root_path)

        for fname in filenames:
            fl = fname.lower()
            if fl in SKIP_LIST_NAMES or fname.startswith("~$"):
                continue
            fp = cur_p / fname
            try:
                st = fp.stat()
                sz = int(st.st_size)
                mtime = int(st.st_mtime)
            except OSError:
                continue
            scanned_files += 1
            if sz >= fallback_bytes:
                b = folder_totals.get(bucket_path)
                if b is None:
                    b = {"name": bucket_name, "path": bucket_path, "size": 0, "count": 0}
                    folder_totals[bucket_path] = b
                b["size"] += sz
                b["count"] += 1

                ext = Path(fname).suffix.lower()
                rec = {
                    "name": fname,
                    "path": str(fp),
                    "parent": str(cur_p),
                    "is_dir": False,
                    "size": sz,
                    "mtime": mtime,
                    "ext": ext,
                    "kind": _classify_ext(ext),
                }
                if sz >= min_bytes:
                    entry = (sz, str(fp), rec)
                    if len(top_heap) < limit:
                        heapq.heappush(top_heap, entry)
                    elif sz > top_heap[0][0]:
                        heapq.heapreplace(top_heap, entry)
                elif len(top_heap) < 8:
                    entry = (sz, str(fp), rec)
                    if len(fallback_heap) < limit:
                        heapq.heappush(fallback_heap, entry)
                    elif sz > fallback_heap[0][0]:
                        heapq.heapreplace(fallback_heap, entry)

    if len(top_heap) >= 5 or not fallback_heap:
        chosen = sorted((e[2] for e in top_heap), key=lambda x: x["size"], reverse=True)
        effective_min_mb = min_mb
    else:
        merged = [e[2] for e in top_heap] + [e[2] for e in fallback_heap]
        chosen = sorted(merged, key=lambda x: x["size"], reverse=True)[:limit]
        effective_min_mb = 10

    top_folders = sorted(folder_totals.values(), key=lambda x: x["size"], reverse=True)[:5]
    elapsed_ms = int((time.monotonic() - t0) * 1000)
    return {
        "path": str(root_path),
        "items": chosen,
        "top_folders": top_folders,
        "total_items_size": sum(x["size"] for x in chosen),
        "scanned_files": scanned_files,
        "min_mb": effective_min_mb,
        "elapsed_ms": elapsed_ms,
        "truncated": truncated,
    }


def _prune_thumb_cache() -> None:
    try:
        files = list(THUMB_CACHE_DIR.glob("*.jpg")) + list(THUMB_CACHE_DIR.glob("*.webp"))
        if len(files) <= MAX_THUMB_CACHE_FILES + 100:
            return
        files.sort(key=lambda p: p.stat().st_mtime)
        for old in files[: len(files) - MAX_THUMB_CACHE_FILES]:
            old.unlink(missing_ok=True)
    except Exception:
        pass


def _apply_pil_orientation(im: Image.Image, orient: int) -> Image.Image:
    if orient == 2:
        return im.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    if orient == 3:
        return im.transpose(Image.Transpose.ROTATE_180)
    if orient == 4:
        return im.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    if orient == 5:
        return im.transpose(Image.Transpose.TRANSPOSE)
    if orient == 6:
        return im.transpose(Image.Transpose.ROTATE_270)
    if orient == 7:
        return im.transpose(Image.Transpose.TRANSVERSE)
    if orient == 8:
        return im.transpose(Image.Transpose.ROTATE_90)
    return im


def _parse_raw_tiff_meta_and_preview_loc(fpath: Path) -> tuple[dict[str, Any], int, tuple[int, int] | None]:
    fsize = fpath.stat().st_size
    with fpath.open("rb") as f:
        hdr = f.read(min(fsize, 512 * 1024))
    n = len(hdr)
    if n < 16 or hdr[:2] not in (b"II", b"MM"):
        return {}, 1, None
    le = hdr[:2] == b"II"
    u16 = "<H" if le else ">H"
    u32 = "<I" if le else ">I"
    e_fmt = "<HHI" if le else ">HHI"

    def read_bytes_at(off: int, length: int) -> bytes:
        if off < 0 or length <= 0 or off + length > fsize:
            return b""
        if off + length <= n:
            return hdr[off : off + length]
        with fpath.open("rb") as f2:
            f2.seek(off)
            return f2.read(length)

    def read_ifd(off: int) -> tuple[dict[int, Any], int]:
        if off <= 0 or off + 2 > fsize:
            return {}, 0
        raw_cnt = read_bytes_at(off, 2)
        if len(raw_cnt) < 2:
            return {}, 0
        cnt = struct.unpack(u16, raw_cnt)[0]
        if cnt > 512:
            return {}, 0
        raw_entries = read_bytes_at(off + 2, cnt * 12 + 4)
        tags: dict[int, Any] = {}
        sz_map = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1, 9: 4, 10: 8}
        for i in range(cnt):
            e = i * 12
            if e + 12 > len(raw_entries):
                break
            tag, typ, num = struct.unpack_from(e_fmt, raw_entries, e)
            val_slice = raw_entries[e + 8 : e + 12]
            tot = sz_map.get(typ, 1) * num
            if tot <= 4:
                data = val_slice[:tot]
            else:
                ptr = struct.unpack(u32, val_slice)[0]
                data = read_bytes_at(ptr, min(tot, 4096))
            if typ == 2:
                tags[tag] = data.split(b"\x00", 1)[0].decode("utf-8", errors="replace").strip()
            elif typ == 3 and len(data) >= 2:
                vals = [struct.unpack_from(u16, data, k * 2)[0] for k in range(min(num, len(data) // 2))]
                tags[tag] = vals[0] if len(vals) == 1 else vals
            elif typ == 4 and len(data) >= 4:
                vals = [struct.unpack_from(u32, data, k * 4)[0] for k in range(min(num, len(data) // 4))]
                tags[tag] = vals[0] if len(vals) == 1 else vals
            elif typ == 5 and len(data) >= 8:
                num_v, den_v = struct.unpack_from(u32 + u32[1], data, 0)
                tags[tag] = (num_v / den_v) if den_v else None
        nxt = struct.unpack_from(u32, raw_entries, cnt * 12)[0] if len(raw_entries) >= cnt * 12 + 4 else 0
        return tags, nxt

    ifd0_off = struct.unpack_from(u32, hdr, 4)[0]
    ifd0, _ = read_ifd(ifd0_off)
    orient = int(ifd0.get(274) or 1) if isinstance(ifd0.get(274), int) else 1

    best_loc = None
    best_len = 0
    queue = [ifd0_off]
    visited: set[int] = set()
    while queue:
        cur_off = queue.pop(0)
        if not cur_off or cur_off in visited:
            continue
        visited.add(cur_off)
        tags, nxt = read_ifd(cur_off)
        j_off = tags.get(0x0201)
        j_len = tags.get(0x0202)
        if isinstance(j_off, int) and isinstance(j_len, int) and j_len > best_len and j_off + j_len <= fsize:
            if read_bytes_at(j_off, 2) == b"\xff\xd8":
                best_len = j_len
                best_loc = (j_off, j_len)
        subs = tags.get(0x014A)
        if isinstance(subs, int):
            queue.append(subs)
        elif isinstance(subs, list):
            queue.extend(x for x in subs if isinstance(x, int))
        if nxt:
            queue.append(nxt)

    sub_ptr = ifd0.get(0x8769)
    sub = read_ifd(sub_ptr)[0] if isinstance(sub_ptr, int) else {}
    out: dict[str, Any] = {}
    make = str(ifd0.get(271) or "").strip()
    model = str(ifd0.get(272) or "").strip()
    if make and model:
        out["camera"] = model if make.lower() in model.lower() else f"{make} {model}"
    elif model or make:
        out["camera"] = model or make
    dt = str(sub.get(36867) or sub.get(36868) or ifd0.get(36867) or ifd0.get(306) or "").strip()
    if dt:
        out["taken_at"] = dt
    if sub.get(42036):
        out["lens"] = str(sub[42036]).strip()
    fl = sub.get(37386) or sub.get(41989)
    if isinstance(fl, (int, float)) and fl > 0:
        out["focal"] = f"{int(round(fl))}mm" if abs(fl - round(fl)) < 0.15 else f"{fl:.1f}mm"
    fn = sub.get(33437)
    if isinstance(fn, (int, float)) and fn > 0:
        out["aperture"] = f"f/{int(fn)}" if abs(fn - round(fn)) < 0.05 else f"f/{fn:.1f}"
    et = sub.get(33434)
    if isinstance(et, (int, float)) and et > 0:
        out["shutter"] = f"1/{max(1, int(round(1.0 / et)))}s" if et < 0.5 else f"{et:.1f}s"
    iso = sub.get(34855) or sub.get(34867)
    if isinstance(iso, list) and iso:
        iso = iso[0]
    if isinstance(iso, int) and iso > 0:
        out["iso"] = f"ISO {iso}"
    return out, orient, best_loc


def _read_raw_embedded_jpeg(fpath: Path) -> tuple[bytes | None, int]:
    try:
        _, orient, loc = _parse_raw_tiff_meta_and_preview_loc(fpath)
        if loc:
            off, length = loc
            with fpath.open("rb") as f:
                f.seek(off)
                data = f.read(length)
            if data[:2] == b"\xff\xd8":
                return data, orient
        with fpath.open("rb") as f:
            head = f.read(8 * 1024 * 1024)
        best = None
        pos = 0
        while pos < len(head):
            s = head.find(b"\xff\xd8\xff", pos)
            if s < 0:
                break
            e = head.find(b"\xff\xd9", s + 4096)
            if e > s:
                cand = head[s : e + 2]
                if best is None or len(cand) > len(best):
                    best = cand
                pos = e + 2
            else:
                pos = s + 3
        return best, orient
    except Exception:
        return None, 1


def _build_thumbnail_sync(file_path: Path, width: int) -> Path:
    THUMB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    st = file_path.stat()
    key = hashlib.sha1(f"{file_path}|{st.st_mtime_ns}|{st.st_size}|{width}".encode("utf-8")).hexdigest()
    cached = THUMB_CACHE_DIR / f"{key}.jpg"
    if cached.exists() and cached.stat().st_size > 0:
        return cached

    tmp = THUMB_CACHE_DIR / f"{key}_{secrets.token_hex(4)}.tmp"
    is_raw = file_path.suffix.lower() in RAW_IMAGE_EXTS
    raw_ori = 1
    if is_raw:
        jpg_bytes, raw_ori = _read_raw_embedded_jpeg(file_path)
        if not jpg_bytes:
            raise RuntimeError("该 RAW 文件不含可提取的预览图")
        im_ctx = Image.open(io.BytesIO(jpg_bytes))
    else:
        im_ctx = Image.open(file_path)

    with im_ctx as im:
        # JPEG DCT 快速 1/2~1/8 降采样解码，大幅降低大图 CPU 耗时
        if (im.format or "").upper() == "JPEG":
            try:
                im.draft("RGB", (width * 2, width * 2))
            except Exception:
                pass
        j_ex = im.getexif()
        j_ori = int(j_ex.get(274, 1)) if j_ex else 1
        if j_ori != 1:
            im = ImageOps.exif_transpose(im)
        elif is_raw and raw_ori != 1:
            im = _apply_pil_orientation(im, raw_ori)
        if im.mode not in ("RGB", "L"):
            if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                bg = Image.new("RGB", im.size, (255, 255, 255))
                im_rgba = im.convert("RGBA")
                bg.paste(im_rgba, mask=im_rgba.split()[-1])
                im = bg
            else:
                im = im.convert("RGB")
        elif im.mode == "L":
            im = im.convert("RGB")
        resample = Image.Resampling.BILINEAR if width <= 400 else Image.Resampling.LANCZOS
        quality = 72 if width <= 400 else 86
        im.thumbnail((width, width), resample)
        im.save(tmp, format="JPEG", quality=quality)
    tmp.replace(cached)
    _prune_thumb_cache()
    return cached


def _extract_xmp_create_date(im: Image.Image) -> str:
    try:
        xmp_raw = im.info.get("xmp") or im.info.get("XML:com.adobe.xmp") or b""
        if isinstance(xmp_raw, str):
            xmp_raw = xmp_raw.encode("utf-8", errors="ignore")
        if not xmp_raw and hasattr(im, "applist"):
            for seg, payload in getattr(im, "applist", []) or []:
                if seg == "APP1" and isinstance(payload, (bytes, bytearray)) and b"http://ns.adobe.com/xap/1.0/" in payload[:64]:
                    xmp_raw = bytes(payload)
                    break
        if xmp_raw:
            for pat in (
                rb'exif:DateTimeOriginal=["\'](\d{4}[-:]\d{2}[-:]\d{2}[T ]\d{2}:\d{2}(?::\d{2})?)',
                rb'<exif:DateTimeOriginal>(\d{4}[-:]\d{2}[-:]\d{2}[T ]\d{2}:\d{2}(?::\d{2})?)',
                rb'xmp:CreateDate=["\'](\d{4}[-:]\d{2}[-:]\d{2}[T ]\d{2}:\d{2}(?::\d{2})?)',
                rb'<xmp:CreateDate>(\d{4}[-:]\d{2}[-:]\d{2}[T ]\d{2}:\d{2}(?::\d{2})?)',
            ):
                m = re.search(pat, xmp_raw)
                if m:
                    return m.group(1).decode("ascii", errors="ignore").replace("T", " ").replace("-", ":")
    except Exception:
        pass
    return ""


def _clean_exif_str(val: Any) -> str:
    return str(val or "").replace("\x00", "").strip()


def _extract_exif_meta(im: Image.Image) -> dict[str, Any]:
    out: dict[str, Any] = {}
    try:
        exif = im.getexif()
        if not exif:
            return out
        w, h = im.size
        if exif.get(274) in (5, 6, 7, 8):
            w, h = h, w
        out["width"] = w
        out["height"] = h

        make = _clean_exif_str(exif.get(271))
        model = _clean_exif_str(exif.get(272))
        if make and model:
            out["camera"] = model if make.lower() in model.lower() else f"{make} {model}"
        elif model or make:
            out["camera"] = model or make

        dt_mod = _clean_exif_str(exif.get(306))
        ifd = None
        try:
            ifd = exif.get_ifd(0x8769)
        except Exception:
            ifd = None
        exif_dto = _clean_exif_str(
            (ifd.get(36867) if ifd else None)
            or (ifd.get(36868) if ifd else None)
            or exif.get(36867)
        )
        xmp_dt = _extract_xmp_create_date(im)
        # If an editor overwrote EXIF DateTimeOriginal with save time while XMP CreateDate kept earlier shutter time, prefer the earlier one
        if exif_dto and xmp_dt and xmp_dt[:19] < exif_dto[:19] and xmp_dt[:4] >= "2000":
            dto = xmp_dt
        else:
            dto = exif_dto or xmp_dt or dt_mod
        if dto:
            out["taken_at"] = dto

        if ifd:
            lens = _clean_exif_str(ifd.get(42036))
            if lens:
                out["lens"] = lens
            fl = ifd.get(37386)
            if fl:
                try:
                    fv = float(fl)
                    out["focal_length"] = f"{int(round(fv))}mm" if abs(fv - round(fv)) < 0.05 else f"{fv:.1f}mm"
                except Exception:
                    pass
            fn = ifd.get(33437)
            if fn:
                try:
                    av = float(fn)
                    out["aperture"] = f"f/{av:.1f}".rstrip("0").rstrip(".")
                except Exception:
                    pass
            et = ifd.get(33434)
            if et:
                try:
                    ev = float(et)
                    if ev > 0:
                        out["shutter"] = f"1/{int(round(1.0 / ev))}s" if ev < 0.5 else f"{ev:.1f}s"
                except Exception:
                    pass
            iso = ifd.get(34855)
            if iso:
                if isinstance(iso, (tuple, list)) and iso:
                    iso = iso[0]
                out["iso"] = f"ISO {iso}"
    except Exception:
        pass
    return out


def _build_video_thumbnail_sync(file_path: Path, width: int) -> Path:
    THUMB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    st = file_path.stat()
    key = hashlib.sha1(f"vid|{file_path}|{st.st_mtime_ns}|{st.st_size}|{width}".encode("utf-8")).hexdigest()
    cached = THUMB_CACHE_DIR / f"{key}.jpg"
    if cached.exists() and cached.stat().st_size > 0:
        return cached

    import ctypes
    import win32gui
    import win32ui

    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", ctypes.c_ulong),
            ("Data2", ctypes.c_ushort),
            ("Data3", ctypes.c_ushort),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class _SIZE(ctypes.Structure):
        _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]

    iid = _GUID(0xBCC18B79, 0xBA16, 0x442F, (ctypes.c_ubyte * 8)(0x80, 0xC4, 0x8A, 0x59, 0xC3, 0x0C, 0x46, 0x3B))
    ole32 = ctypes.windll.ole32
    shell32 = ctypes.windll.shell32
    ole32.CoInitialize(None)
    ptr = ctypes.c_void_p()
    try:
        hr = shell32.SHCreateItemFromParsingName(
            ctypes.c_wchar_p(str(file_path)), None, ctypes.byref(iid), ctypes.byref(ptr)
        )
        if hr != 0 or not ptr.value:
            raise RuntimeError(f"SHCreateItemFromParsingName failed ({hr:#x})")
        vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        get_image = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, _SIZE, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(vtable[3])
        release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtable[2])
        hbm = ctypes.c_void_p()
        req_sz = max(160, min(width, 480))
        hr2 = get_image(ptr, _SIZE(req_sz, req_sz), 0x08 | 0x01, ctypes.byref(hbm))
        release(ptr)
        ptr = ctypes.c_void_p()
        if hr2 != 0 or not hbm.value:
            raise RuntimeError(f"GetImage failed ({hr2:#x})")
        hbitmap = hbm.value
        try:
            bmp_info = win32gui.GetObject(hbitmap)
            bw, bh = bmp_info.bmWidth, bmp_info.bmHeight
            hdc_raw = win32gui.GetDC(0)
            try:
                hdc = win32ui.CreateDCFromHandle(hdc_raw)
                memdc = hdc.CreateCompatibleDC()
                bmp = win32ui.CreateBitmapFromHandle(hbitmap)
                memdc.SelectObject(bmp)
                bits = bmp.GetBitmapBits(True)
                img = Image.frombuffer("RGB", (bw, bh), bits, "raw", "BGRX", 0, 1).copy()
                memdc.DeleteDC()
                hdc.DeleteDC()
            finally:
                win32gui.ReleaseDC(0, hdc_raw)
        finally:
            win32gui.DeleteObject(hbitmap)
    finally:
        if ptr.value:
            vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtable[2])(ptr)
        ole32.CoUninitialize()

    img.thumbnail((width, width), Image.Resampling.BILINEAR)
    tmp = THUMB_CACHE_DIR / f"{key}_{secrets.token_hex(4)}.tmp"
    img.save(tmp, format="JPEG", quality=76)
    tmp.replace(cached)
    _prune_thumb_cache()
    return cached


def _get_image_meta_sync(file_path: Path) -> dict[str, Any]:
    st = file_path.stat()
    ext = file_path.suffix.lower()
    meta: dict[str, Any] = {
        "name": file_path.name,
        "size": int(st.st_size),
        "width": 0,
        "height": 0,
        "format": ext.lstrip(".").upper(),
    }
    if ext in RAW_IMAGE_EXTS:
        try:
            raw_ex, orient, loc = _parse_raw_tiff_meta_and_preview_loc(file_path)
            meta.update(raw_ex)
            if loc:
                off, length = loc
                with file_path.open("rb") as f:
                    f.seek(off)
                    jpg_b = f.read(length)
                with Image.open(io.BytesIO(jpg_b)) as im:
                    w, h = im.size
                    j_ex = im.getexif()
                    j_ori = int(j_ex.get(274, 1)) if j_ex else 1
                    eff_ori = j_ori if j_ori != 1 else orient
                    if eff_ori in (5, 6, 7, 8):
                        w, h = h, w
                    meta["width"], meta["height"] = w, h
        except Exception:
            pass
        return meta
    if ext in THUMBNAILABLE_EXTS:
        with Image.open(file_path) as im:
            meta["width"], meta["height"] = im.size
            if im.format:
                meta["format"] = im.format
            meta.update(_extract_exif_meta(im))
    return meta


def _cleanup_expired_zips() -> None:
    now = time.time()
    expired = [k for k, v in _zip_tokens.items() if now > v["expires"]]
    for k in expired:
        info = _zip_tokens.pop(k, None)
        if info:
            Path(info["path"]).unlink(missing_ok=True)
    if ZIP_TMP_DIR.exists():
        for p in ZIP_TMP_DIR.glob("*.zip"):
            try:
                if now - p.stat().st_mtime > 1800:
                    p.unlink(missing_ok=True)
            except OSError:
                pass


def _build_zip_sync(file_paths: list[Path], out_zip: Path) -> int:
    ZIP_TMP_DIR.mkdir(parents=True, exist_ok=True)
    used_names: set[str] = set()
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as zf:
        for fp in file_paths:
            arcname = fp.name
            stem = fp.stem
            suffix = fp.suffix
            counter = 1
            while arcname.lower() in used_names:
                arcname = f"{stem} ({counter}){suffix}"
                counter += 1
            used_names.add(arcname.lower())
            zf.write(fp, arcname=arcname)
    return int(out_zip.stat().st_size)


def _extract_docx_text(file_path: Path, max_chars: int = 30000) -> str:
    paragraphs: list[str] = []
    total = 0
    with zipfile.ZipFile(file_path, "r") as zf:
        if "word/document.xml" not in zf.namelist():
            return ""
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    for p in root.findall(".//w:p", ns):
        texts = [t.text for t in p.findall(".//w:t", ns) if t.text]
        line = "".join(texts).strip()
        if line:
            paragraphs.append(line)
            total += len(line) + 1
            if total >= max_chars:
                break
    return "\n\n".join(paragraphs)


def _content_disposition(filename: str, as_attachment: bool) -> str:
    disp = "attachment" if as_attachment else "inline"
    ascii_fallback = "".join(c if 32 <= ord(c) < 127 and c not in '"\\;' else "_" for c in filename) or "file"
    utf8_quoted = urllib.parse.quote(filename, safe="")
    return f'{disp}; filename="{ascii_fallback}"; filename*=UTF-8\'\'{utf8_quoted}'


_PREWARM_STOP = threading.Event()


def _bg_prewarm_vfp2_worker() -> None:
    if np is None:
        return
    if _PREWARM_STOP.wait(4.0):
        return
    try:
        _vfp2_load_disk_cache()
        cand_dirs: list[Path] = []
        seen_d: set[str] = set()
        for raw_d in (
            str(CONFIG.get("gallery_match_dir") or ""),
            str(CONFIG.get("gallery_exif_root") or ""),
            str(Path.home() / "Pictures" / "RAW"),
            str(Path.home() / "Pictures"),
        ):
            if not raw_d:
                continue
            p = Path(raw_d)
            if p.is_dir():
                pk = str(p.resolve()).lower()
                if pk not in seen_d and p.resolve() != BASE_DIR.resolve():
                    seen_d.add(pk)
                    cand_dirs.append(p)
        if not cand_dirs:
            return
        exif_exts = RAW_IMAGE_EXTS | {".jpg", ".jpeg"}
        app_res = BASE_DIR.resolve()
        primary_pool: list[tuple[dict[str, Any], bytes, int, int, dict[str, str]]] = []
        primary_root = cand_dirs[0].resolve()
        for di, root_p in enumerate(cand_dirs[:2]):
            root_res = root_p.resolve()
            files_to_check: list[dict[str, Any]] = []
            for root_s, dirs, files in os.walk(root_res):
                if _PREWARM_STOP.is_set():
                    return
                dirs[:] = [d for d in sorted(dirs) if not d.startswith(".") and d.lower() not in SKIP_LIST_NAMES]
                rp = Path(root_s)
                try:
                    if rp.resolve() == app_res:
                        dirs[:] = []
                        continue
                except OSError:
                    continue
                for fn in sorted(files):
                    if fn.startswith("."):
                        continue
                    fp = rp / fn
                    if fp.suffix.lower() not in exif_exts:
                        continue
                    try:
                        st = fp.stat()
                    except OSError:
                        continue
                    if st.st_size <= 0:
                        continue
                    files_to_check.append({
                        "fp": fp,
                        "path_key": str(fp).lower(),
                        "st": st,
                        "name": fn,
                        "rel": fn,
                        "size": int(st.st_size),
                        "mtime": int(st.st_mtime),
                    })
                    if len(files_to_check) >= 20000:
                        break
                if len(files_to_check) >= 20000:
                    break
            for rec in files_to_check:
                if _PREWARM_STOP.is_set():
                    return
                rgb_b, w96, h96, ex_s = _compute_local_vfp2_and_exif(rec["fp"], rec["st"])
                if di == 0 and rgb_b is not None and w96 >= 12 and h96 >= 12 and _has_real_exif_dict(ex_s):
                    primary_pool.append((rec, rgb_b, w96, h96, ex_s))
            _vfp2_save_disk_cache()
        if primary_pool and not _PREWARM_STOP.is_set():
            _vfp2_get_or_build_group_index(str(primary_root), primary_pool)
    except Exception:
        pass


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    _PREWARM_STOP.clear()
    threading.Thread(target=_bg_prewarm_vfp2_worker, name="vfp2-prewarm", daemon=True).start()
    yield
    _PREWARM_STOP.set()
    global _http_session
    if _http_session is not None and not _http_session.closed:
        await _http_session.close()
        _http_session = None


async def _get_http_session() -> aiohttp.ClientSession:
    global _http_session
    if _http_session is None or _http_session.closed:
        conn = aiohttp.TCPConnector(limit=32, keepalive_timeout=60, ttl_dns_cache=300)
        _http_session = aiohttp.ClientSession(connector=conn)
    return _http_session


app = FastAPI(title="PCFileWeb", docs_url=None, redoc_url=None, openapi_url=None, lifespan=_lifespan)
app.add_middleware(GZipMiddleware, minimum_size=500)


DIRECT_CORS_PREFIXES = ("/api/lan-check", "/api/raw", "/api/upload", "/api/download-zip/", "/api/zip-entry")


def _is_rfc1918_ip(ip_str: str) -> bool:
    import ipaddress as _ipaddr
    s = (ip_str or "").strip().strip("[]")
    if not s:
        return False
    try:
        ip = _ipaddr.ip_address(s)
        if not isinstance(ip, _ipaddr.IPv4Address):
            return False
        return (
            ip in _ipaddr.ip_network("192.168.0.0/16")
            or ip in _ipaddr.ip_network("10.0.0.0/8")
            or ip in _ipaddr.ip_network("172.16.0.0/12")
        )
    except ValueError:
        return False


def _is_allowed_direct_cors_origin(origin: str) -> bool:
    o = (origin or "").strip().lower()
    if not o.startswith("https://"):
        return False
    parsed = urllib.parse.urlparse(o)
    host = (parsed.hostname or "").lower()
    if not host or not host.endswith(".ts.net"):
        return False
    ts_data = _tailscale_cache.get("data") or _probe_tailscale_sync(False)
    my_dns = str(ts_data.get("dns_name") or "").strip().lower().rstrip(".")
    if my_dns and "." in my_dns:
        suffix = my_dns[my_dns.find(".") :]  # e.g. ".tailxxxx.ts.net"
        return host.endswith(suffix)
    return False


def _get_ts_peers_map_sync(force: bool = False) -> dict[str, dict[str, Any]]:
    now = time.time()
    if not force and _ts_peers_cache["data"] and now - _ts_peers_cache["ts"] < 4.0:
        return _ts_peers_cache["data"]
    peers_map: dict[str, dict[str, Any]] = {}
    if TAILSCALE_EXE.exists():
        try:
            creationflags = 0x08000000 if os.name == "nt" else 0
            out = subprocess.run(
                [str(TAILSCALE_EXE), "status", "--json"],
                capture_output=True,
                text=True,
                timeout=2.0,
                creationflags=creationflags,
            )
            if out.returncode == 0 and out.stdout:
                data = json.loads(out.stdout)
                for p in (data.get("Peer") or {}).values():
                    if not isinstance(p, dict):
                        continue
                    cur_addr = str(p.get("CurAddr") or "").strip()
                    relay = str(p.get("Relay") or "").strip()
                    online = bool(p.get("Online"))
                    for ip in (p.get("TailscaleIPs") or []):
                        peers_map[str(ip).strip()] = {
                            "cur_addr": cur_addr,
                            "relay": relay,
                            "online": online,
                        }
        except Exception:
            pass
    _ts_peers_cache["ts"] = now
    _ts_peers_cache["data"] = peers_map
    return peers_map


def _cleanup_upload_tickets() -> None:
    now = time.time()
    expired = [k for k, exp in _upload_tickets.items() if now > exp]
    for k in expired:
        _upload_tickets.pop(k, None)


def _verify_upload_ticket(ticket: str | None) -> bool:
    if not ticket:
        return False
    _cleanup_upload_tickets()
    exp = _upload_tickets.get(ticket.strip())
    return bool(exp and time.time() <= exp)


@app.middleware("http")
async def _tailscale_only_guard(request: Request, call_next):
    if CONFIG.get("tailscale_only", False):
        peer = request.client.host if request.client else ""
        if not _is_tailscale_or_local_ip(peer):
            return JSONResponse(
                {"detail": "已开启「仅允许本机与 Tailscale 内网访问」，陌生局域网访问已被拦截。"},
                status_code=403,
            )
    origin = (request.headers.get("origin") or "").strip()
    path = request.url.path or ""
    cors_ok = bool(
        origin
        and any(path.startswith(p) for p in DIRECT_CORS_PREFIXES)
        and _is_allowed_direct_cors_origin(origin)
    )
    if request.method == "OPTIONS" and cors_ok:
        return Response(
            status_code=204,
            headers={
                "Access-Control-Allow-Origin": origin,
                "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                "Access-Control-Allow-Headers": "Content-Type",
                "Access-Control-Max-Age": "600",
                "Vary": "Origin",
            },
        )
    resp = await call_next(request)
    if cors_ok:
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Access-Control-Expose-Headers"] = "Content-Length, Content-Disposition, Content-Type"
        resp.headers["Vary"] = "Origin"
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    return resp


class LoginReq(BaseModel):
    password: str


class ChangePwdReq(BaseModel):
    old_password: str
    new_password: str


class SendQQReq(BaseModel):
    path: str


class BatchPathsReq(BaseModel):
    paths: list[str]


class FavoriteToggleReq(BaseModel):
    path: str
    name: str = ""


class ShortcutUpdateReq(BaseModel):
    action: str  # add | remove | move_up | move_down | pin_top | reset
    path: str = ""
    name: str = ""


class MkdirReq(BaseModel):
    parent_dir: str
    name: str


class SettingsUpdateReq(BaseModel):
    site_name: str | None = None
    site_icon: str | None = None
    upload_dir: str | None = None
    qq_target_id: str | int | None = None
    llbot_mode: str | None = None
    tailscale_only: bool | None = None


class SessionRevokeReq(BaseModel):
    sid: str | None = None
    others: bool = False


def _get_llbot_mode() -> str:
    mode = str(CONFIG.get("llbot_mode") or "").strip().lower()
    if mode in ("cloud", "local"):
        return mode
    cfg_url = str(CONFIG.get("llbot_ws_url") or "").strip()
    if cfg_url and _is_remote_llbot(cfg_url):
        return "cloud"
    return "local"


def _get_llbot_ws_info() -> tuple[str, str]:
    mode = _get_llbot_mode()
    if mode == "cloud":
        url = str(CONFIG.get("cloud_llbot_ws_url") or CONFIG.get("llbot_ws_url") or CLOUD_LLBOT_DEFAULT_URL).strip()
        token = str(CONFIG.get("llbot_ws_token") or "").strip()
        return url, token
    url = "ws://127.0.0.1:3001"
    token = ""
    try:
        if LLBOT_CONFIG_PATH.exists():
            llcfg = json.loads(LLBOT_CONFIG_PATH.read_text(encoding="utf-8-sig"))
            for conn in llcfg.get("ob11", {}).get("connect", []):
                if conn.get("type") == "ws" and conn.get("enable"):
                    host = conn.get("host") or "127.0.0.1"
                    port = conn.get("port") or 3001
                    url = f"ws://{host}:{port}"
                    token = conn.get("token") or ""
                    break
    except Exception:
        pass
    return url, token


def _is_remote_llbot(ws_url: str) -> bool:
    host = (urllib.parse.urlparse(ws_url).hostname or "").strip().lower()
    return host not in ("", "127.0.0.1", "localhost", "::1")


def _is_tailscale_or_local_ip(ip: str) -> bool:
    s = (ip or "").strip()
    if s in ("127.0.0.1", "::1", "localhost"):
        return True
    parts = s.split(".")
    if len(parts) == 4 and all(p.isdigit() for p in parts):
        p0, p1 = int(parts[0]), int(parts[1])
        return p0 == 100 and 64 <= p1 <= 127
    return False


def _get_real_client_ip(request: Request) -> str:
    """仅当直连来源为可信反代（本机或 Tailscale 内网）时才信任 X-Real-IP / X-Forwarded-For，防伪造绕过限流。"""
    peer = (request.client.host if request.client else "") or "unknown"
    if _is_tailscale_or_local_ip(peer):
        x_real = (request.headers.get("x-real-ip") or "").strip()
        if x_real:
            return x_real
        xff = (request.headers.get("x-forwarded-for") or "").strip()
        if xff:
            first = xff.split(",")[0].strip()
            if first:
                return first
    return peer


def _is_https_request(request: Request) -> bool:
    if request.url.scheme == "https":
        return True
    peer = request.client.host if request.client else ""
    if _is_tailscale_or_local_ip(peer):
        proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
        return proto == "https"
    return False


def _cleanup_llbot_fetch_tokens() -> None:
    now = time.time()
    for k in [k for k, v in _llbot_fetch_tokens.items() if now > v["expires"]]:
        _llbot_fetch_tokens.pop(k, None)


def _is_cloud_path(raw: str | None) -> bool:
    return (raw or "").strip().lower().startswith("cloud://")


def _cloud_rel(raw: str | None) -> str:
    s = (raw or "").strip()
    if s.lower().startswith("cloud://"):
        s = s[8:]
    s = s.replace("\\", "/").strip("/")
    parts = [p for p in s.split("/") if p and p != "."]
    if any(p == ".." for p in parts):
        raise HTTPException(status_code=400, detail="非法云端路径")
    return "/".join(parts)


def _cloud_uri(rel: str) -> str:
    return f"cloud://{rel}" if rel else "cloud://"


def _cloud_fs_info() -> tuple[str, str]:
    base = str(CONFIG.get("cloud_fs_url") or "").strip().rstrip("/")
    tok = str(CONFIG.get("cloud_fs_token") or CONFIG.get("llbot_ws_token") or "").strip()
    return base, tok


async def _cloud_json(
    method: str,
    api_path: str,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    base, tok = _cloud_fs_info()
    headers = {"X-Cloud-Token": tok} if tok else {}
    try:
        sess = await _get_http_session()
        async with sess.request(
            method,
            f"{base}{api_path}",
            params=params,
            json=json_body,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=timeout),
        ) as resp:
            data = await resp.json(content_type=None)
            if resp.status >= 400:
                raise HTTPException(status_code=resp.status, detail=data.get("detail") or f"云端目录报错 ({resp.status})")
            return data
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=503, detail="云端空间云盘接口未启动或暂时离线，请在服务器启动 cloud-fs 服务后重试")


async def _get_cloud_drive_info(force: bool = False) -> dict[str, Any]:
    now = time.time()
    if not force and _cloud_info_cache["data"] is not None and now - _cloud_info_cache["ts"] < 10.0:
        return _cloud_info_cache["data"]
    base, tok = _cloud_fs_info()
    fallback = {
        "name": "云端空间 (24h)",
        "path": "cloud://",
        "online": False,
        "free": 0,
        "used": 0,
        "total": 0,
        "used_percent": 0.0,
    }
    if not base or not tok:
        _cloud_info_cache["ts"] = now
        _cloud_info_cache["data"] = fallback
        return fallback
    try:
        data = await _cloud_json("GET", "/api/info", timeout=1.6)
        res = {
            "name": data.get("name") or "云端空间 (24h)",
            "path": "cloud://",
            "online": True,
            "free": int(data.get("free") or 0),
            "used": int(data.get("used") or 0),
            "total": int(data.get("total") or 0),
            "used_percent": float(data.get("used_percent") or 0.0),
        }
    except Exception:
        res = fallback
    _cloud_info_cache["ts"] = now
    _cloud_info_cache["data"] = res
    return res


def _build_cloud_thumb_sync(img_bytes: bytes, cache_key: str, width: int) -> Path:
    THUMB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha1(f"{cache_key}|{width}".encode("utf-8")).hexdigest()
    out = THUMB_CACHE_DIR / f"cloud_{digest}.jpg"
    if out.exists() and out.stat().st_size > 0:
        return out
    with Image.open(io.BytesIO(img_bytes)) as im:
        im = ImageOps.exif_transpose(im)
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        elif im.mode == "L":
            im = im.convert("RGB")
        im.thumbnail((width, width))
        im.save(out, format="JPEG", quality=82, optimize=True)
    return out


async def _send_cloud_file_via_llbot(cloud_path: str, target_qq: int) -> tuple[str, str]:
    rel = _cloud_rel(cloud_path)
    if not rel:
        raise HTTPException(status_code=400, detail="只能发送文件，不能发送文件夹")
    fname = rel.split("/")[-1]
    ws_url, token = _get_llbot_ws_info()
    container_path = f"/shared/cloud_workspace/{rel}"
    try:
        await _ws_upload_private_file(ws_url, token, target_qq, container_path, fname)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"无法连接云端 LLBot：{e}")
    parent_rel = "/".join(rel.split("/")[:-1])
    return fname, _cloud_uri(parent_rel)


async def _ws_upload_private_file(
    ws_url: str,
    token: str,
    target_qq: int,
    file_param: str,
    display_name: str,
) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    echo_id = f"pcfileweb_{secrets.token_hex(6)}"
    payload = {
        "action": "upload_private_file",
        "params": {
            "user_id": int(target_qq),
            "file": file_param,
            "name": display_name,
        },
        "echo": echo_id,
    }
    sess = await _get_http_session()
    async with sess.ws_connect(ws_url, headers=headers, timeout=12) as ws:
        await ws.send_json(payload)
        deadline = time.time() + 180
        while time.time() < deadline:
            remain = max(1.0, deadline - time.time())
            msg = await ws.receive(timeout=remain)
            if msg.type == aiohttp.WSMsgType.TEXT:
                data = json.loads(msg.data)
                if data.get("echo") == echo_id:
                    if data.get("status") == "ok":
                        return data
                    err_msg = data.get("message") or data.get("wording") or str(data)
                    raise HTTPException(status_code=502, detail=f"LLBot 发送失败：{err_msg}")
            elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                raise HTTPException(status_code=502, detail="LLBot WebSocket 连接异常断开（请核对 Token）")
    raise HTTPException(status_code=504, detail="等待 QQ 上传文件超时（可能文件较大或网络波动）")


async def _send_file_via_llbot(file_path: Path, target_qq: int) -> dict[str, Any]:
    ws_url, token = _get_llbot_ws_info()
    remote = _is_remote_llbot(ws_url)
    fetch_tok = ""
    try:
        if not remote:
            return await _ws_upload_private_file(ws_url, token, target_qq, str(file_path), file_path.name)

        _cleanup_llbot_fetch_tokens()
        fetch_tok = secrets.token_urlsafe(24)
        _llbot_fetch_tokens[fetch_tok] = {
            "path": str(file_path),
            "expires": time.time() + 240,
        }
        port = int(os.environ.get("PCFILEWEB_PORT") or CONFIG.get("port", 8090))
        ts_base = _detect_access_urls().get("tailscale") or f"http://127.0.0.1:{port}"
        fetch_url = f"{ts_base}/api/llbot-fetch/{fetch_tok}"
        try:
            return await _ws_upload_private_file(ws_url, token, target_qq, fetch_url, file_path.name)
        except HTTPException as first_err:
            if first_err.status_code == 502 and file_path.stat().st_size <= 25 * 1024 * 1024:
                b64 = await asyncio.to_thread(lambda: base64.b64encode(file_path.read_bytes()).decode("ascii"))
                return await _ws_upload_private_file(ws_url, token, target_qq, f"base64://{b64}", file_path.name)
            raise
    except HTTPException:
        raise
    except Exception as e:
        hint = (
            "无法连接云端 LLBot（请确认云端 LLBot 正向 WS 3001 已启用、Token 一致且 Tailscale 在线）"
            if remote
            else "无法连接本地 LLBot（请确认桌面 LLBot 正在运行且小号已登录）"
        )
        raise HTTPException(status_code=503, detail=f"{hint}：{e}")
    finally:
        if fetch_tok:
            _llbot_fetch_tokens.pop(fetch_tok, None)


@app.get("/")
async def serve_index(request: Request) -> Response:
    st = INDEX_HTML_PATH.stat()
    etag = f'W/"{st.st_mtime_ns:x}-{st.st_size:x}"'
    if (request.headers.get("if-none-match") or "").strip() == etag:
        return Response(
            status_code=304,
            headers={"ETag": etag, "Cache-Control": "no-cache"},
        )
    return HTMLResponse(
        INDEX_HTML_PATH.read_text(encoding="utf-8"),
        headers={
            "ETag": etag,
            "Cache-Control": "no-cache",
        },
    )


def _ensure_apple_touch_icon() -> Path:
    custom_path = BASE_DIR / "custom_icon.png"
    if custom_path.exists() and custom_path.stat().st_size > 0:
        return custom_path
    THUMB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    icon_path = THUMB_CACHE_DIR / "apple_touch_icon_180.png"
    if not icon_path.exists() or icon_path.stat().st_size == 0:
        scale = 2
        sz = 180 * scale
        img = Image.new("RGBA", (sz, sz), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle([0, 0, sz - 1, sz - 1], radius=40 * scale, fill=(0, 122, 255, 255))
        # White folder silhouette
        draw.rounded_rectangle([34 * scale, 50 * scale, 82 * scale, 84 * scale], radius=10 * scale, fill=(255, 255, 255, 255))
        draw.polygon([(70 * scale, 50 * scale), (86 * scale, 50 * scale), (96 * scale, 64 * scale), (70 * scale, 64 * scale)], fill=(255, 255, 255, 255))
        draw.rounded_rectangle([34 * scale, 62 * scale, 146 * scale, 130 * scale], radius=14 * scale, fill=(255, 255, 255, 255))
        img = img.resize((180, 180), Image.Resampling.LANCZOS)
        # Flatten on solid #007AFF background for crisp iOS Home Screen icon
        bg = Image.new("RGB", (180, 180), (0, 122, 255))
        bg.paste(img, (0, 0), img)
        bg.save(icon_path, format="PNG", optimize=True)
    return icon_path


@app.get("/gallery")
@app.get("/gallery/")
async def serve_gallery(request: Request) -> Response:
    if not GALLERY_HTML_PATH.is_file():
        raise HTTPException(status_code=404, detail="暗房画廊页面不存在")
    st = GALLERY_HTML_PATH.stat()
    etag = f'W/"{st.st_mtime_ns:x}-{st.st_size:x}"'
    if (request.headers.get("if-none-match") or "").strip() == etag:
        return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "no-cache"})
    return HTMLResponse(
        GALLERY_HTML_PATH.read_text(encoding="utf-8"),
        headers={"ETag": etag, "Cache-Control": "no-cache"},
    )


_gallery_list_cache: dict[str, Any] = {"ts": 0.0, "data": None, "etag": ""}


def _invalidate_local_gallery_cache() -> None:
    _gallery_list_cache["ts"] = 0.0
    _gallery_list_cache["data"] = None
    _gallery_list_cache["etag"] = ""


@app.get("/api/gallery/list")
async def api_gallery_list(
    request: Request,
    pcfileweb_session: str | None = Cookie(default=None),
) -> Response:
    _require_auth(pcfileweb_session)
    now = time.monotonic()
    data = _gallery_list_cache.get("data")
    etag = _gallery_list_cache.get("etag") or ""
    if data is None or (now - float(_gallery_list_cache.get("ts") or 0.0)) > 4.0:
        data = await _cloud_json("GET", "/api/gallery/list")
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        etag = f'W/"{hashlib.sha1(raw).hexdigest()[:16]}"'
        _gallery_list_cache["ts"] = now
        _gallery_list_cache["data"] = data
        _gallery_list_cache["etag"] = etag
    inm = (request.headers.get("if-none-match") or "").strip()
    if etag and inm == etag:
        return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "no-cache"})
    return JSONResponse(data, headers={"ETag": etag, "Cache-Control": "no-cache"})


@app.get("/api/gallery/similar")
async def api_gallery_similar(
    path: str = Query(...),
    limit: int = Query(6),
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    return await _cloud_json("GET", "/api/gallery/similar", params={"path": path, "limit": str(limit)})


@app.get("/api/gallery/thumb")
async def api_gallery_thumb(
    path: str = Query(...),
    w: int = Query(480),
    v: str = Query(""),
    pcfileweb_session: str | None = Cookie(default=None),
) -> Response:
    _require_auth(pcfileweb_session)
    w_raw = int(w or 480)
    w_clamped = 180 if w_raw <= 220 else (480 if w_raw <= 680 else (1280 if w_raw <= 1350 else (1800 if w_raw <= 1900 else 2048)))
    v_clean = (v or "").strip()[:64]
    cc = "private, max-age=604800, immutable" if v_clean else "private, max-age=86400"
    cached_file: Path | None = None
    if v_clean:
        THUMB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        ckey = hashlib.sha1(f"gal|{path}|{w_clamped}|{v_clean}".encode("utf-8")).hexdigest()
        cached_file = THUMB_CACHE_DIR / f"gal_{ckey}.webp"
        if cached_file.is_file() and cached_file.stat().st_size > 0:
            return FileResponse(path=str(cached_file), media_type="image/webp", headers={"Cache-Control": cc})
    base, tok = _cloud_fs_info()
    headers = {"X-Cloud-Token": tok} if tok else {}
    sess = await _get_http_session()
    try:
        async with sess.get(
            f"{base}/api/gallery/thumb",
            params={"path": path, "w": str(w_clamped)},
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=25),
        ) as resp:
            raw = await resp.read()
            if resp.status >= 400:
                raise HTTPException(status_code=resp.status, detail="读取画廊缩略图失败")
            ctype = resp.headers.get("Content-Type") or "image/webp"
            if cached_file is not None and "webp" in ctype.lower() and 0 < len(raw) < 2 * 1024 * 1024:
                try:
                    tmp_p = THUMB_CACHE_DIR / f"{cached_file.stem}_{secrets.token_hex(4)}.tmp"
                    tmp_p.write_bytes(raw)
                    tmp_p.replace(cached_file)
                    _prune_thumb_cache()
                except Exception:
                    pass
            return Response(content=raw, media_type=ctype, headers={"Cache-Control": cc})
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"连接云端画廊失败：{e}")


@app.get("/api/gallery/raw")
async def api_gallery_raw(
    path: str = Query(...),
    download: int = Query(1),
    pcfileweb_session: str | None = Cookie(default=None),
):
    _require_auth(pcfileweb_session)
    base, tok = _cloud_fs_info()
    headers = {"X-Cloud-Token": tok} if tok else {}
    sess = await _get_http_session()
    try:
        resp = await sess.get(
            f"{base}/api/gallery/raw",
            params={"path": path, "download": str(download)},
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=120),
        )
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"连接云端画廊失败：{e}")
    if resp.status >= 400:
        resp.release()
        raise HTTPException(status_code=resp.status, detail="读取画廊原片失败")
    fname = path.replace("\\", "/").rsplit("/", 1)[-1] or "photo.jpg"
    ctype = resp.headers.get("Content-Type") or mimetypes.guess_type(fname)[0] or "image/jpeg"
    is_danger, force_attach = _is_dangerous_inline(fname, ctype)
    out_hdrs = {
        "Content-Disposition": _content_disposition(fname, as_attachment=(bool(download) or force_attach)),
        "Cache-Control": "private, max-age=3600",
        "X-Content-Type-Options": "nosniff",
    }
    if is_danger:
        out_hdrs["Content-Security-Policy"] = "sandbox; default-src 'none'; style-src 'unsafe-inline'"
    if resp.headers.get("Content-Length"):
        out_hdrs["Content-Length"] = resp.headers["Content-Length"]

    async def _stream():
        try:
            async for chunk in resp.content.iter_chunked(256 * 1024):
                yield chunk
        finally:
            resp.release()

    return StreamingResponse(_stream(), status_code=resp.status, media_type=ctype, headers=out_hdrs)


@app.post("/api/gallery/upload")
async def api_gallery_upload(
    files: list[UploadFile] = File(...),
    album: str = Form(default=""),
    overwrite: str = Form(default="0"),
    replace_rel: str = Form(default=""),
    pcfileweb_session: str | None = Cookie(default=None),
) -> JSONResponse:
    _require_auth(pcfileweb_session)
    base, tok = _cloud_fs_info()
    clean_album = "".join("_" if c in '\\/:*?"<>|' else c for c in (album or "")).strip().strip(".")
    rel_dir = f"摄影画廊/{clean_album}" if clean_album else "摄影画廊"
    ov_flag = "1" if (overwrite or "").strip().lower() in ("1", "true", "yes") else "0"
    saved: list[str] = []
    overwritten_cnt = 0
    sess = await _get_http_session()
    for uf in files:
        orig = Path(uf.filename or "photo.jpg").name
        ext = Path(orig).suffix.lower()
        if ext not in ({".jpg", ".jpeg", ".png", ".webp", ".bmp", ".heic", ".avif"} | RAW_IMAGE_EXTS):
            continue
        uf.file.seek(0, os.SEEK_END)
        fsize = uf.file.tell()
        uf.file.seek(0)

        async def _chunk_gen(upload_f=uf):
            while True:
                chunk = await upload_f.read(512 * 1024)
                if not chunk:
                    break
                yield chunk

        hdrs = {"Content-Length": str(fsize)}
        if tok:
            hdrs["X-Cloud-Token"] = tok
        params = {"target_dir": rel_dir, "filename": orig, "overwrite": ov_flag}
        if ov_flag == "1" and replace_rel and len(files) == 1:
            params["replace_rel"] = replace_rel.strip()
        try:
            async with sess.post(
                f"{base}/api/upload",
                params=params,
                headers=hdrs,
                data=_chunk_gen(),
                timeout=aiohttp.ClientTimeout(total=300),
            ) as resp:
                res = await resp.json(content_type=None)
                if resp.status >= 400:
                    raise HTTPException(status_code=resp.status, detail=res.get("detail") or "上传作品失败")
                saved.append(res.get("name") or orig)
                if res.get("overwritten"):
                    overwritten_cnt += int(res.get("overwritten") or 1)
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=503, detail=f"上传到云端画廊失败：{e}")
    _cloud_info_cache["ts"] = 0.0
    _invalidate_local_gallery_cache()
    if saved:
        _record_activity("upload", f"暗房画廊收录 {len(saved)} 张作品", f"cloud://{rel_dir}", path=f"cloud://{rel_dir}")
    return JSONResponse({
        "ok": True,
        "count": len(saved),
        "saved": saved,
        "overwritten": overwritten_cnt,
        "album": clean_album or "默认画廊",
    })


class GalleryDeleteReq(BaseModel):
    path: str = ""
    paths: list[str] = []


class GalleryMoveReq(BaseModel):
    paths: list[str]
    album: str = ""


@app.post("/api/gallery/delete")
async def api_gallery_delete(
    req: GalleryDeleteReq,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    payload: dict[str, Any] = {"paths": req.paths} if req.paths else {"path": req.path}
    res = await _cloud_json("POST", "/api/gallery/delete", json_body=payload)
    _invalidate_local_gallery_cache()
    return res


@app.post("/api/gallery/move")
async def api_gallery_move(
    req: GalleryMoveReq,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    res = await _cloud_json("POST", "/api/gallery/move", json_body={"paths": req.paths, "album": req.album})
    _invalidate_local_gallery_cache()
    return res


@app.post("/api/gallery/rename-album")
async def api_gallery_rename_album(
    request: Request,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    body = await request.json()
    res = await _cloud_json("POST", "/api/gallery/rename-album", json_body=body if isinstance(body, dict) else {})
    _invalidate_local_gallery_cache()
    return res


@app.post("/api/gallery/meta")
async def api_gallery_meta(
    request: Request,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    body = await request.json()
    res = await _cloud_json("POST", "/api/gallery/meta", json_body=body if isinstance(body, dict) else {})
    _invalidate_local_gallery_cache()
    return res


@app.post("/api/gallery/auto-match-exif")
async def api_gallery_auto_match_exif(
    request: Request,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    body = await request.json()
    res = await _cloud_json("POST", "/api/gallery/auto-match-exif", json_body=body if isinstance(body, dict) else {})
    if isinstance(body, dict) and isinstance(body.get("pairs"), list):
        _invalidate_local_gallery_cache()
    return res


@app.post("/api/gallery/zip")
async def api_gallery_zip_prepare(
    request: Request,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    body = await request.json()
    return await _cloud_json("POST", "/api/gallery/zip", json_body=body if isinstance(body, dict) else {}, timeout=120.0)


@app.get("/api/gallery/zip/{tok}")
async def api_gallery_zip_download(
    tok: str,
    pcfileweb_session: str | None = Cookie(default=None),
):
    _require_auth(pcfileweb_session)
    clean_tok = re.sub(r"[^A-Za-z0-9_-]", "", tok or "")
    if not clean_tok:
        raise HTTPException(status_code=400, detail="无效的打包下载令牌")
    base, cloud_tok = _cloud_fs_info()
    headers = {"X-Cloud-Token": cloud_tok} if cloud_tok else {}
    sess = await _get_http_session()
    try:
        resp = await sess.get(
            f"{base}/api/gallery/zip/{clean_tok}",
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=300),
        )
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"连接云端画廊失败：{e}")
    if resp.status >= 400:
        resp.release()
        raise HTTPException(status_code=resp.status, detail="打包下载链接已过期或不存在，请重新打包")
    out_hdrs = {
        "Content-Disposition": resp.headers.get("Content-Disposition") or _content_disposition("gallery_photos.zip", as_attachment=True),
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    }
    if resp.headers.get("Content-Length"):
        out_hdrs["Content-Length"] = resp.headers["Content-Length"]

    async def _stream():
        try:
            async for chunk in resp.content.iter_chunked(256 * 1024):
                yield chunk
        finally:
            resp.release()

    return StreamingResponse(_stream(), status_code=resp.status, media_type="application/zip", headers=out_hdrs)


def _normalize_gallery_exif_dict(raw_meta: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    cam = _clean_exif_str(raw_meta.get("camera") or raw_meta.get("model"))
    cam = re.sub(r"^(NIKON CORPORATION)\s+(NIKON\b)", r"\2", cam, flags=re.I)
    cam = re.sub(r"^(SONY)\s+(SONY\b|ILCE|DSC)", r"\2", cam, flags=re.I)
    if cam:
        out["model"] = cam[:80]
    if raw_meta.get("lens"):
        clean_lens = _clean_exif_str(raw_meta["lens"])
        if clean_lens:
            out["lens"] = clean_lens[:80]
    fl = raw_meta.get("focal") or raw_meta.get("focal_length")
    if fl:
        out["focal"] = _clean_exif_str(fl)[:40]
    ap = raw_meta.get("fnumber") or raw_meta.get("aperture")
    if ap:
        out["fnumber"] = _clean_exif_str(ap)[:40]
    sh = raw_meta.get("exposure") or raw_meta.get("shutter")
    if sh:
        out["exposure"] = _clean_exif_str(sh)[:40]
    if raw_meta.get("iso"):
        out["iso"] = _clean_exif_str(raw_meta["iso"])[:40]
    dt_raw = _clean_exif_str(raw_meta.get("taken_at"))
    m_dt = re.match(r"(\d{4})[:.\-/](\d{2})[:.\-/](\d{2})(?:[T\s]+(\d{2}):(\d{2}))?", dt_raw)
    if m_dt:
        out["taken_at"] = f"{m_dt.group(1)}.{m_dt.group(2)}.{m_dt.group(3)}"
        if m_dt.group(4) and m_dt.group(5):
            out["taken_time"] = f"{m_dt.group(4)}:{m_dt.group(5)}"
    return out


def _extract_gallery_exif_local(fpath: Path) -> dict[str, str]:
    ext = fpath.suffix.lower()
    try:
        if ext in RAW_IMAGE_EXTS:
            raw_m, _, _ = _parse_raw_tiff_meta_and_preview_loc(fpath)
            return _normalize_gallery_exif_dict(raw_m)
        with Image.open(fpath) as im:
            meta = _extract_exif_meta(im)
            return _normalize_gallery_exif_dict(meta)
    except Exception:
        return {}


def _stem_lookup_keys(stem: str) -> list[str]:
    s = (stem or "").strip().lower()
    if not s:
        return []
    keys = [s]
    # Strip trailing copy numbers like " (1)", "(1)", " - copy"
    no_paren = re.sub(r"\s*\(\d+\)\s*$", "", s).strip()
    if no_paren and no_paren not in keys:
        keys.append(no_paren)
    # Handle common Photoshop export variants: _DSC34021 -> _DSC3402, _DSC3402_ps / _DSC3402-edit -> _DSC3402
    base_s = no_paren or s
    cleaned = re.sub(r"[\s_\-]*(?:ps|edit|edited|final|copy|export|v\d+|修图|精修)$", "", base_s, flags=re.I)
    if cleaned and cleaned not in keys:
        keys.append(cleaned)
    m_dsc = re.match(r"^(_?(?:dsc|img|pxl|r|z)_?\d{4})\d$", base_s)
    if m_dsc and m_dsc.group(1) not in keys:
        keys.append(m_dsc.group(1))
    m_num = re.match(r"^([a-z_]*\d{4,5})[_\-\s(].+$", base_s)
    if m_num and m_num.group(1) not in keys:
        keys.append(m_num.group(1))
    # Extract embedded camera filename token (e.g. "修图__DSC4007" or "20260722_DSC_0347")
    m_emb = re.search(r"(_?dsc_?\d{4,5}|(?:img|pxl)_?\d{4,5})", base_s)
    if m_emb and m_emb.group(1) not in keys:
        keys.append(m_emb.group(1))
    return keys


def _scan_pc_sync_candidates(
    source_dir: Path,
    exif_root: Path | None,
    album: str,
    include_raw: bool,
    cloud_photos: list[dict[str, Any]],
    auto_subalbum: bool = False,
) -> dict[str, Any]:
    gal_exts = ({".jpg", ".jpeg", ".png", ".webp", ".bmp", ".heic", ".avif"} | (RAW_IMAGE_EXTS if include_raw else set()))
    target_alb = album or "默认画廊"
    # Build cloud lookup by (album, name_lower) AND cross-album (name_lower, size) to prevent duplicate uploads
    cloud_by_alb_name: dict[tuple[str, str], dict[str, Any]] = {}
    cloud_by_name_size: dict[tuple[str, int], str] = {}
    for cp in cloud_photos:
        ca = str(cp.get("album") or "默认画廊")
        cn = str(cp.get("name") or "").lower()
        csz = int(cp.get("size") or 0)
        cloud_by_alb_name[(ca, cn)] = cp
        if cn and csz > 0:
            cloud_by_name_size[(cn, csz)] = ca

    # Build read-only EXIF source index (prefer RAW over JPG if same stem)
    exif_sources: dict[str, Path] = {}
    if exif_root and exif_root.is_dir():
        exif_exts = RAW_IMAGE_EXTS | {".jpg", ".jpeg"}
        scanned_ex = 0
        for root_s, dirs, files in os.walk(exif_root):
            dirs[:] = [d for d in sorted(dirs) if not d.startswith(".")]
            rp = Path(root_s)
            for fn in files:
                if fn.startswith("."):
                    continue
                fp = rp / fn
                ex_l = fp.suffix.lower()
                if ex_l not in exif_exts:
                    continue
                scanned_ex += 1
                if scanned_ex > 5000:
                    break
                st_key = fp.stem.lower()
                prev = exif_sources.get(st_key)
                if prev is None or (ex_l in RAW_IMAGE_EXTS and prev.suffix.lower() not in RAW_IMAGE_EXTS):
                    exif_sources[st_key] = fp
            if scanned_ex > 5000:
                break

    items: list[dict[str, Any]] = []
    skipped = 0
    total_local = 0
    src_resolved = source_dir.resolve()
    for root_s, dirs, files in os.walk(source_dir):
        dirs[:] = [d for d in sorted(dirs) if not d.startswith(".")]
        rp = Path(root_s)
        try:
            rel_dir_parts = rp.resolve().relative_to(src_resolved).parts
        except Exception:
            rel_dir_parts = ()
        sub_folder = rel_dir_parts[0] if rel_dir_parts else ""
        for fn in sorted(files):
            if fn.startswith("."):
                continue
            fp = rp / fn
            ext = fp.suffix.lower()
            if ext not in gal_exts:
                continue
            try:
                st = fp.stat()
            except OSError:
                continue
            if st.st_size <= 0:
                continue
            total_local += 1
            if total_local > 400:
                break
            item_alb = target_alb
            if auto_subalbum and sub_folder:
                clean_sub = "".join("_" if c in '\\/:*?"<>|' else c for c in sub_folder).strip().strip(".")
                if clean_sub:
                    item_alb = clean_sub
            existing = cloud_by_alb_name.get((item_alb, fn.lower()))
            if existing and int(existing.get("size") or 0) == int(st.st_size):
                skipped += 1
                continue
            # Also skip if exact same filename + exact same byte size already exists in any gallery album
            if not existing and (fn.lower(), int(st.st_size)) in cloud_by_name_size:
                skipped += 1
                continue
            status = "updated" if existing else "new"
            native_ex = _extract_gallery_exif_local(fp)
            has_native = bool(native_ex.get("model") or native_ex.get("focal") or native_ex.get("fnumber"))
            borrowed_ex: dict[str, str] = {}
            borrowed_from = ""
            if not has_native and exif_sources:
                for k in _stem_lookup_keys(fp.stem):
                    cand_p = exif_sources.get(k)
                    if cand_p and cand_p.resolve() != fp.resolve():
                        b_ex = _extract_gallery_exif_local(cand_p)
                        if b_ex.get("model") or b_ex.get("focal") or b_ex.get("fnumber"):
                            borrowed_ex = b_ex
                            borrowed_from = cand_p.name
                            break
            items.append({
                "path": str(fp),
                "name": fn,
                "size": int(st.st_size),
                "mtime": int(st.st_mtime),
                "album": item_alb,
                "sub_folder": sub_folder,
                "status": status,
                "is_raw": ext in RAW_IMAGE_EXTS,
                "has_native_exif": has_native,
                "native_exif": native_ex if has_native else {},
                "borrowed_exif": borrowed_ex,
                "borrowed_from": borrowed_from,
            })
        if total_local > 400:
            break
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return {
        "ok": True,
        "source_dir": str(source_dir),
        "exif_root": str(exif_root) if exif_root else "",
        "album": target_alb,
        "auto_subalbum": auto_subalbum,
        "total_local": total_local,
        "skipped_count": skipped,
        "items": items,
    }


@app.get("/api/pc-gallery-sync/config")
async def api_gallery_pc_sync_config(pcfileweb_session: str | None = Cookie(default=None)) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    def_src = str(CONFIG.get("gallery_sync_dir") or "").strip()
    def_exif = str(CONFIG.get("gallery_exif_root") or "").strip()
    if not def_src:
        for cand in (Path.home() / "Pictures", Path.home() / "Desktop"):
            if cand.is_dir():
                def_src = str(cand)
                break
    if not def_exif:
        for cand in (Path.home() / "Pictures",):
            if cand.is_dir():
                def_exif = str(cand)
                break
    recent_match_dirs = CONFIG.get("gallery_match_recent") if isinstance(CONFIG.get("gallery_match_recent"), list) else []
    match_dir = str(CONFIG.get("gallery_match_dir") or def_exif or "")
    quick_cands: list[str] = []
    for cand in (
        def_src,
        str(Path.home() / "Pictures" / "Export"),
        str(Path.home() / "Pictures"),
        str(Path.home() / "Pictures"),
        str(Path.home() / "Desktop"),
    ):
        if cand and Path(cand).is_dir() and cand not in quick_cands:
            quick_cands.append(cand)
    match_cands: list[str] = []
    for cand in (
        [match_dir]
        + [str(x) for x in recent_match_dirs if isinstance(x, str)]
        + [def_exif, str(Path.home() / "Pictures" / "RAW"), str(Path.home() / "Pictures"), str(Path.home() / "Pictures")]
    ):
        if cand and Path(cand).is_dir() and cand not in match_cands:
            match_cands.append(cand)
    return {
        "ok": True,
        "pc_online": True,
        "source_dir": def_src,
        "exif_root": def_exif,
        "match_dir": match_dir,
        "album": str(CONFIG.get("gallery_sync_album") or ""),
        "auto_subalbum": bool(CONFIG.get("gallery_sync_auto_subalbum")),
        "suggestions": quick_cands[:6],
        "match_suggestions": match_cands[:6],
    }


@app.get("/api/pc-gallery-sync/dirs")
async def api_gallery_pc_sync_dirs(
    path: str = Query(""),
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    raw = (path or "").strip()
    if not raw:
        drives = _get_drives()
        return {
            "ok": True,
            "path": "",
            "parent": "",
            "dirs": [{"name": d["name"], "path": d["path"]} for d in drives],
        }
    cur = _resolve_existing_path(raw)
    if not cur.is_dir():
        cur = cur.parent
    parent_s = "" if cur.parent == cur else str(cur.parent)
    dirs_out: list[dict[str, Any]] = []
    app_res = BASE_DIR.resolve()
    try:
        for entry in sorted(cur.iterdir(), key=lambda x: x.name.lower()):
            if not entry.is_dir():
                continue
            nl = entry.name.lower()
            if nl.startswith(".") or nl in SKIP_LIST_NAMES:
                continue
            try:
                if entry.resolve() == app_res:
                    continue
            except OSError:
                continue
            dirs_out.append({"name": entry.name, "path": str(entry)})
            if len(dirs_out) >= 120:
                break
    except PermissionError:
        pass
    return {"ok": True, "path": str(cur), "parent": parent_s, "dirs": dirs_out}


@app.get("/api/pc-gallery-sync/thumb")
async def api_gallery_pc_sync_thumb(
    path: str = Query(...),
    w: int = Query(160, ge=80, le=2048),
    v: str = Query(""),
    pcfileweb_session: str | None = Cookie(default=None),
) -> Response:
    _require_auth(pcfileweb_session)
    real = _resolve_existing_path(path)
    if not real.is_file() or real.suffix.lower() not in THUMBNAILABLE_EXTS:
        raise HTTPException(status_code=400, detail="不支持预览该本地文件")
    async with _thumb_semaphore:
        try:
            thumb_path = await asyncio.to_thread(_build_thumbnail_sync, real, w)
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"生成预览失败: {e}")
    cc = "private, max-age=604800, immutable" if v else "private, max-age=86400"
    return FileResponse(path=str(thumb_path), media_type="image/jpeg", headers={"Cache-Control": cc})


_PC_ORIG_INDEX_CACHE: dict[str, tuple[float, dict[str, list[dict[str, Any]]]]] = {}
_PC_ORIG_INDEX_TTL = 45.0
_EDITED_DIR_HINTS = ("after ps", "after_ps", "afterps", "export", "exports", "output", "成品", "成片", "精修", "修图后")


def _get_pc_orig_index_sync(root: Path) -> dict[str, list[dict[str, Any]]]:
    key = str(root.resolve())
    now = time.time()
    cached = _PC_ORIG_INDEX_CACHE.get(key)
    if cached and (now - cached[0]) < _PC_ORIG_INDEX_TTL:
        return cached[1]
    idx: dict[str, list[dict[str, Any]]] = {}
    allowed_exts = RAW_IMAGE_EXTS | {".jpg", ".jpeg", ".png", ".webp"}
    root_res = root.resolve()
    app_res = BASE_DIR.resolve()
    scanned = 0
    for root_s, dirs, files in os.walk(root_res):
        dirs[:] = [d for d in sorted(dirs) if not d.startswith(".") and d.lower() not in SKIP_LIST_NAMES]
        rp = Path(root_s)
        try:
            if rp.resolve() == app_res:
                dirs[:] = []
                continue
        except OSError:
            continue
        try:
            rel_dir = str(rp.resolve().relative_to(root_res))
        except Exception:
            rel_dir = ""
        rel_dir_l = rel_dir.lower()
        in_edited = any(h in rel_dir_l for h in _EDITED_DIR_HINTS)
        for fn in files:
            if fn.startswith("."):
                continue
            fp = rp / fn
            ext = fp.suffix.lower()
            if ext not in allowed_exts:
                continue
            scanned += 1
            if scanned > 8000:
                break
            try:
                st = fp.stat()
            except OSError:
                continue
            if st.st_size <= 0:
                continue
            rel_p = fn if rel_dir in ("", ".") else f"{rel_dir}/{fn}"
            rec = {
                "name": fn,
                "stem": fp.stem.lower(),
                "ext": ext,
                "path": str(fp),
                "rel": rel_p.replace("\\", "/"),
                "size": int(st.st_size),
                "mtime": int(st.st_mtime),
                "is_raw": ext in RAW_IMAGE_EXTS,
                "in_edited": in_edited,
            }
            for k in _stem_lookup_keys(fp.stem):
                idx.setdefault(k, []).append(rec)
        if scanned > 8000:
            break
    if len(_PC_ORIG_INDEX_CACHE) > 6:
        _PC_ORIG_INDEX_CACHE.clear()
    _PC_ORIG_INDEX_CACHE[key] = (now, idx)
    return idx


def _find_pc_originals_sync(root: Path, filename: str, ref_size: int = 0) -> list[dict[str, Any]]:
    idx = _get_pc_orig_index_sync(root)
    fn_clean = Path(filename or "").name
    stem_l = Path(fn_clean).stem.lower()
    fn_l = fn_clean.lower()
    lookup_keys = _stem_lookup_keys(Path(fn_clean).stem)
    if not lookup_keys:
        return []
    seen: dict[str, dict[str, Any]] = {}
    for ki, k in enumerate(lookup_keys):
        for rec in idx.get(k, []):
            p_str = rec["path"]
            # Never match the exact same exported file against itself
            if rec["name"].lower() == fn_l and (
                (ref_size > 0 and rec["size"] == ref_size) or (rec["in_edited"] and not rec["is_raw"])
            ):
                continue
            exact_stem = rec["stem"] == stem_l
            score = 0
            if rec["is_raw"]:
                score = 100 if exact_stem else (90 if ki == 0 else 85)
            elif not rec["in_edited"]:
                score = 80 if exact_stem else 70
            else:
                score = 45 if exact_stem else 35
            prev = seen.get(p_str)
            if prev is None or score > prev["score"]:
                seen[p_str] = {
                    "name": rec["name"],
                    "path": p_str,
                    "rel": rec["rel"],
                    "size": rec["size"],
                    "mtime": rec["mtime"],
                    "is_raw": rec["is_raw"],
                    "in_edited": rec["in_edited"],
                    "score": score,
                }
    ranked = sorted(seen.values(), key=lambda x: (-x["score"], not x["is_raw"], x["mtime"]))
    return ranked[:8]


@app.get("/api/pc-gallery-sync/find-original")
async def api_gallery_pc_find_original(
    name: str = Query(...),
    size: int = Query(0, ge=0),
    root: str = Query(""),
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    roots: list[Path] = []
    seen_r: set[str] = set()
    raw_root = (root or "").strip()
    cand_strs: list[str] = [raw_root] if raw_root else (
        [str(CONFIG.get("gallery_match_dir") or "")]
        + [str(x) for x in (CONFIG.get("gallery_match_recent") or []) if isinstance(x, str)]
        + [str(CONFIG.get("gallery_exif_root") or ""), str(Path.home() / "Pictures" / "RAW"), str(Path.home() / "Pictures"), str(Path.home() / "Pictures")]
    )
    app_res = BASE_DIR.resolve()
    for cs in cand_strs:
        if not cs:
            continue
        try:
            cand = _resolve_existing_path(cs)
            if cand.is_dir() and cand.resolve() != app_res:
                rk = str(cand.resolve()).lower()
                if rk not in seen_r:
                    seen_r.add(rk)
                    roots.append(cand)
        except HTTPException:
            continue
    if not roots:
        return {"ok": True, "pc_online": True, "root": "", "matches": []}

    def _find_multi() -> list[dict[str, Any]]:
        merged: dict[str, dict[str, Any]] = {}
        for rdir in roots[:4]:
            for m in _find_pc_originals_sync(rdir, name, size):
                pk = str(m.get("path") or "").lower()
                prev = merged.get(pk)
                if prev is None or int(m.get("score") or 0) > int(prev.get("score") or 0):
                    merged[pk] = m
        ranked = sorted(merged.values(), key=lambda x: (-int(x.get("score") or 0), not bool(x.get("is_raw")), int(x.get("mtime") or 0)))
        return ranked[:8]

    matches = await asyncio.to_thread(_find_multi)
    return {
        "ok": True,
        "pc_online": True,
        "root": " + ".join(str(r) for r in roots[:3]),
        "matches": matches,
    }


# ---- Read-Only SD Card / External Drive Incremental RAW Archiver ----
_SD_ARCHIVE_LOCK = threading.Lock()
_SD_ARCHIVE_JOB: dict[str, Any] = {
    "running": False,
    "status": "idle",
    "source_dir": "",
    "dest_dir": "",
    "total": 0,
    "done": 0,
    "copied": 0,
    "skipped": 0,
    "failed": 0,
    "bytes_total": 0,
    "bytes_done": 0,
    "cur_file": "",
    "error": "",
    "abort": False,
}


def _detect_sd_camera_sources() -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    seen: set[str] = set()
    for letter in "EFGHIJKLMNOPQRSTUVWXYZ":
        drv = Path(f"{letter}:\\")
        if not drv.exists():
            continue
        dcim = drv / "DCIM"
        if dcim.is_dir():
            tag = "相机 SD 卡"
            if (drv / "NIKON").is_dir() or (drv / "NIKON001.DSC").is_file():
                tag = "Nikon 相机 SD 卡"
            elif (drv / "PRIVATE" / "SONY").is_dir():
                tag = "Sony 相机 SD 卡"
            elif (drv / "MISC").is_dir():
                tag = "相机存储卡"
            p_s = str(dcim)
            if p_s.lower() not in seen:
                seen.add(p_s.lower())
                found.append({"path": p_s, "label": f"{letter}:\\DCIM ({tag})"})
        else:
            # Check top-level subdirs containing Nikon/Sony/Canon camera folders (e.g. I:\1\114NZ502)
            try:
                for sub in sorted(drv.iterdir()):
                    if not sub.is_dir() or sub.name.lower() in SKIP_LIST_NAMES:
                        continue
                    has_cam = False
                    try:
                        for child in sub.iterdir():
                            if child.is_dir() and re.search(r"(?:nz50|nikon|canon|msdcf|fuji|olympus|panasonic|\d{3}[a-z]{3,})", child.name, re.I):
                                has_cam = True
                                break
                    except OSError:
                        pass
                    if has_cam:
                        p_s = str(sub)
                        if p_s.lower() not in seen:
                            seen.add(p_s.lower())
                            found.append({"path": p_s, "label": f"{p_s} (外接摄影归档)"})
            except OSError:
                pass
    return found


def _scan_sd_archive_sync(source_dir: Path, dest_dir: Path, include_jpg: bool = False) -> dict[str, Any]:
    exts = set(RAW_IMAGE_EXTS) | ({".jpg", ".jpeg"} if include_jpg else set())
    app_res = BASE_DIR.resolve()
    dest_name_size: set[tuple[str, int]] = set()
    dest_names: set[str] = set()
    if dest_dir.is_dir():
        for root_s, dirs, files in os.walk(dest_dir.resolve()):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d.lower() not in SKIP_LIST_NAMES]
            for fn in files:
                fp = Path(root_s) / fn
                if fp.suffix.lower() not in exts:
                    continue
                fl = fn.lower()
                dest_names.add(fl)
                try:
                    dest_name_size.add((fl, int(fp.stat().st_size)))
                except OSError:
                    pass

    src_res = source_dir.resolve()
    total_src = 0
    existing_cnt = 0
    new_items: list[dict[str, Any]] = []
    by_folder: dict[str, dict[str, Any]] = {}

    for root_s, dirs, files in os.walk(src_res):
        dirs[:] = [d for d in sorted(dirs) if not d.startswith(".") and d.lower() not in SKIP_LIST_NAMES]
        rp = Path(root_s)
        try:
            if rp.resolve() == app_res:
                dirs[:] = []
                continue
        except OSError:
            continue
        try:
            rel_dir = str(rp.resolve().relative_to(src_res)).replace("\\", "/")
        except Exception:
            rel_dir = ""
        grp_name = rel_dir if rel_dir not in ("", ".") else src_res.name
        for fn in sorted(files):
            if fn.startswith("."):
                continue
            fp = rp / fn
            ext = fp.suffix.lower()
            if ext not in exts:
                continue
            try:
                st = fp.stat()
            except OSError:
                continue
            if st.st_size <= 0:
                continue
            total_src += 1
            fl = fn.lower()
            sz = int(st.st_size)
            mt = int(st.st_mtime)
            if (fl, sz) in dest_name_size:
                existing_cnt += 1
                continue
            dt_s = datetime.fromtimestamp(mt).strftime("%Y.%m.%d")
            item = {
                "path": str(fp),
                "name": fn,
                "folder": grp_name,
                "size": sz,
                "mtime": mt,
                "date": dt_s,
                "is_raw": ext in RAW_IMAGE_EXTS,
                "name_conflict": fl in dest_names,
            }
            new_items.append(item)
            g = by_folder.setdefault(grp_name, {"folder": grp_name, "count": 0, "bytes": 0, "min_date": dt_s, "max_date": dt_s})
            g["count"] += 1
            g["bytes"] += sz
            if dt_s < g["min_date"]:
                g["min_date"] = dt_s
            if dt_s > g["max_date"]:
                g["max_date"] = dt_s

    folder_list = sorted(by_folder.values(), key=lambda x: (-int(x["max_date"].replace(".", "")), x["folder"]))
    return {
        "ok": True,
        "source_dir": str(src_res),
        "dest_dir": str(dest_dir),
        "total_source": total_src,
        "existing_count": existing_cnt,
        "new_count": len(new_items),
        "new_bytes": sum(x["size"] for x in new_items),
        "by_folder": folder_list,
        "sample_new": new_items[:12],
        "_all_new": new_items,
    }


def _sd_archive_copy_worker(items: list[dict[str, Any]], dest_dir: Path) -> None:
    newly_copied: list[Path] = []
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        for it in items:
            with _SD_ARCHIVE_LOCK:
                if _SD_ARCHIVE_JOB.get("abort"):
                    _SD_ARCHIVE_JOB["status"] = "aborted"
                    break
                _SD_ARCHIVE_JOB["cur_file"] = it["name"]
            src_p = Path(it["path"])
            if not src_p.is_file():
                with _SD_ARCHIVE_LOCK:
                    _SD_ARCHIVE_JOB["done"] += 1
                    _SD_ARCHIVE_JOB["failed"] += 1
                continue
            dst_p = dest_dir / it["name"]
            if dst_p.exists():
                try:
                    if dst_p.stat().st_size == it["size"]:
                        with _SD_ARCHIVE_LOCK:
                            _SD_ARCHIVE_JOB["done"] += 1
                            _SD_ARCHIVE_JOB["skipped"] += 1
                            _SD_ARCHIVE_JOB["bytes_done"] += it["size"]
                        continue
                except OSError:
                    pass
                # Collision with different size -> never overwrite! Pick safe suffix
                stem, suf = dst_p.stem, dst_p.suffix
                idx = 1
                while (dest_dir / f"{stem}_sd{idx}{suf}").exists():
                    idx += 1
                dst_p = dest_dir / f"{stem}_sd{idx}{suf}"
            tmp_p = dst_p.with_suffix(dst_p.suffix + ".archtmp")
            try:
                shutil.copy2(str(src_p), str(tmp_p))
                os.replace(str(tmp_p), str(dst_p))
                newly_copied.append(dst_p)
                with _SD_ARCHIVE_LOCK:
                    _SD_ARCHIVE_JOB["done"] += 1
                    _SD_ARCHIVE_JOB["copied"] += 1
                    _SD_ARCHIVE_JOB["bytes_done"] += it["size"]
            except Exception:
                try:
                    if tmp_p.exists():
                        tmp_p.unlink()
                except OSError:
                    pass
                with _SD_ARCHIVE_LOCK:
                    _SD_ARCHIVE_JOB["done"] += 1
                    _SD_ARCHIVE_JOB["failed"] += 1
        with _SD_ARCHIVE_LOCK:
            if _SD_ARCHIVE_JOB["status"] == "running":
                _SD_ARCHIVE_JOB["status"] = "done"
            _SD_ARCHIVE_JOB["cur_file"] = ""
            _SD_ARCHIVE_JOB["running"] = False
        # Incrementally warm V3 cache for newly archived RAWs so they are immediately searchable!
        if newly_copied and np is not None:
            _vfp2_load_disk_cache()
            for cp in newly_copied:
                try:
                    _compute_local_vfp2_and_exif(cp, cp.stat())
                except Exception:
                    pass
            _vfp2_save_disk_cache()
    except Exception as exc:
        with _SD_ARCHIVE_LOCK:
            _SD_ARCHIVE_JOB["status"] = "error"
            _SD_ARCHIVE_JOB["error"] = str(exc)
            _SD_ARCHIVE_JOB["running"] = False


@app.get("/api/pc-gallery-sync/sd-scan")
async def api_sd_archive_scan(
    source: str = Query(""),
    dest: str = Query(""),
    include_jpg: bool = Query(False),
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    sources = await asyncio.to_thread(_detect_sd_camera_sources)
    raw_src = (source or "").strip()
    if not raw_src and sources:
        raw_src = sources[0]["path"]
    raw_dest = (dest or str(CONFIG.get("gallery_archive_dest") or CONFIG.get("gallery_match_dir") or str(Path.home() / "Pictures" / "RAW"))).strip()
    if not raw_src:
        return {
            "ok": True,
            "pc_online": True,
            "sources": sources,
            "source_dir": "",
            "dest_dir": raw_dest,
            "total_source": 0,
            "existing_count": 0,
            "new_count": 0,
            "new_bytes": 0,
            "by_folder": [],
            "sample_new": [],
        }
    src_p = _resolve_existing_path(raw_src)
    if not src_p.is_dir():
        raise HTTPException(status_code=400, detail="源路径不是文件夹")
    if src_p.resolve() == BASE_DIR.resolve():
        raise HTTPException(status_code=403, detail="禁止扫描网盘程序目录")
    dst_p = Path(raw_dest)
    res = await asyncio.to_thread(_scan_sd_archive_sync, src_p, dst_p, include_jpg)
    res.pop("_all_new", None)
    res["pc_online"] = True
    res["sources"] = sources
    return res


@app.post("/api/pc-gallery-sync/sd-copy")
async def api_sd_archive_copy(
    request: Request,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="无效请求")
    with _SD_ARCHIVE_LOCK:
        if _SD_ARCHIVE_JOB.get("running"):
            raise HTTPException(status_code=409, detail="当前已有归档任务正在进行")
    raw_src = str(body.get("source_dir") or "").strip()
    raw_dest = str(body.get("dest_dir") or "").strip()
    if not raw_src or not raw_dest:
        raise HTTPException(status_code=400, detail="请指定源目录和归档目标目录")
    src_p = _resolve_existing_path(raw_src)
    if not src_p.is_dir():
        raise HTTPException(status_code=400, detail="源目录不存在")
    dst_p = Path(raw_dest)
    if src_p.resolve() == dst_p.resolve() or dst_p.resolve() == BASE_DIR.resolve():
        raise HTTPException(status_code=400, detail="目标目录不能与源目录或程序目录相同")
    include_jpg = bool(body.get("include_jpg"))
    sel_folders = body.get("folders")
    sel_set = {str(x) for x in sel_folders} if isinstance(sel_folders, list) and sel_folders else None

    scan = await asyncio.to_thread(_scan_sd_archive_sync, src_p, dst_p, include_jpg)
    items = scan.get("_all_new") or []
    if sel_set is not None:
        items = [x for x in items if x["folder"] in sel_set]
    if not items:
        return {"ok": True, "started": False, "detail": "没有需要复制的新增原片"}

    CONFIG["gallery_archive_dest"] = str(dst_p)
    _save_config()

    total_bytes = sum(x["size"] for x in items)
    with _SD_ARCHIVE_LOCK:
        _SD_ARCHIVE_JOB.update({
            "running": True,
            "status": "running",
            "source_dir": str(src_p),
            "dest_dir": str(dst_p),
            "total": len(items),
            "done": 0,
            "copied": 0,
            "skipped": 0,
            "failed": 0,
            "bytes_total": total_bytes,
            "bytes_done": 0,
            "cur_file": "",
            "error": "",
            "abort": False,
        })
    threading.Thread(target=_sd_archive_copy_worker, args=(items, dst_p), name="sd-archive-copy", daemon=True).start()
    return {"ok": True, "started": True, "total": len(items), "bytes_total": total_bytes}


@app.get("/api/pc-gallery-sync/sd-status")
async def api_sd_archive_status(pcfileweb_session: str | None = Cookie(default=None)) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    with _SD_ARCHIVE_LOCK:
        return {"ok": True, **dict(_SD_ARCHIVE_JOB)}


@app.post("/api/pc-gallery-sync/sd-abort")
async def api_sd_archive_abort(pcfileweb_session: str | None = Cookie(default=None)) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    with _SD_ARCHIVE_LOCK:
        if _SD_ARCHIVE_JOB.get("running"):
            _SD_ARCHIVE_JOB["abort"] = True
        return {"ok": True, "running": bool(_SD_ARCHIVE_JOB.get("running"))}


_PC_VFP_EXIF_CACHE: dict[tuple[str, int, int], tuple[dict[str, Any] | None, dict[str, str], int, int]] = {}
_PC_VFP_CACHE_LOCK = threading.Lock()
_PC_VFP2_CACHE: dict[tuple[str, int, int], tuple[bytes | None, int, int, dict[str, str]]] = {}
_PC_VFP2_DISK_LOADED = False
_PC_VFP2_DIRTY = False
_PC_VFP2_DISK_PATH = THUMB_CACHE_DIR / "pc_vfp_v2.bin"
_PC_FFT_GROUP_CACHE: dict[tuple[str, str], dict[str, Any]] = {}


def _has_real_exif_dict(ex: dict[str, Any] | None) -> bool:
    if not isinstance(ex, dict):
        return False
    return bool(ex.get("model") or ex.get("focal") or ex.get("fnumber") or ex.get("exposure") or ex.get("iso"))


def _pil_flat_data(im: Image.Image) -> list[Any]:
    fn = getattr(im, "get_flattened_data", None)
    return list(fn()) if callable(fn) else list(im.getdata())


def _compute_pil_vfp(im: Image.Image) -> dict[str, Any]:
    rgb_im = im.convert("RGB")
    gray = rgb_im.convert("L")
    gh = _pil_flat_data(gray.resize((9, 8), Image.Resampling.BILINEAR))
    dh = 0
    for r in range(8):
        base = r * 9
        for c in range(8):
            dh = (dh << 1) | (1 if gh[base + c] > gh[base + c + 1] else 0)
    gv = _pil_flat_data(gray.resize((8, 9), Image.Resampling.BILINEAR))
    dv = 0
    for r in range(8):
        row0, row1 = r * 8, (r + 1) * 8
        for c in range(8):
            dv = (dv << 1) | (1 if gv[row0 + c] > gv[row1 + c] else 0)
    small_rgb = _pil_flat_data(rgb_im.resize((4, 4), Image.Resampling.BILINEAR))
    flat_rgb = [int(ch) for px in small_rgb for ch in px[:3]]
    return {"dh": f"{dh:016x}", "dv": f"{dv:016x}", "rgb": flat_rgb}


def _compute_bytes_vfp(raw_bytes: bytes) -> tuple[dict[str, Any] | None, int, int]:
    try:
        with Image.open(io.BytesIO(raw_bytes)) as im:
            im = ImageOps.exif_transpose(im)
            w, h = im.size
            return _compute_pil_vfp(im), w, h
    except Exception:
        return None, 0, 0


def _compute_local_vfp_and_exif(fp: Path, st) -> tuple[dict[str, Any] | None, dict[str, str], int, int]:
    ck = (str(fp), int(st.st_mtime_ns), int(st.st_size))
    with _PC_VFP_CACHE_LOCK:
        hit = _PC_VFP_EXIF_CACHE.get(ck)
        if hit is not None:
            return hit

    ex: dict[str, str] = {}
    vfp: dict[str, Any] | None = None
    w = h = 0
    ext = fp.suffix.lower()
    try:
        if ext in RAW_IMAGE_EXTS:
            raw_m, _, _ = _parse_raw_tiff_meta_and_preview_loc(fp)
            ex = _normalize_gallery_exif_dict(raw_m)
            if _has_real_exif_dict(ex):
                jpg_bytes, raw_ori = _read_raw_embedded_jpeg(fp)
                if jpg_bytes:
                    with Image.open(io.BytesIO(jpg_bytes)) as im:
                        try:
                            im.draft("RGB", (128, 128))
                        except Exception:
                            pass
                        j_ex = im.getexif()
                        j_ori = int(j_ex.get(274, 1)) if j_ex else 1
                        if j_ori != 1:
                            im = ImageOps.exif_transpose(im)
                        elif raw_ori != 1:
                            im = _apply_pil_orientation(im, raw_ori)
                        w, h = im.size
                        vfp = _compute_pil_vfp(im)
        else:
            with Image.open(fp) as im:
                meta = _extract_exif_meta(im)
                ex = _normalize_gallery_exif_dict(meta)
                if _has_real_exif_dict(ex):
                    try:
                        if (im.format or "").upper() == "JPEG":
                            im.draft("RGB", (128, 128))
                    except Exception:
                        pass
                    im = ImageOps.exif_transpose(im)
                    w, h = im.size
                    vfp = _compute_pil_vfp(im)
    except Exception:
        pass

    res = (vfp, ex, w, h)
    with _PC_VFP_CACHE_LOCK:
        if len(_PC_VFP_EXIF_CACHE) > 2500:
            _PC_VFP_EXIF_CACHE.clear()
        _PC_VFP_EXIF_CACHE[ck] = res
    return res


def _pc_vfp_similarity(
    v1: dict[str, Any] | None,
    v2: dict[str, Any] | None,
    name1: str = "",
    name2: str = "",
    w1: int = 0,
    h1: int = 0,
    w2: int = 0,
    h2: int = 0,
) -> int:
    if not v1 or not v2:
        return 0
    try:
        dh_dist = (int(v1["dh"], 16) ^ int(v2["dh"], 16)).bit_count()
        dv_dist = (int(v1["dv"], 16) ^ int(v2["dv"], 16)).bit_count()
        struct_sim = (128.0 - dh_dist - dv_dist) / 128.0
        rgb1 = v1.get("rgb") or []
        rgb2 = v2.get("rgb") or []
        if len(rgb1) == 48 and len(rgb2) == 48:
            color_sim = 1.0 - (sum(abs(a - b) for a, b in zip(rgb1, rgb2)) / (48.0 * 255.0))
        else:
            color_sim = struct_sim
        score = struct_sim * 0.68 + color_sim * 0.32
        if w1 > 0 and h1 > 0 and w2 > 0 and h2 > 0:
            r1 = w1 / h1
            r2 = w2 / h2
            if (r1 > 1.1 and r2 < 0.9) or (r1 < 0.9 and r2 > 1.1):
                score -= 0.12
        k1 = set(_stem_lookup_keys(Path(name1 or "").stem))
        k2 = set(_stem_lookup_keys(Path(name2 or "").stem))
        if k1 and k2 and (k1 & k2):
            score += 0.16
        return max(0, min(100, int(round(score * 100))))
    except Exception:
        return 0


# ---- V3 Full-Coverage Multi-Scale Crop & Sky-Replacement Resilient Visual Matcher (NumPy) ----

def _vfp2_load_disk_cache() -> None:
    global _PC_VFP2_DISK_LOADED
    with _PC_VFP_CACHE_LOCK:
        if _PC_VFP2_DISK_LOADED:
            return
        _PC_VFP2_DISK_LOADED = True
    p = _PC_VFP2_DISK_PATH
    if not p.is_file():
        return
    loaded: dict[tuple[str, int, int], tuple[bytes | None, int, int, dict[str, str]]] = {}
    try:
        raw = p.read_bytes()
        if len(raw) < 8 or raw[:8] != b"PCVFP2\x00\x01":
            return
        pos = 8
        n = len(raw)
        while pos + 8 <= n and len(loaded) < 25000:
            mlen = struct.unpack_from("<I", raw, pos)[0]
            pos += 4
            if pos + mlen + 4 > n:
                break
            meta = json.loads(raw[pos : pos + mlen].decode("utf-8"))
            pos += mlen
            rlen = struct.unpack_from("<I", raw, pos)[0]
            pos += 4
            if pos + rlen > n:
                break
            rgb_b = raw[pos : pos + rlen] if rlen > 0 else None
            pos += rlen
            ck = (str(meta["k"]), int(meta["m"]), int(meta["s"]))
            w96 = int(meta.get("w") or 0)
            h96 = int(meta.get("h") or 0)
            ex = meta.get("ex") if isinstance(meta.get("ex"), dict) else {}
            if rgb_b is not None and len(rgb_b) != w96 * h96 * 3:
                rgb_b = None
            loaded[ck] = (rgb_b, w96, h96, ex)
    except Exception:
        return
    if loaded:
        with _PC_VFP_CACHE_LOCK:
            for ck, val in loaded.items():
                _PC_VFP2_CACHE.setdefault(ck, val)


def _vfp2_save_disk_cache() -> None:
    global _PC_VFP2_DIRTY
    with _PC_VFP_CACHE_LOCK:
        if not _PC_VFP2_DIRTY:
            return
        items = list(_PC_VFP2_CACHE.items())[-25000:]
        _PC_VFP2_DIRTY = False
    try:
        THUMB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        buf = bytearray(b"PCVFP2\x00\x01")
        for (k, m, s), (rgb_b, w96, h96, ex) in items:
            mb = json.dumps({"k": k, "m": m, "s": s, "w": w96, "h": h96, "ex": ex}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            buf.extend(struct.pack("<I", len(mb)))
            buf.extend(mb)
            rb = rgb_b or b""
            buf.extend(struct.pack("<I", len(rb)))
            if rb:
                buf.extend(rb)
        tmp = _PC_VFP2_DISK_PATH.with_suffix(".tmp")
        tmp.write_bytes(bytes(buf))
        os.replace(tmp, _PC_VFP2_DISK_PATH)
    except Exception:
        pass


def _extract_rgb96_pil(im: Image.Image) -> tuple[bytes, int, int]:
    rgb = im.convert("RGB")
    w, h = rgb.size
    sc = 96.0 / max(w, h, 1)
    fw = max(12, int(round(w * sc)))
    fh = max(12, int(round(h * sc)))
    small = rgb.resize((fw, fh), Image.Resampling.BILINEAR)
    return small.tobytes(), fw, fh


def _compute_local_vfp2_and_exif(fp: Path, st) -> tuple[bytes | None, int, int, dict[str, str]]:
    global _PC_VFP2_DIRTY
    ck = (str(fp), int(st.st_mtime_ns), int(st.st_size))
    with _PC_VFP_CACHE_LOCK:
        hit = _PC_VFP2_CACHE.get(ck)
        if hit is not None:
            return hit

    ex: dict[str, str] = {}
    rgb_b: bytes | None = None
    w96 = h96 = 0
    ext = fp.suffix.lower()
    try:
        if ext in RAW_IMAGE_EXTS:
            # Single-pass TIFF header + embedded JPEG extraction (2x faster cold indexing)
            raw_m, raw_ori, loc = _parse_raw_tiff_meta_and_preview_loc(fp)
            ex = _normalize_gallery_exif_dict(raw_m)
            if _has_real_exif_dict(ex):
                jpg_bytes: bytes | None = None
                if loc:
                    off, length = loc
                    with fp.open("rb") as f:
                        f.seek(off)
                        data = f.read(length)
                    if data[:2] == b"\xff\xd8":
                        jpg_bytes = data
                if not jpg_bytes:
                    jpg_bytes, raw_ori = _read_raw_embedded_jpeg(fp)
                if jpg_bytes:
                    with Image.open(io.BytesIO(jpg_bytes)) as im:
                        try:
                            im.draft("RGB", (256, 256))
                        except Exception:
                            pass
                        j_ex = im.getexif()
                        j_ori = int(j_ex.get(274, 1)) if j_ex else 1
                        if j_ori != 1:
                            im = ImageOps.exif_transpose(im)
                        elif raw_ori != 1:
                            im = _apply_pil_orientation(im, raw_ori)
                        rgb_b, w96, h96 = _extract_rgb96_pil(im)
        else:
            with Image.open(fp) as im:
                meta = _extract_exif_meta(im)
                ex = _normalize_gallery_exif_dict(meta)
                if _has_real_exif_dict(ex):
                    try:
                        if (im.format or "").upper() == "JPEG":
                            im.draft("RGB", (256, 256))
                    except Exception:
                        pass
                    im = ImageOps.exif_transpose(im)
                    rgb_b, w96, h96 = _extract_rgb96_pil(im)
    except Exception:
        pass

    res = (rgb_b, w96, h96, ex)
    with _PC_VFP_CACHE_LOCK:
        if len(_PC_VFP2_CACHE) > 25000:
            for old_k in list(_PC_VFP2_CACHE.keys())[:4000]:
                _PC_VFP2_CACHE.pop(old_k, None)
        _PC_VFP2_CACHE[ck] = res
        _PC_VFP2_DIRTY = True
    return res


def _vfp2_fast_fft_sz(n: int, require_even: bool = False) -> int:
    k = max(16, int(n))
    if require_even and (k % 2):
        k += 1
    while True:
        if not require_even or (k % 2 == 0):
            x = k
            for f in (2, 3, 5):
                while x % f == 0:
                    x //= f
            if x == 1:
                return k
        k += 2 if require_even else 1


def _vfp2_channels_from_arr(arr_f: Any) -> tuple[Any, Any, Any, Any, Any, Any]:
    lum_raw = 0.2126 * arr_f[:, :, 0] + 0.7152 * arr_f[:, :, 1] + 0.0722 * arr_f[:, :, 2]
    # Gamma/log lift shadows so underexposed RAW shadows match lifted PS exports
    lum = np.sqrt(np.maximum(lum_raw, 0.0) + 4.0)
    gx_r = np.zeros_like(lum_raw)
    gy_r = np.zeros_like(lum_raw)
    gx_r[:, 1:-1] = lum_raw[:, 2:] - lum_raw[:, :-2]
    gy_r[1:-1, :] = lum_raw[2:, :] - lum_raw[:-2, :]
    # arcsinh gradient compression balances shadow structures vs blown-out sun/highlights
    gx = np.arcsinh(gx_r * 0.12)
    gy = np.arcsinh(gy_r * 0.12)
    gmag = np.sqrt(gx * gx + gy * gy + 1e-4)
    cb = arr_f[:, :, 2] - lum_raw
    cr = arr_f[:, :, 0] - lum_raw
    return lum, gmag, gx, gy, cb, cr


def _vfp2_resize_rgb_channels(rgb96: Any, nw: int, nh: int) -> tuple[Any, Any, Any, Any, Any, Any]:
    im = Image.fromarray(rgb96, mode="RGB").resize((nw, nh), Image.Resampling.BILINEAR)
    return _vfp2_channels_from_arr(np.asarray(im, dtype=np.float32))


def _vfp2_prep_stack_fft(stack: Any, fh: int, fw: int) -> tuple[Any, Any, Any]:
    fs = np.fft.rfft2(stack, s=(fh, fw))
    cs1 = np.pad(stack, ((0, 0), (1, 0), (1, 0))).cumsum(axis=1).cumsum(axis=2)
    cs2 = np.pad(stack * stack, ((0, 0), (1, 0), (1, 0))).cumsum(axis=1).cumsum(axis=2)
    return fs, cs1, cs2


def _vfp2_zncc_map(fs: Any, cs1: Any, cs2: Any, H: int, W: int, fh: int, fw: int, tpl: Any) -> Any:
    th, tw = tpl.shape
    t0 = tpl - tpl.mean()
    tnorm = float(np.sqrt(np.sum(t0 * t0)))
    vh = H - th + 1
    vw = W - tw + 1
    if tnorm < 1e-5 or vh <= 0 or vw <= 0:
        return np.zeros((fs.shape[0], max(1, vh), max(1, vw)), dtype=np.float32)
    t0 = t0 / tnorm
    ft = np.fft.rfft2(t0[::-1, ::-1], s=(fh, fw))
    corr = np.fft.irfft2(fs * ft[None, :, :], s=(fh, fw))
    num = corr[:, th - 1 : th - 1 + vh, tw - 1 : tw - 1 + vw]
    win_s1 = cs1[:, th:, tw:] - cs1[:, :-th, tw:] - cs1[:, th:, :-tw] + cs1[:, :-th, :-tw]
    win_s2 = cs2[:, th:, tw:] - cs2[:, :-th, tw:] - cs2[:, th:, :-tw] + cs2[:, :-th, :-tw]
    var = np.maximum(win_s2 - (win_s1 * win_s1) / float(th * tw), 1e-5)
    return np.clip(num / np.sqrt(var), -1.0, 1.0).astype(np.float32)


def _vfp2_zncc_1d(a: Any, b: Any) -> float:
    a0 = a - a.mean()
    b0 = b - b.mean()
    da = float(np.sqrt(np.sum(a0 * a0)))
    db = float(np.sqrt(np.sum(b0 * b0)))
    if da < 1e-5 or db < 1e-5:
        return 0.0
    return float(np.clip(np.sum(a0 * b0) / (da * db), -1.0, 1.0))


def _calibrate_v2_score(raw_val: float) -> int:
    """Map raw V3 ZNCC consensus score to intuitive 0..99% confidence.
    Unrelated scenes (<= 0.42) stay <= 45%; true edited/cropped/sky-replaced originals score 62..99%.
    """
    v = max(0.0, min(1.0, float(raw_val)))
    if v <= 0.42:
        pct = (v / 0.42) * 45.0
    elif v <= 0.55:
        pct = 45.0 + ((v - 0.42) / 0.13) * 27.0
    elif v <= 0.85:
        pct = 72.0 + ((v - 0.55) / 0.30) * 23.0
    else:
        pct = 95.0 + ((v - 0.85) / 0.15) * 4.0
    return max(0, min(99, int(round(pct))))


def _vfp2_get_or_build_group_index(folder_key: str, pool_items: list[tuple[dict[str, Any], bytes, int, int, dict[str, str]]]) -> list[dict[str, Any]]:
    sig_h = hashlib.sha1(
        "|".join(f"{r['path_key']}:{r['mtime']}:{r['size']}" for r, _, _, _, _ in pool_items).encode("utf-8")
    ).hexdigest()
    ck = (folder_key, sig_h)
    with _PC_VFP_CACHE_LOCK:
        hit = _PC_FFT_GROUP_CACHE.get(ck)
        if hit is not None:
            return hit["groups"]

    # Build 32px 3-channel (lum, gx, gy) smooth FFT index — ~105MB for 3,135 RAWs, crystal clear even at 32% crop
    groups_map: dict[tuple[int, int], list[tuple[int, Any, Any, Any]]] = {}
    for idx, (_, rgb_b, w96, h96, _) in enumerate(pool_items):
        rgb96 = np.frombuffer(rgb_b, dtype=np.uint8).reshape((h96, w96, 3))
        sc = 32.0 / max(w96, h96, 1)
        cw = max(8, int(round(w96 * sc)))
        ch = max(8, int(round(h96 * sc)))
        lum_c, _, gx_c, gy_c, _, _ = _vfp2_resize_rgb_channels(rgb96, cw, ch)
        groups_map.setdefault((ch, cw), []).append((idx, lum_c, gx_c, gy_c))

    compiled: list[dict[str, Any]] = []
    for (sh, sw), entries in groups_map.items():
        idxs = [e[0] for e in entries]
        fh = _vfp2_fast_fft_sz(sh * 2 - 1, require_even=False)
        fw = _vfp2_fast_fft_sz(sw * 2 - 1, require_even=True)
        compiled.append({
            "sh": sh,
            "sw": sw,
            "fh": fh,
            "fw": fw,
            "idxs": idxs,
            "lum": _vfp2_prep_stack_fft(np.stack([e[1] for e in entries], axis=0), fh, fw),
            "gx": _vfp2_prep_stack_fft(np.stack([e[2] for e in entries], axis=0), fh, fw),
            "gy": _vfp2_prep_stack_fft(np.stack([e[3] for e in entries], axis=0), fh, fw),
        })

    with _PC_VFP_CACHE_LOCK:
        if len(_PC_FFT_GROUP_CACHE) >= 2:
            _PC_FFT_GROUP_CACHE.pop(next(iter(_PC_FFT_GROUP_CACHE)))
        _PC_FFT_GROUP_CACHE[ck] = {"groups": compiled}
    return compiled


def _vfp2_coarse_pass(
    t_rgb96: Any,
    n_pool: int,
    compiled_groups: list[dict[str, Any]],
    scales: list[float],
    min_dim: int = 7,
    crop_pen_k: float = 0.08,
) -> tuple[Any, list[tuple[float, float, float, float] | None]]:
    coarse_scores = np.full(n_pool, -1.0, dtype=np.float32)
    best_meta: list[tuple[float, float, float, float] | None] = [None] * n_pool
    th0, tw0 = t_rgb96.shape[:2]
    t_aspect = tw0 / max(th0, 1)

    for grp in compiled_groups:
        sh, sw, fh, fw, idxs = grp["sh"], grp["sw"], grp["fh"], grp["fw"], grp["idxs"]
        if sw / sh >= t_aspect:
            max_h = sh
            max_w = int(round(sh * t_aspect))
        else:
            max_w = sw
            max_h = int(round(sw / t_aspect))

        tested: set[tuple[int, int]] = set()
        best_g = np.full(len(idxs), -1.0, dtype=np.float32)
        best_g_meta: list[tuple[float, float, float, float] | None] = [None] * len(idxs)

        for sc in scales:
            nh = max(min_dim, min(sh, int(round(max_h * sc))))
            nw = max(min_dim, min(sw, int(round(max_w * sc))))
            if (nh, nw) in tested or nh < min_dim or nw < min_dim:
                continue
            tested.add((nh, nw))
            tl, _, tgx, tgy, _, _ = _vfp2_resize_rgb_channels(t_rgb96, nw, nh)

            m_lum = _vfp2_zncc_map(*grp["lum"], sh, sw, fh, fw, tl)
            m_gx = _vfp2_zncc_map(*grp["gx"], sh, sw, fh, fw, tgx)
            m_gy = _vfp2_zncc_map(*grp["gy"], sh, sw, fh, fw, tgy)

            area_ratio = (nh * nw) / float(sh * sw)
            crop_pen = 0.0 if area_ratio >= 0.35 else (0.35 - area_ratio) * crop_pen_k
            joint = (0.30 * m_lum + 0.35 * m_gx + 0.35 * m_gy) - crop_pen

            vw = joint.shape[2]
            flat = joint.reshape(len(idxs), -1)
            idx_max = np.argmax(flat, axis=1)
            vals = flat[np.arange(len(idxs)), idx_max]
            upd = vals > best_g
            if np.any(upd):
                best_g[upd] = vals[upd]
                for lk in np.where(upd)[0]:
                    im_k = int(idx_max[lk])
                    best_g_meta[lk] = ((im_k // vw) / sh, (im_k % vw) / sw, nh / sh, nw / sw)

        for lk, oi in enumerate(idxs):
            coarse_scores[oi] = best_g[lk]
            best_meta[oi] = best_g_meta[lk]

    return coarse_scores, best_meta


def _vfp2_fine_verify_one(
    t_rgb96: Any,
    t_flip: Any,
    pool_items: list[tuple[dict[str, Any], bytes, int, int, dict[str, str]]],
    idx: int,
    mode: str,
    meta: tuple[float, ...],
) -> float:
    _, rgb_b, w96, h96, _ = pool_items[idx]
    src_rgb96 = np.frombuffer(rgb_b, dtype=np.uint8).reshape((h96, w96, 3))
    sf_lum, sf_gmag, sf_gx, sf_gy, sf_cb, sf_cr = _vfp2_channels_from_arr(src_rgb96.astype(np.float32))
    SH, SW = sf_lum.shape
    th0 = t_rgb96.shape[0]

    if mode in ("mid", "bot"):
        byf, bxf, bhf, bwf = meta[0], meta[1], meta[2], meta[3]
        sub_t = t_rgb96[int(th0 * 0.22) : int(th0 * 0.64), :, :] if mode == "mid" else t_rgb96[int(th0 * 0.40) :, :, :]
        best_band = -1.0
        for sc_adj in (0.94, 1.0, 1.06):
            nh = max(10, min(SH, int(round(bhf * SH * sc_adj))))
            nw = max(12, min(SW, int(round(bwf * SW * sc_adj))))
            cy = int(round(byf * SH))
            cx = int(round(bxf * SW))
            y0 = max(0, min(SH - nh, cy - 5))
            x0 = max(0, min(SW - nw, cx - 5))
            y1 = min(SH, y0 + nh + 10)
            x1 = min(SW, x0 + nw + 10)
            if y1 - y0 < nh or x1 - x0 < nw:
                continue
            tl, tg, tgx, tgy, tcb, tcr = _vfp2_resize_rgb_channels(sub_t, nw, nh)
            pH, pW = y1 - y0, x1 - x0
            pfh = _vfp2_fast_fft_sz(pH + nh - 1, require_even=False)
            pfw = _vfp2_fast_fft_sz(pW + nw - 1, require_even=True)
            ml = _vfp2_zncc_map(*_vfp2_prep_stack_fft(sf_lum[None, y0:y1, x0:x1], pfh, pfw), pH, pW, pfh, pfw, tl)[0]
            mg = _vfp2_zncc_map(*_vfp2_prep_stack_fft(sf_gmag[None, y0:y1, x0:x1], pfh, pfw), pH, pW, pfh, pfw, tg)[0]
            mx = _vfp2_zncc_map(*_vfp2_prep_stack_fft(sf_gx[None, y0:y1, x0:x1], pfh, pfw), pH, pW, pfh, pfw, tgx)[0]
            my = _vfp2_zncc_map(*_vfp2_prep_stack_fft(sf_gy[None, y0:y1, x0:x1], pfh, pfw), pH, pW, pfh, pfw, tgy)[0]
            joint = 0.22 * ml + 0.26 * mg + 0.26 * mx + 0.26 * my
            mi = int(np.argmax(joint))
            vw = joint.shape[1]
            by, bx = mi // vw, mi % vw
            ay, ax = y0 + by, x0 + bx
            gscore = float(joint[by, bx])
            c_col = 0.5 * (
                max(0.0, _vfp2_zncc_1d(sf_cb[ay : ay + nh, ax : ax + nw], tcb))
                + max(0.0, _vfp2_zncc_1d(sf_cr[ay : ay + nh, ax : ax + nw], tcr))
            )
            # Mild -0.08 prior vs full-frame so true full-frame beats partial, while 0.85+ sky/reflection edits easily score 0.77+
            val = (0.88 * gscore + 0.12 * c_col) - 0.08
            if val > best_band:
                best_band = val
        return best_band

    cur_t = t_flip if (mode == "flip" and t_flip is not None) else t_rgb96
    yf, xf, hf, wf = meta[0], meta[1], meta[2], meta[3]
    best_fine = -1.0
    for sc_adj in (0.93, 1.0, 1.07):
        nh = max(12, min(SH, int(round(hf * SH * sc_adj))))
        nw = max(12, min(SW, int(round(wf * SW * sc_adj))))
        cy = int(round(yf * SH))
        cx = int(round(xf * SW))
        y0 = max(0, min(SH - nh, cy - 5))
        x0 = max(0, min(SW - nw, cx - 5))
        y1 = min(SH, y0 + nh + 10)
        x1 = min(SW, x0 + nw + 10)
        if y1 - y0 < nh or x1 - x0 < nw:
            continue
        tl, tg, tgx, tgy, tcb, tcr = _vfp2_resize_rgb_channels(cur_t, nw, nh)
        pH, pW = y1 - y0, x1 - x0
        pfh = _vfp2_fast_fft_sz(pH + nh - 1, require_even=False)
        pfw = _vfp2_fast_fft_sz(pW + nw - 1, require_even=True)
        ml = _vfp2_zncc_map(*_vfp2_prep_stack_fft(sf_lum[None, y0:y1, x0:x1], pfh, pfw), pH, pW, pfh, pfw, tl)[0]
        mg = _vfp2_zncc_map(*_vfp2_prep_stack_fft(sf_gmag[None, y0:y1, x0:x1], pfh, pfw), pH, pW, pfh, pfw, tg)[0]
        mx = _vfp2_zncc_map(*_vfp2_prep_stack_fft(sf_gx[None, y0:y1, x0:x1], pfh, pfw), pH, pW, pfh, pfw, tgx)[0]
        my = _vfp2_zncc_map(*_vfp2_prep_stack_fft(sf_gy[None, y0:y1, x0:x1], pfh, pfw), pH, pW, pfh, pfw, tgy)[0]

        joint = 0.22 * ml + 0.26 * mg + 0.26 * mx + 0.26 * my
        mi = int(np.argmax(joint))
        vw = joint.shape[1]
        by, bx = mi // vw, mi % vw
        ay, ax = y0 + by, x0 + bx
        gscore = float(joint[by, bx])

        c_col = 0.5 * (
            max(0.0, _vfp2_zncc_1d(sf_cb[ay : ay + nh, ax : ax + nw], tcb))
            + max(0.0, _vfp2_zncc_1d(sf_cr[ay : ay + nh, ax : ax + nw], tcr))
        )

        # Robust 3x3 block gradient consensus (tolerates sky replacement / watermark / local retouch)
        block_vals: list[float] = []
        for br in range(3):
            r0 = (br * nh) // 3
            r1 = ((br + 1) * nh) // 3
            for bc in range(3):
                c0 = (bc * nw) // 3
                c1 = ((bc + 1) * nw) // 3
                if r1 - r0 >= 4 and c1 - c0 >= 4:
                    bx_s = _vfp2_zncc_1d(sf_gx[ay + r0 : ay + r1, ax + c0 : ax + c1], tgx[r0:r1, c0:c1])
                    by_s = _vfp2_zncc_1d(sf_gy[ay + r0 : ay + r1, ax + c0 : ax + c1], tgy[r0:r1, c0:c1])
                    bl_s = _vfp2_zncc_1d(sf_lum[ay + r0 : ay + r1, ax + c0 : ax + c1], tl[r0:r1, c0:c1])
                    block_vals.append(0.35 * bx_s + 0.35 * by_s + 0.30 * bl_s)
        if len(block_vals) >= 6:
            block_vals.sort(reverse=True)
            robust_blk = sum(block_vals[:6]) / 6.0
        else:
            robust_blk = gscore

        area_ratio = (nh * nw) / float(SH * SW)
        crop_pen = 0.0 if area_ratio >= 0.35 else (0.35 - area_ratio) * 0.06
        val = 0.62 * gscore + 0.28 * robust_blk + 0.10 * c_col - crop_pen
        if val > best_fine:
            best_fine = val
    return best_fine


def _vfp2_score_target(
    t_rgb96: Any,
    pool_items: list[tuple[dict[str, Any], bytes, int, int, dict[str, str]]],
    compiled_groups: list[dict[str, Any]],
) -> list[tuple[float, int]]:
    n_pool = len(pool_items)
    if n_pool == 0:
        return []

    # Bucket 1: Standard / full-frame crops (100%..68%) — guaranteed dedicated Top-28 slots so small sky patches never crowd them out!
    s_std, m_std = _vfp2_coarse_pass(t_rgb96, n_pool, compiled_groups, [1.0, 0.84, 0.68])
    best_by_idx: dict[int, float] = {}
    t_flip: Any = None

    for raw_i in np.argsort(-s_std)[:28]:
        i = int(raw_i)
        if m_std[i] is not None:
            val = _vfp2_fine_verify_one(t_rgb96, None, pool_items, i, "full", m_std[i])
            if val > best_by_idx.get(i, -2.0):
                best_by_idx[i] = val

    # Fast short-circuit when standard crop already found an unmistakable match (>= 0.72 => >= 85% calibrated)
    best_so_far = max(best_by_idx.values()) if best_by_idx else -1.0
    if best_so_far < 0.72:
        # Bucket 2: Deep / extreme telephoto crops (54%..32%) — dedicated Top-24 slots
        s_deep, m_deep = _vfp2_coarse_pass(t_rgb96, n_pool, compiled_groups, [0.54, 0.42, 0.32])
        extra_tasks: list[tuple[int, str, tuple[float, ...]]] = []
        for raw_i in np.argsort(-s_deep)[:24]:
            i = int(raw_i)
            if m_deep[i] is not None:
                extra_tasks.append((i, "full", m_deep[i]))

        # Probes A & B: Middle band & bottom-60% band — catches PS sky replacement AND synthetic mirror water reflections!
        th0 = t_rgb96.shape[0]
        if th0 >= 24:
            mid_patch = t_rgb96[int(th0 * 0.22) : int(th0 * 0.64), :, :]
            ms, mm = _vfp2_coarse_pass(mid_patch, n_pool, compiled_groups, [1.0, 0.80, 0.62], min_dim=6, crop_pen_k=0.04)
            for raw_i in np.argsort(-ms)[:14]:
                i = int(raw_i)
                if mm[i] is not None:
                    extra_tasks.append((i, "mid", mm[i]))

            bot_patch = t_rgb96[int(th0 * 0.40) :, :, :]
            bs, bm = _vfp2_coarse_pass(bot_patch, n_pool, compiled_groups, [1.0, 0.80, 0.62], min_dim=6, crop_pen_k=0.04)
            for raw_i in np.argsort(-bs)[:14]:
                i = int(raw_i)
                if bm[i] is not None:
                    extra_tasks.append((i, "bot", bm[i]))

        # Probe C: Horizontal mirror flip check
        t_flip = np.ascontiguousarray(t_rgb96[:, ::-1, :])
        fs, fm = _vfp2_coarse_pass(t_flip, n_pool, compiled_groups, [1.0, 0.78, 0.58])
        for raw_i in np.argsort(-fs)[:8]:
            i = int(raw_i)
            if fm[i] is not None and float(fs[i]) > (float(s_std[i]) + 0.04):
                extra_tasks.append((i, "flip", fm[i]))

        for i, mode, meta in extra_tasks:
            val = _vfp2_fine_verify_one(t_rgb96, t_flip, pool_items, i, mode, meta)
            if val > best_by_idx.get(i, -2.0):
                best_by_idx[i] = val

    final_scores = [(val, i) for i, val in best_by_idx.items()]
    final_scores.sort(key=lambda x: -x[0])
    return final_scores


def _match_pc_folder_exif_sync(
    folder: Path | list[Path],
    targets: list[dict[str, Any]],
    target_thumbs: dict[str, bytes],
    min_score: int = 72,
    use_visual: bool = True,
    top_k: int = 1,
) -> dict[str, Any]:
    exif_exts = RAW_IMAGE_EXTS | {".jpg", ".jpeg"}
    folder_list = [folder] if isinstance(folder, Path) else list(folder)
    resolved_roots: list[Path] = []
    seen_roots: set[str] = set()
    app_res = BASE_DIR.resolve()
    for fld in folder_list:
        try:
            rr = fld.resolve()
        except OSError:
            continue
        rr_s = str(rr).lower()
        if rr == app_res or not rr.is_dir() or rr_s in seen_roots:
            continue
        seen_roots.add(rr_s)
        resolved_roots.append(rr)

    multi_root = len(resolved_roots) > 1
    folder_label = " + ".join(str(r) for r in resolved_roots) if resolved_roots else ""
    all_files: list[dict[str, Any]] = []
    by_stem: dict[str, list[dict[str, Any]]] = {}
    seen_file_keys: set[str] = set()

    scanned = 0
    for root_res in resolved_roots:
        root_tag = root_res.name
        for root_s, dirs, files in os.walk(root_res):
            dirs[:] = [d for d in sorted(dirs) if not d.startswith(".") and d.lower() not in SKIP_LIST_NAMES]
            rp = Path(root_s)
            try:
                if rp.resolve() == app_res:
                    dirs[:] = []
                    continue
            except OSError:
                continue
            try:
                rel_dir = str(rp.resolve().relative_to(root_res))
            except Exception:
                rel_dir = ""
            rel_dir_l = rel_dir.lower()
            in_edited = any(h in rel_dir_l for h in _EDITED_DIR_HINTS)
            for fn in sorted(files):
                if fn.startswith("."):
                    continue
                fp = rp / fn
                ext = fp.suffix.lower()
                if ext not in exif_exts:
                    continue
                fp_key = str(fp).lower()
                if fp_key in seen_file_keys:
                    continue
                seen_file_keys.add(fp_key)
                scanned += 1
                if scanned > 25000:
                    break
                try:
                    st = fp.stat()
                except OSError:
                    continue
                if st.st_size <= 0:
                    continue
                rel_p = fn if rel_dir in ("", ".") else f"{rel_dir}/{fn}"
                if multi_root:
                    rel_p = f"{root_tag}/{rel_p}"
                rec = {
                    "fp": fp,
                    "path_key": fp_key,
                    "st": st,
                    "name": fn,
                    "stem": fp.stem.lower(),
                    "rel": rel_p.replace("\\", "/"),
                    "size": int(st.st_size),
                    "mtime": int(st.st_mtime),
                    "is_raw": ext in RAW_IMAGE_EXTS,
                    "in_edited": in_edited,
                }
                all_files.append(rec)
                for k in _stem_lookup_keys(fp.stem):
                    by_stem.setdefault(k, []).append(rec)
            if scanned > 25000:
                break
        if scanned > 25000:
            break

    top_k = max(1, min(12, int(top_k or 1)))
    candidates_out: list[dict[str, Any]] = []
    fallback_out: list[dict[str, Any]] = []
    visual_targets: list[dict[str, Any]] = []
    used_src_by_target: dict[str, set[str]] = {}
    used_exif_sig_by_target: dict[str, set[tuple[str, ...]]] = {}

    def _exif_dedup_sig(ex: dict[str, str], stem_str: str) -> tuple[str, ...]:
        base_k = (_stem_lookup_keys(stem_str) or [stem_str.lower()])[-1]
        return (
            base_k,
            str(ex.get("model") or ""),
            str(ex.get("focal") or ""),
            str(ex.get("fnumber") or ""),
            str(ex.get("exposure") or ""),
            str(ex.get("iso") or ""),
            str(ex.get("taken_at") or ""),
            str(ex.get("taken_time") or ""),
        )

    # Stage 1: Exact / variant filename stem match (instant, prefers RAW & non-edited dir)
    for t in targets:
        t_rel = str(t.get("rel") or "")
        t_name = str(t.get("name") or Path(t_rel).name)
        t_stem = Path(t_name).stem.lower()
        keys = _stem_lookup_keys(Path(t_name).stem)
        pool: list[tuple[int, dict[str, Any]]] = []
        seen_p: set[str] = set()
        for ki, k in enumerate(keys):
            for rec in by_stem.get(k, []):
                ps = str(rec["fp"])
                if ps in seen_p:
                    continue
                seen_p.add(ps)
                exact = rec["stem"] == t_stem
                pri = (100 if rec["is_raw"] else (80 if not rec["in_edited"] else 50)) + (10 if exact else (5 if ki == 0 else 0))
                pool.append((pri, rec))
        pool.sort(key=lambda x: (-x[0], not x[1]["is_raw"], x[1]["mtime"]))

        name_limit = 1 if top_k == 1 else min(3, top_k)
        found_for_t = 0
        used_set = used_src_by_target.setdefault(t_rel, set())
        sig_set = used_exif_sig_by_target.setdefault(t_rel, set())
        for _, rec in pool[: max(8, name_limit * 3)]:
            ex = _extract_gallery_exif_local(rec["fp"])
            if _has_real_exif_dict(ex):
                dsig = _exif_dedup_sig(ex, Path(rec["name"]).stem)
                if rec["in_edited"] and not rec["is_raw"] and dsig in sig_set:
                    continue
                matched_score = 100 if rec["stem"] == t_stem else 96
                used_set.add(str(rec["fp"]))
                sig_set.add(dsig)
                candidates_out.append({
                    "target": t,
                    "source": {
                        "name": rec["name"],
                        "rel": rec["rel"],
                        "path": str(rec["fp"]),
                        "mtime": rec["mtime"],
                        "size": rec["size"],
                        "is_raw": rec["is_raw"],
                        "exif": ex,
                    },
                    "score": matched_score,
                    "match_type": "name",
                })
                found_for_t += 1
                if found_for_t >= name_limit:
                    break

        if found_for_t == 0 or top_k > 1:
            visual_targets.append(t)

    # Stage 2: Full-coverage V3 Multi-Scale Coherent ZNCC (NumPy, up to 20,000 files — zero truncation!)
    visual_checked = 0
    best_visual_score = 0
    engine_name = "v3_zncc" if np is not None else "v1_dhash"
    if use_visual and visual_targets and all_files:
        from concurrent.futures import ThreadPoolExecutor

        if np is not None:
            _vfp2_load_disk_cache()
            t_rgbs: list[tuple[dict[str, Any], Any]] = []
            for t in visual_targets:
                tb = target_thumbs.get(str(t.get("rel") or ""))
                if not tb:
                    continue
                try:
                    with Image.open(io.BytesIO(tb)) as im:
                        im = ImageOps.exif_transpose(im)
                        rb, tw96, th96 = _extract_rgb96_pil(im)
                        t_rgbs.append((t, np.frombuffer(rb, dtype=np.uint8).reshape((th96, tw96, 3))))
                except Exception:
                    continue

            if t_rgbs:
                ordered_files = sorted(all_files, key=lambda r: (r["in_edited"], not r["is_raw"], -r["mtime"]))[:20000]

                def _eval_v2(rec: dict[str, Any]):
                    return rec, _compute_local_vfp2_and_exif(rec["fp"], rec["st"])

                pool_items: list[tuple[dict[str, Any], bytes, int, int, dict[str, str]]] = []
                with ThreadPoolExecutor(max_workers=8) as ex_pool:
                    for rec, (rgb_b, w96, h96, ex_s) in ex_pool.map(_eval_v2, ordered_files):
                        visual_checked += 1
                        if rgb_b is not None and w96 >= 12 and h96 >= 12 and _has_real_exif_dict(ex_s):
                            pool_items.append((rec, rgb_b, w96, h96, ex_s))

                _vfp2_save_disk_cache()

                if pool_items:
                    compiled_groups = _vfp2_get_or_build_group_index(folder_label, pool_items)
                    for t, t_rgb96 in t_rgbs:
                        t_rel = str(t.get("rel") or "")
                        used_set = used_src_by_target.setdefault(t_rel, set())
                        sig_set = used_exif_sig_by_target.setdefault(t_rel, set())
                        already_n = len(used_set)
                        remain_k = max(0, top_k - already_n)
                        if remain_k <= 0:
                            continue
                        ranked = _vfp2_score_target(t_rgb96, pool_items, compiled_groups)
                        added_k = 0
                        top_vis_sc = _calibrate_v2_score(ranked[0][0]) if ranked else 0
                        for raw_val, idx in ranked:
                            rec, _, _, _, ex_s = pool_items[idx]
                            rec_p = str(rec["fp"])
                            if rec_p in used_set:
                                continue
                            sc = _calibrate_v2_score(raw_val)
                            if sc > best_visual_score:
                                best_visual_score = sc
                            item_obj = {
                                "target": t,
                                "source": {
                                    "name": rec["name"],
                                    "rel": rec["rel"],
                                    "path": rec_p,
                                    "mtime": rec["mtime"],
                                    "size": rec["size"],
                                    "is_raw": rec["is_raw"],
                                    "exif": ex_s,
                                },
                                "score": sc,
                                "match_type": "visual",
                            }
                            # Collect low-confidence fallbacks in single-photo picker mode so user can always expand & inspect
                            if sc < min_score or (top_vis_sc >= 86 and sc < 72 and (top_vis_sc - sc) >= 20):
                                if top_k > 1 and len(fallback_out) < 6 and sc >= 28:
                                    fallback_out.append(item_obj)
                                continue
                            dsig = _exif_dedup_sig(ex_s, Path(rec["name"]).stem)
                            if rec["in_edited"] and not rec["is_raw"] and dsig in sig_set:
                                continue
                            used_set.add(rec_p)
                            sig_set.add(dsig)
                            candidates_out.append(item_obj)
                            added_k += 1
                            if added_k >= remain_k:
                                break
        else:
            t_vfps: list[tuple[dict[str, Any], dict[str, Any], int, int]] = []
            for t in visual_targets:
                tb = target_thumbs.get(str(t.get("rel") or ""))
                if not tb:
                    continue
                vfp, tw, th = _compute_bytes_vfp(tb)
                if vfp:
                    t_vfps.append((t, vfp, tw or int(t.get("width") or 0), th or int(t.get("height") or 0)))

            if t_vfps:
                ordered_files = sorted(all_files, key=lambda r: (r["in_edited"], not r["is_raw"], -r["mtime"]))[:400]

                def _eval_one(rec: dict[str, Any]):
                    return rec, _compute_local_vfp_and_exif(rec["fp"], rec["st"])

                hits_by_target: dict[str, list[tuple[int, dict[str, Any], dict[str, str]]]] = {}
                with ThreadPoolExecutor(max_workers=4) as ex_pool:
                    for rec, (vfp_s, ex_s, sw, sh) in ex_pool.map(_eval_one, ordered_files):
                        visual_checked += 1
                        if not vfp_s or not _has_real_exif_dict(ex_s):
                            continue
                        rec_p = str(rec["fp"])
                        for t, vfp_t, tw, th in t_vfps:
                            t_rel = str(t.get("rel") or "")
                            if rec_p in used_src_by_target.get(t_rel, set()):
                                continue
                            sc = _pc_vfp_similarity(vfp_t, vfp_s, str(t.get("name") or ""), rec["name"], tw, th, sw, sh)
                            if sc > best_visual_score:
                                best_visual_score = sc
                            if sc >= min_score:
                                hits_by_target.setdefault(t_rel, []).append((sc, rec, ex_s))

                for t, _, _, _ in t_vfps:
                    t_rel = str(t.get("rel") or "")
                    already_n = len(used_src_by_target.get(t_rel, set()))
                    remain_k = max(0, top_k - already_n)
                    if remain_k <= 0:
                        continue
                    t_hits = hits_by_target.get(t_rel) or []
                    t_hits.sort(key=lambda x: (-x[0], not x[1]["is_raw"], x[1]["mtime"]))
                    for sc, rec, ex_s in t_hits[:remain_k]:
                        candidates_out.append({
                            "target": t,
                            "source": {
                                "name": rec["name"],
                                "rel": rec["rel"],
                                "path": str(rec["fp"]),
                                "mtime": rec["mtime"],
                                "size": rec["size"],
                                "is_raw": rec["is_raw"],
                                "exif": ex_s,
                            },
                            "score": sc,
                            "match_type": "visual",
                        })

    candidates_out.sort(key=lambda x: (0 if x["match_type"] == "name" else 1, -int(x["score"]), not bool(x["source"].get("is_raw"))))
    return {
        "ok": True,
        "pc_online": True,
        "engine": engine_name,
        "folder": folder_label,
        "folders_count": len(resolved_roots),
        "scanned_files": len(all_files),
        "visual_checked": visual_checked,
        "best_visual_score": best_visual_score,
        "candidates": candidates_out,
        "fallback_candidates": fallback_out,
    }


@app.post("/api/pc-gallery-sync/match-exif")
async def api_gallery_pc_match_exif(
    request: Request,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="无效请求")

    raw_folders_arg = body.get("folders")
    raw_folder = str(body.get("folder") or "").strip()
    scan_roots: list[Path] = []

    if raw_folder == "__ALL__" or (isinstance(raw_folders_arg, list) and len(raw_folders_arg) > 0):
        cand_strs: list[str] = []
        if isinstance(raw_folders_arg, list) and raw_folders_arg:
            cand_strs = [str(x).strip() for x in raw_folders_arg if str(x).strip()]
        else:
            prev_r = CONFIG.get("gallery_match_recent") if isinstance(CONFIG.get("gallery_match_recent"), list) else []
            cand_strs = (
                [str(CONFIG.get("gallery_match_dir") or "")]
                + [str(x) for x in prev_r if isinstance(x, str)]
                + [str(CONFIG.get("gallery_exif_root") or ""), str(Path.home() / "Pictures" / "RAW"), str(Path.home() / "Pictures")]
            )
        seen_r: set[str] = set()
        for cs in cand_strs:
            if not cs or cs == "__ALL__":
                continue
            try:
                p = _resolve_existing_path(cs)
                if p.is_dir() and p.resolve() != BASE_DIR.resolve():
                    pk = str(p.resolve()).lower()
                    if pk not in seen_r:
                        seen_r.add(pk)
                        scan_roots.append(p)
            except HTTPException:
                continue
        if not scan_roots:
            raise HTTPException(status_code=400, detail="未找到可用的常用原片文件夹")
    else:
        if not raw_folder:
            raw_folder = str(CONFIG.get("gallery_match_dir") or CONFIG.get("gallery_exif_root") or "").strip()
        if not raw_folder:
            for cand in (Path.home() / "Pictures" / "RAW", Path.home() / "Pictures", Path.home() / "Pictures"):
                if cand.is_dir():
                    raw_folder = str(cand)
                    break
        if not raw_folder:
            raise HTTPException(status_code=400, detail="请选择或填写电脑原片文件夹")
        folder = _resolve_existing_path(raw_folder)
        if not folder.is_dir():
            raise HTTPException(status_code=400, detail="指定路径不是文件夹")
        if folder.resolve() == BASE_DIR.resolve():
            raise HTTPException(status_code=403, detail="禁止扫描网盘程序目录")
        folder_s = str(folder)
        CONFIG["gallery_match_dir"] = folder_s
        prev_recent = CONFIG.get("gallery_match_recent") if isinstance(CONFIG.get("gallery_match_recent"), list) else []
        new_recent = [folder_s] + [str(x) for x in prev_recent if isinstance(x, str) and x != folder_s]
        CONFIG["gallery_match_recent"] = new_recent[:5]
        _save_config()
        scan_roots = [folder]

    targets = body.get("targets")
    if not isinstance(targets, list) or not targets:
        cloud_data = await _cloud_json("GET", "/api/gallery/list")
        targets = [p for p in (cloud_data.get("photos") or []) if not _has_real_exif_dict(p.get("exif"))]
    targets = [t for t in targets[:80] if isinstance(t, dict) and t.get("rel")]
    if not targets:
        return {
            "ok": True,
            "pc_online": True,
            "folder": " + ".join(str(r) for r in scan_roots),
            "scanned_files": 0,
            "visual_checked": 0,
            "best_visual_score": 0,
            "candidates": [],
            "fallback_candidates": [],
        }

    min_score = max(46, min(98, int(body.get("min_score") or 64)))
    use_visual = bool(body.get("use_visual", True))
    top_k = max(1, min(12, int(body.get("top_k") or 1)))

    target_thumbs: dict[str, bytes] = {}
    if use_visual:
        base, tok = _cloud_fs_info()
        sess = await _get_http_session()
        hdrs = {"X-Cloud-Token": tok} if tok else {}

        async def _fetch_t(t_item: dict[str, Any]) -> None:
            rel = str(t_item.get("rel") or "")
            if not rel:
                return
            try:
                async with sess.get(
                    f"{base}/api/gallery/thumb",
                    params={"path": rel, "w": "180"},
                    headers=hdrs,
                    timeout=aiohttp.ClientTimeout(total=10),
                ) as resp:
                    if resp.status == 200:
                        target_thumbs[rel] = await resp.read()
            except Exception:
                pass

        await asyncio.gather(*(_fetch_t(t) for t in targets[:40]))

    return await asyncio.to_thread(_match_pc_folder_exif_sync, scan_roots, targets, target_thumbs, min_score, use_visual, top_k)


@app.post("/api/pc-gallery-sync/scan")
async def api_gallery_pc_sync_scan(
    request: Request,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="无效请求")
    raw_src = str(body.get("source_dir") or "").strip()
    if not raw_src:
        raise HTTPException(status_code=400, detail="请填写要扫描的电脑照片目录")
    src_dir = _resolve_existing_path(raw_src)
    if not src_dir.is_dir():
        raise HTTPException(status_code=400, detail="指定路径不是文件夹")
    if src_dir.resolve() == BASE_DIR.resolve():
        raise HTTPException(status_code=403, detail="禁止扫描网盘程序目录")
    raw_exif = str(body.get("exif_root") or "").strip()
    exif_dir: Path | None = None
    if raw_exif:
        try:
            cand = _resolve_existing_path(raw_exif)
            if cand.is_dir() and cand.resolve() != BASE_DIR.resolve():
                exif_dir = cand
        except HTTPException:
            exif_dir = None
    raw_alb = str(body.get("album") or "").strip()
    if raw_alb in ("默认画廊", "未分类"):
        raw_alb = ""
    clean_alb = "".join("_" if c in '\\/:*?"<>|' else c for c in raw_alb).strip().strip(".")
    include_raw = bool(body.get("include_raw"))
    auto_subalbum = bool(body.get("auto_subalbum"))
    # Remember user's preferred sync folders in config
    CONFIG["gallery_sync_dir"] = str(src_dir)
    CONFIG["gallery_exif_root"] = str(exif_dir) if exif_dir else ""
    CONFIG["gallery_sync_album"] = clean_alb
    CONFIG["gallery_sync_auto_subalbum"] = auto_subalbum
    _save_config()

    cloud_data = await _cloud_json("GET", "/api/gallery/list")
    cloud_photos = cloud_data.get("photos") or []
    return await asyncio.to_thread(_scan_pc_sync_candidates, src_dir, exif_dir, clean_alb, include_raw, cloud_photos, auto_subalbum)


@app.post("/api/pc-gallery-sync/run")
async def api_gallery_pc_sync_run(
    request: Request,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    body = await request.json()
    items = body.get("items") if isinstance(body, dict) else None
    if not isinstance(items, list) or not items:
        raise HTTPException(status_code=400, detail="未选择要同步的照片")
    base, tok = _cloud_fs_info()
    sess = await _get_http_session()
    uploaded = 0
    exif_attached = 0
    failed = 0
    errors: list[str] = []

    for it in items[:120]:
        if not isinstance(it, dict):
            continue
        raw_p = str(it.get("path") or "").strip()
        try:
            fp = _resolve_existing_path(raw_p)
            if not fp.is_file():
                continue
        except HTTPException as e:
            failed += 1
            errors.append(f"{Path(raw_p).name}: {e.detail}")
            continue
        raw_alb = str(it.get("album") or "").strip()
        if raw_alb in ("默认画廊", "未分类"):
            raw_alb = ""
        clean_alb = "".join("_" if c in '\\/:*?"<>|' else c for c in raw_alb).strip().strip(".")
        rel_dir = f"摄影画廊/{clean_alb}" if clean_alb else "摄影画廊"
        fsize = fp.stat().st_size

        async def _file_gen(p_file=fp):
            with p_file.open("rb") as f:
                while True:
                    chunk = f.read(512 * 1024)
                    if not chunk:
                        break
                    yield chunk

        hdrs = {"Content-Length": str(fsize)}
        if tok:
            hdrs["X-Cloud-Token"] = tok
        params = {"target_dir": rel_dir, "filename": fp.name, "overwrite": "1"}
        try:
            async with sess.post(
                f"{base}/api/upload",
                params=params,
                headers=hdrs,
                data=_file_gen(),
                timeout=aiohttp.ClientTimeout(total=300),
            ) as resp:
                res = await resp.json(content_type=None)
                if resp.status >= 400:
                    failed += 1
                    errors.append(f"{fp.name}: {res.get('detail') or '上传失败'}")
                    continue
                saved_name = str(res.get("name") or fp.name)
                uploaded += 1
            b_ex = it.get("borrowed_exif")
            if isinstance(b_ex, dict) and b_ex:
                gal_rel = f"{clean_alb}/{saved_name}" if clean_alb else saved_name
                try:
                    await _cloud_json("POST", "/api/gallery/meta", json_body={"path": gal_rel, "custom_exif": b_ex})
                    exif_attached += 1
                except Exception:
                    pass
        except Exception as e:
            failed += 1
            errors.append(f"{fp.name}: {e}")

    _cloud_info_cache["ts"] = 0.0
    _invalidate_local_gallery_cache()
    if uploaded:
        _record_activity("upload", f"电脑一键增量同步 {uploaded} 张画廊作品", f"自动借参 {exif_attached} 张", path="cloud://摄影画廊")
    return {"ok": True, "uploaded": uploaded, "exif_attached": exif_attached, "failed": failed, "errors": errors[:8]}


def _cleanup_local_chunks() -> None:
    try:
        if not CHUNK_UPLOAD_DIR.is_dir():
            return
        now = time.time()
        for d in CHUNK_UPLOAD_DIR.iterdir():
            if d.is_dir() and (now - d.stat().st_mtime) > CHUNK_EXPIRE_SECONDS:
                shutil.rmtree(d, ignore_errors=True)
    except Exception:
        pass


def _valid_chunk_uid(uid: str) -> str:
    s = (uid or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{16,40}", s):
        raise HTTPException(status_code=400, detail="无效的 upload_id")
    return s


def _expected_chunk_len(total_size: int, chunk_size: int, total_chunks: int, idx: int) -> int:
    if idx < 0 or idx >= total_chunks:
        return -1
    if idx < total_chunks - 1:
        return chunk_size
    rem = total_size - (total_chunks - 1) * chunk_size
    return rem if rem > 0 else 0


@app.post("/api/upload-chunk/init")
@app.post("/api/gallery/upload-chunk/init")
async def api_upload_chunk_init(
    request: Request,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="无效请求")
    is_gallery = bool(body.get("is_gallery"))
    target_dir = str(body.get("target_dir") or "").strip()
    if is_gallery or _is_cloud_path(target_dir):
        fwd = dict(body)
        if not is_gallery:
            fwd["target_dir"] = _cloud_rel(target_dir)
        res = await _cloud_json("POST", "/api/upload-chunk/init", json_body=fwd)
        res["dest_scope"] = "cloud"
        return res

    await asyncio.to_thread(_cleanup_local_chunks)
    upload_root = _resolve_upload_target(target_dir)
    raw_name = Path(str(body.get("filename") or "upload.bin")).name
    safe_name = "".join("_" if c in '\\/:*?"<>|' else c for c in raw_name).strip()
    if not safe_name or safe_name in (".", ".."):
        safe_name = "upload.bin"
    total_size = int(body.get("total_size") or 0)
    chunk_size = max(256 * 1024, min(int(body.get("chunk_size") or (4 * 1024 * 1024)), MAX_CHUNK_SIZE))
    total_chunks = int(body.get("total_chunks") or ((total_size + chunk_size - 1) // chunk_size if total_size > 0 else 1))
    if total_size < 0 or total_chunks < 1 or total_chunks > MAX_TOTAL_CHUNKS:
        raise HTTPException(status_code=400, detail="文件大小或分片数量超出限制")
    file_mtime = str(body.get("file_mtime") or "0")
    uid = hashlib.sha1(f"pc|{upload_root}|{safe_name}|{total_size}|{file_mtime}".encode("utf-8")).hexdigest()[:24]
    sess_dir = CHUNK_UPLOAD_DIR / uid
    sess_dir.mkdir(parents=True, exist_ok=True)
    meta_f = sess_dir / "meta.json"
    uploaded: list[int] = []
    resumed = False
    if meta_f.is_file():
        try:
            prev = json.loads(meta_f.read_text(encoding="utf-8"))
            if (
                int(prev.get("total_size", -1)) == total_size
                and int(prev.get("chunk_size", -1)) == chunk_size
                and int(prev.get("total_chunks", -1)) == total_chunks
            ):
                for i in range(total_chunks):
                    pf = sess_dir / f"part_{i:06d}"
                    if pf.is_file() and pf.stat().st_size == _expected_chunk_len(total_size, chunk_size, total_chunks, i):
                        uploaded.append(i)
                resumed = len(uploaded) > 0
            else:
                for old_p in sess_dir.glob("part_*"):
                    old_p.unlink(missing_ok=True)
        except Exception:
            pass
    meta = {
        "upload_id": uid,
        "dest_dir": str(upload_root),
        "filename": safe_name,
        "total_size": total_size,
        "chunk_size": chunk_size,
        "total_chunks": total_chunks,
        "updated_at": time.time(),
    }
    meta_f.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return {
        "ok": True,
        "upload_id": uid,
        "chunk_size": chunk_size,
        "total_chunks": total_chunks,
        "uploaded_chunks": uploaded,
        "resumed": resumed,
        "dest_scope": "pc",
    }


@app.post("/api/upload-chunk/part")
@app.post("/api/gallery/upload-chunk/part")
async def api_upload_chunk_part(
    request: Request,
    upload_id: str = Query(...),
    index: int = Query(...),
    scope: str = Query("pc"),
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    uid = _valid_chunk_uid(upload_id)
    if scope == "cloud":
        base, tok = _cloud_fs_info()
        sess = await _get_http_session()
        hdrs: dict[str, str] = {}
        if tok:
            hdrs["X-Cloud-Token"] = tok
        if request.headers.get("content-length"):
            hdrs["Content-Length"] = request.headers["content-length"]
        try:
            async with sess.post(
                f"{base}/api/upload-chunk/part",
                params={"upload_id": uid, "index": str(index)},
                headers=hdrs,
                data=request.stream(),
                timeout=aiohttp.ClientTimeout(total=180),
            ) as resp:
                res = await resp.json(content_type=None)
                if resp.status >= 400:
                    raise HTTPException(status_code=resp.status, detail=res.get("detail") or "云端分片上传失败")
                return res
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=503, detail=f"云端分片上传失败：{e}")

    sess_dir = CHUNK_UPLOAD_DIR / uid
    meta_f = sess_dir / "meta.json"
    if not meta_f.is_file():
        raise HTTPException(status_code=404, detail="上传会话不存在或已过期")
    meta = json.loads(meta_f.read_text(encoding="utf-8"))
    exp_len = _expected_chunk_len(int(meta["total_size"]), int(meta["chunk_size"]), int(meta["total_chunks"]), index)
    if exp_len < 0:
        raise HTTPException(status_code=400, detail="无效的分片序号")
    raw_body = await request.body()
    if len(raw_body) > MAX_CHUNK_SIZE + 65536:
        raise HTTPException(status_code=413, detail="分片体积异常")
    if exp_len > 0 and len(raw_body) != exp_len:
        raise HTTPException(status_code=400, detail=f"分片 #{index} 长度不完整 ({len(raw_body)}/{exp_len})")
    tmp_part = sess_dir / f"part_{index:06d}_{secrets.token_hex(3)}.tmp"
    final_part = sess_dir / f"part_{index:06d}"
    tmp_part.write_bytes(raw_body)
    tmp_part.replace(final_part)
    try:
        os.utime(sess_dir, None)
    except OSError:
        pass
    return {"ok": True, "index": index, "size": len(raw_body)}


@app.post("/api/upload-chunk/finish")
@app.post("/api/gallery/upload-chunk/finish")
async def api_upload_chunk_finish(
    request: Request,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="无效请求")
    uid = _valid_chunk_uid(str(body.get("upload_id") or ""))
    scope = str(body.get("scope") or "pc")
    if scope == "cloud":
        res = await _cloud_json("POST", "/api/upload-chunk/finish", json_body={"upload_id": uid})
        _cloud_info_cache["ts"] = 0.0
        _invalidate_local_gallery_cache()
        if res.get("name"):
            _record_activity("upload", f"云端断点续传完成：{res['name']}", str(res.get("path") or ""), path=str(res.get("path") or ""), size=int(res.get("size") or 0))
        return res

    sess_dir = CHUNK_UPLOAD_DIR / uid
    meta_f = sess_dir / "meta.json"
    if not meta_f.is_file():
        raise HTTPException(status_code=404, detail="上传会话不存在或已过期")
    meta = json.loads(meta_f.read_text(encoding="utf-8"))
    total_chunks = int(meta["total_chunks"])
    total_size = int(meta["total_size"])
    chunk_size = int(meta["chunk_size"])
    dest_dir = _resolve_upload_target(str(meta["dest_dir"]))
    safe_name = str(meta["filename"])

    def _merge_local() -> Path:
        for i in range(total_chunks):
            pf = sess_dir / f"part_{i:06d}"
            exp_len = _expected_chunk_len(total_size, chunk_size, total_chunks, i)
            if not pf.is_file() or (exp_len > 0 and pf.stat().st_size != exp_len):
                raise ValueError(f"缺少分片 #{i}，请重试续传")
        stem = Path(safe_name).stem
        suffix = Path(safe_name).suffix
        target = dest_dir / safe_name
        counter = 1
        while target.exists():
            target = dest_dir / f"{stem} ({counter}){suffix}"
            counter += 1
        merged_tmp = dest_dir / f".merge_{secrets.token_hex(6)}.tmp"
        try:
            with merged_tmp.open("wb") as out_f:
                for i in range(total_chunks):
                    with (sess_dir / f"part_{i:06d}").open("rb") as in_f:
                        shutil.copyfileobj(in_f, out_f, 512 * 1024)
            merged_tmp.replace(target)
        finally:
            if merged_tmp.exists():
                merged_tmp.unlink(missing_ok=True)
            shutil.rmtree(sess_dir, ignore_errors=True)
        return target

    try:
        final_p = await asyncio.to_thread(_merge_local)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    fsize = final_p.stat().st_size
    _record_activity("upload", f"断点续传文件：{final_p.name}", str(dest_dir), path=str(dest_dir), size=fsize, extra={"file_path": str(final_p)})
    return {
        "ok": True,
        "count": 1,
        "name": final_p.name,
        "saved": [{"name": final_p.name, "size": fsize, "path": str(final_p)}],
        "size": fsize,
        "path": str(final_p),
        "upload_dir": str(dest_dir),
        "folder_name": dest_dir.name or str(dest_dir),
    }


@app.get("/sw.js")
async def serve_service_worker() -> Response:
    return Response(
        content=SW_JS_BYTES,
        media_type="application/javascript; charset=utf-8",
        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
    )


@app.get("/apple-touch-icon.png")
@app.get("/apple-touch-icon-precomposed.png")
@app.get("/favicon.ico")
async def serve_apple_touch_icon() -> FileResponse:
    icon_path = await asyncio.to_thread(_ensure_apple_touch_icon)
    return FileResponse(
        path=str(icon_path),
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/login-bg.webp")
async def serve_login_bg() -> FileResponse:
    bg_path = BASE_DIR / "login_bg.webp"
    if not bg_path.is_file():
        raise HTTPException(status_code=404, detail="背景图不存在")
    return FileResponse(
        path=str(bg_path),
        media_type="image/webp",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/manifest.json")
async def serve_web_manifest() -> JSONResponse:
    site_name = str(CONFIG.get("site_name") or "PC Mobile Drive")
    manifest = {
        "name": site_name,
        "short_name": site_name,
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "background_color": "#f2f3f7",
        "theme_color": "#007aff",
        "icons": [
            {
                "src": "/apple-touch-icon.png?v=2",
                "sizes": "180x180",
                "type": "image/png",
                "purpose": "any maskable",
            }
        ],
    }
    return JSONResponse(
        manifest,
        media_type="application/manifest+json",
        headers={"Cache-Control": "public, max-age=300"},
    )


def _get_cache_stats_sync(force: bool = False) -> dict[str, int]:
    now = time.time()
    if not force and _cache_stats_cache["data"] is not None and now - _cache_stats_cache["ts"] < 15.0:
        return _cache_stats_cache["data"]
    thumb_count = 0
    thumb_bytes = 0
    if THUMB_CACHE_DIR.exists():
        for p in THUMB_CACHE_DIR.iterdir():
            if p.is_file():
                try:
                    thumb_bytes += p.stat().st_size
                    thumb_count += 1
                except OSError:
                    pass
    zip_count = 0
    zip_bytes = 0
    if ZIP_TMP_DIR.exists():
        for p in ZIP_TMP_DIR.iterdir():
            if p.is_file():
                try:
                    zip_bytes += p.stat().st_size
                    zip_count += 1
                except OSError:
                    pass
    res = {
        "thumb_count": thumb_count,
        "thumb_bytes": thumb_bytes,
        "zip_count": zip_count,
        "zip_bytes": zip_bytes,
        "total_bytes": thumb_bytes + zip_bytes,
    }
    _cache_stats_cache["ts"] = now
    _cache_stats_cache["data"] = res
    return res


def _clear_cache_sync() -> dict[str, int]:
    removed = 0
    freed = 0
    for d in (THUMB_CACHE_DIR, ZIP_TMP_DIR):
        if d.exists():
            for p in d.iterdir():
                if p.is_file():
                    try:
                        sz = p.stat().st_size
                        p.unlink(missing_ok=True)
                        removed += 1
                        freed += sz
                    except OSError:
                        pass
    _zip_tokens.clear()
    _large_scan_cache.clear()
    _cache_stats_cache["ts"] = 0.0
    _cache_stats_cache["data"] = None
    _settings_probe_cache["ts"] = 0.0
    _settings_probe_cache["data"] = None
    return {"removed_files": removed, "freed_bytes": freed}


def _probe_tcp_sync(host: str, port: int, timeout: float = 0.9) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False


async def _probe_llbot_status() -> tuple[bool, bool, str]:
    """真正探测 LLBot WS 通道连通性及 QQ 账号在线状态（data.online）。"""
    ws_url, token = _get_llbot_ws_info()
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        sess = await _get_http_session()
        async with sess.ws_connect(ws_url, headers=headers, timeout=2.5, heartbeat=None) as ws:
            echo = f"st_{secrets.token_hex(4)}"
            await ws.send_json({"action": "get_status", "params": {}, "echo": echo})
            deadline = time.time() + 2.0
            while time.time() < deadline:
                rem = max(0.1, deadline - time.time())
                msg = await asyncio.wait_for(ws.receive(), timeout=rem)
                if msg.type == aiohttp.WSMsgType.TEXT:
                    try:
                        payload = json.loads(msg.data)
                    except Exception:
                        continue
                    if payload.get("echo") == echo:
                        data = payload.get("data") or {}
                        qq_online = bool(data.get("online"))
                        return True, qq_online, ws_url
                elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                    break
            return True, False, ws_url
    except Exception:
        return False, False, ws_url


def _probe_tailscale_sync(force: bool = False) -> dict[str, Any]:
    now = time.time()
    if not force and _tailscale_cache["data"] is not None and now - _tailscale_cache["ts"] < 10.0:
        return _tailscale_cache["data"]
    res: dict[str, Any] = {
        "ok": False,
        "self_ip": "",
        "dns_name": "",
        "https_ready": False,
        "serve_https": False,
        "serve_http": False,
        "peers_online": 0,
        "detail": "未检测到 Tailscale",
    }
    if TAILSCALE_EXE.exists():
        try:
            creationflags = 0x08000000 if os.name == "nt" else 0
            out = subprocess.run(
                [str(TAILSCALE_EXE), "status", "--json"],
                capture_output=True,
                text=True,
                timeout=2.0,
                creationflags=creationflags,
            )
            if out.returncode == 0 and out.stdout:
                data = json.loads(out.stdout)
                state = str(data.get("BackendState") or "")
                self_info = data.get("Self") or {}
                ips = self_info.get("TailscaleIPs") or []
                ipv4 = next((ip for ip in ips if "." in str(ip)), "")
                dns_name = str(self_info.get("DNSName") or "").strip().rstrip(".")
                cert_domains = [str(x).strip().rstrip(".") for x in (data.get("CertDomains") or []) if x]
                peers = data.get("Peer") or {}
                online_peers = sum(1 for p in peers.values() if isinstance(p, dict) and p.get("Online"))
                peer_gateway_dns = ""
                for p in peers.values():
                    if isinstance(p, dict):
                        pdns = str(p.get("DNSName") or "").strip().rstrip(".")
                        if False:
                            peer_gateway_dns = pdns
                            break
                serve_https = False
                serve_http = False
                if state == "Running":
                    try:
                        sout = subprocess.run(
                            [str(TAILSCALE_EXE), "serve", "status", "--json"],
                            capture_output=True,
                            text=True,
                            timeout=1.5,
                            creationflags=creationflags,
                        )
                        raw_serve = (sout.stdout or "").strip()
                        if sout.returncode == 0 and raw_serve and raw_serve != "{}":
                            try:
                                sdata = json.loads(raw_serve)
                            except Exception:
                                sdata = {}
                            if isinstance(sdata, dict):
                                web_cfg = sdata.get("Web") or {}
                                tcp_cfg = sdata.get("TCP") or {}
                                if isinstance(web_cfg, dict):
                                    for k in web_cfg.keys():
                                        ks = str(k)
                                        if ks.endswith(":443") or ks == "443":
                                            serve_https = True
                                        elif ks.endswith(":80") or ks == "80":
                                            serve_http = True
                                if isinstance(tcp_cfg, dict):
                                    for k, v in tcp_cfg.items():
                                        ks = str(k)
                                        if ks == "443" or (isinstance(v, dict) and v.get("HTTPS")):
                                            serve_https = True
                                        elif ks == "80":
                                            serve_http = True
                            if not serve_https and (":443" in raw_serve or "https://" in raw_serve.lower()):
                                serve_https = True
                    except Exception:
                        pass
                    res = {
                        "ok": True,
                        "self_ip": ipv4,
                        "dns_name": dns_name,
                        "peer_gateway_dns": peer_gateway_dns,
                        "https_ready": bool(cert_domains),
                        "serve_https": serve_https,
                        "serve_http": serve_http,
                        "peers_online": online_peers,
                        "detail": f"{ipv4 or '已连接'} · {online_peers} 台设备在线",
                    }
                else:
                    res = {
                        "ok": False,
                        "self_ip": ipv4,
                        "dns_name": dns_name,
                        "peer_gateway_dns": peer_gateway_dns,
                        "https_ready": bool(cert_domains),
                        "serve_https": False,
                        "serve_http": False,
                        "peers_online": 0,
                        "detail": f"状态：{state or '未运行'}",
                    }
        except Exception as e:
            res["detail"] = f"检测失败：{e}"
    _tailscale_cache["ts"] = now
    _tailscale_cache["data"] = res
    return res


def _detect_access_urls() -> dict[str, str]:
    port = int(os.environ.get("PCFILEWEB_PORT") or CONFIG.get("port", 8090))
    tailscale_ip = ""
    lan_ip = ""
    if psutil is not None:
        try:
            for _, addrs in psutil.net_if_addrs().items():
                for addr in addrs:
                    if addr.family == socket.AF_INET:
                        ip = addr.address
                        if ip.startswith("127.") or ip.startswith("169.254."):
                            continue
                        parts = ip.split(".")
                        if len(parts) == 4:
                            p0, p1 = int(parts[0]), int(parts[1])
                            if p0 == 100 and 64 <= p1 <= 127 and not tailscale_ip:
                                tailscale_ip = ip
                            elif (p0 == 192 and p1 == 168) or p0 == 10 or (p0 == 172 and 16 <= p1 <= 31):
                                if not lan_ip:
                                    lan_ip = ip
        except Exception:
            pass
    urls: dict[str, str] = {}
    ts = _probe_tailscale_sync(force=False)
    peer_gw = str(ts.get("peer_gateway_dns") or "").strip()
    if peer_gw:
        urls["cloud_gateway"] = f"https://{peer_gw}"
    dns_name = str(ts.get("dns_name") or "").strip()
    if dns_name:
        if ts.get("serve_https"):
            urls["ts_https"] = f"https://{dns_name}"
        elif ts.get("serve_http"):
            urls["ts_http"] = f"http://{dns_name}"
        else:
            urls["ts_domain"] = f"http://{dns_name}:{port}"
    if tailscale_ip:
        urls["tailscale"] = f"http://{tailscale_ip}:{port}"
    if lan_ip:
        urls["lan"] = f"http://{lan_ip}:{port}"
    return urls


@app.get("/api/me")
async def api_me(pcfileweb_session: str | None = Cookie(default=None)) -> dict[str, Any]:
    ts_info = await asyncio.to_thread(_probe_tailscale_sync, False)
    pc_direct_origin = ""
    if ts_info.get("serve_https") and ts_info.get("dns_name"):
        pc_direct_origin = f"https://{ts_info['dns_name']}"
    return {
        "authenticated": _verify_token(pcfileweb_session),
        "site_name": CONFIG.get("site_name") or "PC Mobile Drive",
        "site_icon": CONFIG.get("site_icon") or "🏠",
        "upload_dir": CONFIG.get("upload_dir", str(UPLOAD_DIR)),
        "qq_target_id": int(CONFIG.get("qq_target_id", DEFAULT_QQ_TARGET_ID)),
        "qq_max_file_mb": int(CONFIG.get("qq_max_file_mb", QQ_MAX_FILE_MB)),
        "pc_direct_origin": pc_direct_origin,
    }


@app.get("/api/lan-check")
async def api_lan_check(request: Request) -> JSONResponse:
    # 由前端静默探测：判断当前访问设备与笔记本之间是否已建立同 Wi-Fi 局域网直连或 P2P 直连
    client_ip = _get_real_client_ip(request)
    ts_info = await asyncio.to_thread(_probe_tailscale_sync, False)
    self_ip = str(ts_info.get("self_ip") or "").strip()
    if client_ip in ("127.0.0.1", "::1") or (self_ip and client_ip == self_ip) or _is_rfc1918_ip(client_ip):
        return JSONResponse(
            {"ok": True, "direct": True, "mode": "lan", "label": "同Wi-Fi直连"},
            headers={"Cache-Control": "no-store"},
        )
    peers = await asyncio.to_thread(_get_ts_peers_map_sync, True)
    pinfo = peers.get(client_ip) or {}
    cur_addr = str(pinfo.get("cur_addr") or "").strip()
    if cur_addr:
        # 解析 host:port（兼容 IPv4 与 [IPv6]:port）
        if cur_addr.startswith("["):
            host_part = cur_addr.split("]", 1)[0].lstrip("[")
        else:
            host_part = cur_addr.rsplit(":", 1)[0]
        if _is_rfc1918_ip(host_part):
            return JSONResponse(
                {"ok": True, "direct": True, "mode": "lan", "label": "同Wi-Fi直连"},
                headers={"Cache-Control": "no-store"},
            )
        return JSONResponse(
            {"ok": True, "direct": True, "mode": "p2p", "label": "P2P直连"},
            headers={"Cache-Control": "no-store"},
        )
    return JSONResponse(
        {"ok": True, "direct": False, "mode": "gateway", "label": "云端网关"},
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/upload-ticket")
async def api_upload_ticket(
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    _cleanup_upload_tickets()
    tok = secrets.token_urlsafe(18)
    _upload_tickets[tok] = time.time() + 600
    return {"ok": True, "token": tok, "expires_in": 600}


@app.get("/api/settings-info")
async def api_settings_info(
    request: Request,
    refresh: int = Query(0),
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    _touch_session(pcfileweb_session, request)
    force = bool(refresh)
    now = time.time()
    cached = False
    if not force and _settings_probe_cache["data"] is not None and now - _settings_probe_cache["ts"] < 8.0:
        probes = _settings_probe_cache["data"]
        cached = True
    else:
        astr_parsed = urllib.parse.urlparse(CLOUD_ASTRBOT_WEBUI_URL)
        cache_stats, (llbot_ok, qq_online, llbot_url), cloud_drive, ts_info, astrbot_ok = await asyncio.gather(
            asyncio.to_thread(_get_cache_stats_sync, force),
            _probe_llbot_status(),
            _get_cloud_drive_info(force=force),
            asyncio.to_thread(_probe_tailscale_sync, force),
            asyncio.to_thread(_probe_tcp_sync, astr_parsed.hostname or "", astr_parsed.port or 6185, 0.9),
        )
        probes = {
            "cache": cache_stats,
            "llbot_ok": llbot_ok,
            "qq_online": qq_online,
            "llbot_url": llbot_url,
            "cloud_drive": cloud_drive,
            "ts_info": ts_info,
            "astrbot_ok": astrbot_ok,
        }
        _settings_probe_cache["ts"] = now
        _settings_probe_cache["data"] = probes

    llbot_mode = _get_llbot_mode()
    cloud_drive = probes["cloud_drive"]
    ts_info = probes["ts_info"]
    llbot_ok = probes["llbot_ok"]
    qq_online = bool(probes.get("qq_online"))
    astrbot_ok = probes["astrbot_ok"]
    qq_ok = bool(llbot_ok and qq_online and (llbot_mode == "local" or astrbot_ok))
    if not llbot_ok:
        qq_detail = "云端 3001 未响应" if llbot_mode == "cloud" else "本地 LLBot 未运行"
    elif not qq_online:
        qq_detail = "QQ 已掉线（请到 3080 重新扫码）" if llbot_mode == "cloud" else "本地 QQ 未登录"
    elif llbot_mode == "cloud" and not astrbot_ok:
        qq_detail = "QQ 在线，AstrBot 6185 未响应"
    else:
        qq_detail = f"{'云端' if llbot_mode == 'cloud' else '本地'} QQ 在线"
    return {
        "version": APP_VERSION,
        "started_at": SERVER_START_STR,
        "uptime_seconds": max(0, int(time.time() - SERVER_START_TS)),
        "site_name": CONFIG.get("site_name") or "PC Mobile Drive",
        "site_icon": CONFIG.get("site_icon") or "🏠",
        "upload_dir": CONFIG.get("upload_dir", str(UPLOAD_DIR)),
        "qq_target_id": int(CONFIG.get("qq_target_id", DEFAULT_QQ_TARGET_ID)),
        "qq_max_file_mb": int(CONFIG.get("qq_max_file_mb", QQ_MAX_FILE_MB)),
        "llbot_mode": llbot_mode,
        "llbot_online": bool(llbot_ok and qq_online),
        "llbot_tcp_online": llbot_ok,
        "llbot_url": probes["llbot_url"],
        "tailscale_only": bool(CONFIG.get("tailscale_only", False)),
        "cloud_llbot_webui": CLOUD_LLBOT_WEBUI_URL,
        "cloud_astrbot_webui": CLOUD_ASTRBOT_WEBUI_URL,
        "cloud_drive": cloud_drive,
        "system_status": {
            "laptop": {"ok": True, "label": "笔记本", "detail": f"网盘服务在线 · 已运行 {max(0, int((time.time() - SERVER_START_TS)//60))} 分"},
            "cloud_fs": {
                "ok": bool(cloud_drive.get("online")),
                "label": "云端网盘",
                "detail": f"24h 在线 · 已用 {cloud_drive.get('used_percent', 0)}%" if cloud_drive.get("online") else "cloud-fs (8091) 未响应",
            },
            "qq_bot": {"ok": qq_ok, "label": "QQ 机器人", "detail": qq_detail},
            "tailscale": {"ok": bool(ts_info.get("ok")), "label": "Tailscale", "detail": ts_info.get("detail") or "未连接"},
        },
        "cache": probes["cache"],
        "urls": _detect_access_urls(),
        "sessions_count": len(_sessions),
        "cached": cached,
    }


@app.post("/api/settings/update")
async def api_settings_update(
    req: SettingsUpdateReq,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    if req.site_name is not None:
        name = req.site_name.strip()
        if not name or len(name) > 24:
            raise HTTPException(status_code=400, detail="站点名称需为 1~24 个字")
        CONFIG["site_name"] = name
    if req.site_icon is not None:
        icon = req.site_icon.strip()
        if not icon or len(icon) > 8:
            raise HTTPException(status_code=400, detail="图标不能为空且不超过 8 个字符")
        CONFIG["site_icon"] = icon
    if req.upload_dir is not None:
        if _is_cloud_path(req.upload_dir):
            CONFIG["upload_dir"] = _cloud_uri(_cloud_rel(req.upload_dir))
        else:
            real_up = _resolve_upload_target(req.upload_dir)
            CONFIG["upload_dir"] = str(real_up)
    if req.qq_target_id is not None:
        qq_str = str(req.qq_target_id).strip()
        if not qq_str.isdigit() or not (5 <= len(qq_str) <= 15):
            raise HTTPException(status_code=400, detail="请输入正确的 QQ 号（5~15 位数字）")
        CONFIG["qq_target_id"] = int(qq_str)
    if req.llbot_mode is not None:
        mode = req.llbot_mode.strip().lower()
        if mode not in ("cloud", "local"):
            raise HTTPException(status_code=400, detail="无效的发 QQ 通道模式")
        if CONFIG.get("llbot_ws_url") and _is_remote_llbot(str(CONFIG.get("llbot_ws_url"))):
            CONFIG["cloud_llbot_ws_url"] = CONFIG["llbot_ws_url"]
        CONFIG["llbot_mode"] = mode
        _settings_probe_cache["ts"] = 0.0
        _settings_probe_cache["data"] = None
    if req.tailscale_only is not None:
        CONFIG["tailscale_only"] = bool(req.tailscale_only)
    _save_config()
    asyncio.create_task(_push_standby_config_to_cloud())
    return {
        "ok": True,
        "site_name": CONFIG.get("site_name") or "PC Mobile Drive",
        "site_icon": CONFIG.get("site_icon") or "🏠",
        "upload_dir": CONFIG.get("upload_dir", str(UPLOAD_DIR)),
        "qq_target_id": int(CONFIG.get("qq_target_id", DEFAULT_QQ_TARGET_ID)),
        "llbot_mode": _get_llbot_mode(),
        "tailscale_only": bool(CONFIG.get("tailscale_only", False)),
    }


def _build_standby_config_dict() -> dict[str, Any]:
    return {
        "password_hash": CONFIG.get("password_hash") or "",
        "secret_key": CONFIG.get("secret_key") or "",
        "site_name": CONFIG.get("site_name") or "PC Mobile Drive",
        "site_icon": CONFIG.get("site_icon") or "🏠",
        "qq_target_id": int(CONFIG.get("qq_target_id", DEFAULT_QQ_TARGET_ID)),
        "qq_max_file_mb": int(CONFIG.get("qq_max_file_mb", QQ_MAX_FILE_MB)),
        "llbot_ws_token": str(CONFIG.get("llbot_ws_token") or ""),
    }


async def _push_standby_config_to_cloud() -> None:
    base, tok = _cloud_fs_info()
    if not base or not tok:
        return
    try:
        sess = await _get_http_session()
        async with sess.post(
            f"{base}/api/sync-config",
            json=_build_standby_config_dict(),
            headers={"X-Cloud-Token": tok},
            timeout=aiohttp.ClientTimeout(total=3.0),
        ) as resp:
            await resp.read()
    except Exception:
        pass


@app.get("/api/cloud-sync-bundle")
async def api_cloud_sync_bundle(request: Request) -> Response:
    client_ip = request.client.host if request.client else ""
    if not _is_tailscale_or_local_ip(client_ip):
        raise HTTPException(status_code=403, detail="仅允许 Tailscale 内网或本机访问")
    _, tok = _cloud_fs_info()
    got = (request.headers.get("X-Cloud-Token") or "").strip()
    if not tok or not hmac.compare_digest(got, tok):
        raise HTTPException(status_code=401, detail="Unauthorized")
    standby_py = BASE_DIR / "cloud_fs_standby.py"
    if not standby_py.is_file():
        raise HTTPException(status_code=404, detail="cloud_fs_standby.py 不存在")
    icon_path = await asyncio.to_thread(_ensure_apple_touch_icon)
    cfg_bytes = json.dumps(_build_standby_config_dict(), ensure_ascii=False, indent=2).encode("utf-8")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=6) as tf:
        files_to_pack = [
            ("cloud_fs.py", standby_py.read_text(encoding="utf-8").replace("\r\n", "\n").encode("utf-8")),
            ("web_standby/index.html", INDEX_HTML_PATH.read_bytes()),
            ("web_standby/custom_icon.png", icon_path.read_bytes()),
            ("web_standby/standby_config.json", cfg_bytes),
        ]
        for arcname, raw in files_to_pack:
            ti = tarfile.TarInfo(name=arcname)
            ti.size = len(raw)
            ti.mode = 0o644
            tf.addfile(ti, io.BytesIO(raw))
    return Response(content=buf.getvalue(), media_type="application/gzip", headers={"Cache-Control": "no-store"})


@app.get("/api/qrcode")
async def api_qrcode(
    text: str = Query(..., min_length=1, max_length=512),
    pcfileweb_session: str | None = Cookie(default=None),
) -> Response:
    _require_auth(pcfileweb_session)
    qr = qrcode.QRCode(border=2, box_size=8, error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(text)
    qr.make(fit=True)
    img = qr.make_image(image_factory=qrcode.image.svg.SvgPathImage)
    buf = io.BytesIO()
    img.save(buf)
    return Response(
        content=buf.getvalue(),
        media_type="image/svg+xml",
        headers={"Cache-Control": "private, max-age=3600"},
    )


@app.get("/api/sessions")
async def api_sessions(
    request: Request,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    cur_sid = _touch_session(pcfileweb_session, request)
    now = int(time.time())
    expired = [k for k, v in _sessions.items() if int(v.get("exp") or 0) <= now]
    for k in expired:
        _sessions.pop(k, None)
    if expired:
        _save_sessions(force=True)
    items = []
    for sid, v in _sessions.items():
        items.append({
            "sid": sid,
            "device": v.get("device") or "未知设备",
            "ip": v.get("ip") or "未知",
            "login_at": int(v.get("login_at") or 0),
            "last_seen": int(v.get("last_seen") or 0),
            "is_current": sid == cur_sid,
        })
    items.sort(key=lambda x: (not x["is_current"], -x["last_seen"]))
    return {"items": items, "total": len(items)}


@app.post("/api/sessions/revoke")
async def api_sessions_revoke(
    req: SessionRevokeReq,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    cur_sid = _extract_sid(pcfileweb_session)
    removed = 0
    if req.others:
        for sid in list(_sessions.keys()):
            if sid != cur_sid:
                _sessions.pop(sid, None)
                _revoked_sids.add(sid)
                removed += 1
    elif req.sid:
        if req.sid == cur_sid:
            raise HTTPException(status_code=400, detail="当前设备请使用「退出登录」")
        if req.sid in _sessions:
            _sessions.pop(req.sid, None)
            _revoked_sids.add(req.sid)
            removed = 1
    _save_sessions(force=True)
    return {"ok": True, "removed": removed, "total": len(_sessions)}


@app.post("/api/cache/clear")
async def api_cache_clear(pcfileweb_session: str | None = Cookie(default=None)) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    res = await asyncio.to_thread(_clear_cache_sync)
    return {"ok": True, **res}


@app.post("/api/login")
async def api_login(req: LoginReq, request: Request, response: Response) -> dict[str, Any]:
    client_ip = _get_real_client_ip(request)
    now = time.time()
    recent = [t for t in _login_failures.get(client_ip, []) if now - t < LOGIN_WINDOW_SECONDS]
    if len(recent) >= MAX_LOGIN_FAILS:
        wait_sec = max(1, int(LOGIN_WINDOW_SECONDS - (now - min(recent))))
        wm, ws = divmod(wait_sec, 60)
        wait_txt = f"{wm} 分 {ws} 秒" if wm > 0 else f"{ws} 秒"
        raise HTTPException(status_code=429, detail=f"密码错误次数过多，已暂时锁定，请 {wait_txt} 后再试")

    if not _verify_password(req.password, CONFIG["password_hash"]):
        recent.append(now)
        _login_failures[client_ip] = recent
        left = max(0, MAX_LOGIN_FAILS - len(recent))
        if left > 0:
            raise HTTPException(status_code=401, detail=f"密码错误，还可尝试 {left} 次")
        raise HTTPException(
            status_code=429,
            detail=f"密码错误次数过多，已暂时锁定 {max(1, LOGIN_WINDOW_SECONDS // 60)} 分钟，请稍后再试",
        )

    _login_failures.pop(client_ip, None)
    ua = request.headers.get("user-agent", "")
    token = _make_token(CONFIG["secret_key"], client_ip=client_ip, ua=ua)
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=_is_https_request(request),
        samesite="lax",
    )
    return {"ok": True}


@app.post("/api/logout")
async def api_logout(response: Response, pcfileweb_session: str | None = Cookie(default=None)) -> dict[str, Any]:
    sid = _extract_sid(pcfileweb_session)
    if sid:
        _sessions.pop(sid, None)
        _revoked_sids.add(sid)
        _save_sessions(force=True)
    response.delete_cookie(COOKIE_NAME)
    return {"ok": True}


@app.post("/api/change-password")
async def api_change_password(
    req: ChangePwdReq,
    request: Request,
    response: Response,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    if not _verify_password(req.old_password, CONFIG["password_hash"]):
        raise HTTPException(status_code=400, detail="当前密码不正确")
    if len(req.new_password.strip()) < 4:
        raise HTTPException(status_code=400, detail="新密码至少 4 位")

    CONFIG["password_hash"] = _hash_password(req.new_password.strip())
    CONFIG["secret_key"] = secrets.token_hex(32)
    _save_config()

    _sessions.clear()
    _revoked_sids.clear()
    asyncio.create_task(_push_standby_config_to_cloud())

    hint_file = BASE_DIR / "initial_password.txt"
    if hint_file.exists():
        try:
            hint_file.unlink()
        except OSError:
            pass

    client_ip = request.client.host if request.client else "unknown"
    ua = request.headers.get("user-agent", "")
    token = _make_token(CONFIG["secret_key"], client_ip=client_ip, ua=ua)
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
    )
    return {
        "ok": True,
        "cloud_sync_hint": True,
        "astrbot_url": CLOUD_ASTRBOT_WEBUI_URL,
    }


@app.get("/api/home")
async def api_home(pcfileweb_session: str | None = Cookie(default=None)) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    shortcuts = _get_unified_shortcuts()
    cloud_drive = await _get_cloud_drive_info()
    return {
        "quick_dirs": shortcuts,
        "favorites": shortcuts,
        "drives": _get_drives(),
        "cloud_drive": cloud_drive,
        "upload_dir": CONFIG.get("upload_dir", str(UPLOAD_DIR)),
        "activity_count": len(_activity_log),
        "activity_ids": [str(x.get("id") or "") for x in _activity_log if x.get("id")],
        "activity_timestamps": [int(x.get("ts") or 0) for x in _activity_log],
    }


@app.post("/api/favorites/toggle")
async def api_favorites_toggle(
    req: FavoriteToggleReq,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    is_file = False
    fsize = 0
    if _is_cloud_path(req.path):
        rel = _cloud_rel(req.path)
        real_str = _cloud_uri(rel)
        default_label = rel.split("/")[-1] if rel else "云端空间"
        if Path(default_label).suffix:
            is_file = True
    else:
        real = _resolve_existing_path(req.path)
        if not (real.is_dir() or real.is_file()):
            raise HTTPException(status_code=400, detail="目标不存在或不支持收藏")
        real_str = str(real)
        default_label = real.name or real_str
        is_file = real.is_file()
        if is_file:
            try:
                fsize = int(real.stat().st_size)
            except OSError:
                fsize = 0
    real_norm = os.path.normcase(real_str)
    shortcuts = _get_unified_shortcuts()
    existed = any(os.path.normcase(f["path"]) == real_norm for f in shortcuts)
    if existed:
        shortcuts = [f for f in shortcuts if os.path.normcase(f["path"]) != real_norm]
        favorited = False
    else:
        label = req.name.strip() or default_label
        entry: dict[str, Any] = {"name": label, "path": real_str}
        if is_file:
            ext = Path(default_label).suffix.lower()
            entry.update({"is_file": True, "ext": ext, "kind": _classify_ext(ext), "size": fsize})
        shortcuts.insert(0, entry)
        shortcuts = shortcuts[:20]
        favorited = True
    CONFIG["quick_dirs"] = shortcuts
    CONFIG["favorites"] = []
    _save_config()
    return {"ok": True, "favorited": favorited, "favorites": shortcuts, "quick_dirs": shortcuts}


@app.post("/api/shortcuts/update")
async def api_shortcuts_update(
    req: ShortcutUpdateReq,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    action = (req.action or "").strip().lower()
    shortcuts = _get_unified_shortcuts()

    if action == "reset":
        shortcuts = [dict(d) for d in DEFAULT_QUICK_DIRS if Path(d["path"]).exists()]
    elif action == "add":
        real = _resolve_existing_path(req.path)
        if not (real.is_dir() or real.is_file()):
            raise HTTPException(status_code=400, detail="只能添加文件或文件夹到快捷入口")
        real_str = str(real)
        real_norm = os.path.normcase(real_str)
        shortcuts = [f for f in shortcuts if os.path.normcase(f["path"]) != real_norm]
        label = req.name.strip() or real.name or real_str
        entry: dict[str, Any] = {"name": label, "path": real_str}
        if real.is_file():
            ext = real.suffix.lower()
            entry.update({"is_file": True, "ext": ext, "kind": _classify_ext(ext), "size": int(real.stat().st_size)})
        shortcuts.insert(0, entry)
        shortcuts = shortcuts[:20]
    else:
        target_norm = os.path.normcase((req.path or "").strip())
        idx = next((i for i, f in enumerate(shortcuts) if os.path.normcase(f["path"]) == target_norm), -1)
        if idx < 0:
            raise HTTPException(status_code=404, detail="快捷入口中未找到该目录")
        if action == "remove":
            shortcuts.pop(idx)
        elif action == "move_up" and idx > 0:
            shortcuts[idx - 1], shortcuts[idx] = shortcuts[idx], shortcuts[idx - 1]
        elif action == "move_down" and idx < len(shortcuts) - 1:
            shortcuts[idx + 1], shortcuts[idx] = shortcuts[idx], shortcuts[idx + 1]
        elif action == "pin_top" and idx > 0:
            item = shortcuts.pop(idx)
            shortcuts.insert(0, item)
        elif action not in ("move_up", "move_down", "pin_top"):
            raise HTTPException(status_code=400, detail=f"不支持的操作: {action}")

    CONFIG["quick_dirs"] = shortcuts
    CONFIG["favorites"] = []
    _save_config()
    return {"ok": True, "quick_dirs": shortcuts, "favorites": shortcuts}


@app.get("/api/pc-status")
async def api_pc_status(pcfileweb_session: str | None = Cookie(default=None)) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    now = time.time()
    if _status_cache["data"] is not None and now - _status_cache["ts"] < 2.5:
        return _status_cache["data"]

    res: dict[str, Any] = {"ok": True, "time": datetime.now().strftime("%H:%M")}
    if psutil is not None:
        try:
            res["cpu"] = round(psutil.cpu_percent(interval=None), 1)
            mem = psutil.virtual_memory()
            res["mem_percent"] = round(mem.percent, 1)
            res["mem_avail_gb"] = round(mem.available / (1024**3), 1)
            res["mem_total_gb"] = round(mem.total / (1024**3), 1)
            res["uptime_seconds"] = max(0, int(now - psutil.boot_time()))
            batt = psutil.sensors_battery()
            if batt is not None:
                res["battery_percent"] = int(round(batt.percent))
                res["power_plugged"] = bool(batt.power_plugged)
            nio = psutil.net_io_counters()
            if nio is not None:
                mono = time.monotonic()
                if _net_prev and mono > _net_prev["ts"]:
                    dt = mono - _net_prev["ts"]
                    down_kbps = max(0.0, (nio.bytes_recv - _net_prev["recv"]) / dt / 1024.0)
                    up_kbps = max(0.0, (nio.bytes_sent - _net_prev["sent"]) / dt / 1024.0)
                    res["net_down_kbps"] = round(down_kbps, 1)
                    res["net_up_kbps"] = round(up_kbps, 1)
                else:
                    res["net_down_kbps"] = 0.0
                    res["net_up_kbps"] = 0.0
                _net_prev["ts"] = mono
                _net_prev["recv"] = nio.bytes_recv
                _net_prev["sent"] = nio.bytes_sent
        except Exception:
            pass
    _status_cache["ts"] = now
    _status_cache["data"] = res
    return res


@app.get("/api/global-search")
async def api_global_search(
    q: str = Query(...),
    scope: str = Query("quick"),
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    if not q.strip():
        raise HTTPException(status_code=400, detail="搜索关键词不能为空")
    if _is_cloud_path(scope):
        return await _cloud_json("GET", "/api/search", params={"path": _cloud_rel(scope), "q": q.strip()}, timeout=20)
    return await asyncio.to_thread(_global_search_sync, q, scope)


@app.get("/api/large-files")
async def api_large_files(
    path: str = Query(...),
    min_mb: int = Query(50, ge=5, le=2048),
    limit: int = Query(30, ge=5, le=60),
    refresh: int = Query(0),
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    real = _resolve_existing_path(path)
    if not real.is_dir():
        raise HTTPException(status_code=400, detail="扫描目标必须是文件夹或磁盘根目录")
    cache_key = f"{os.path.normcase(str(real))}|{min_mb}|{limit}"
    now = time.time()
    cached = _large_scan_cache.get(cache_key)
    if not refresh and cached and now - cached["ts"] < 60:
        return {**cached["data"], "cached": True}

    data = await asyncio.to_thread(_scan_large_files_sync, real, min_mb, limit)
    _large_scan_cache[cache_key] = {"ts": now, "data": data}
    _record_activity(
        "scan",
        f"扫描 {str(real).rstrip(os.sep)} 大文件",
        f"检出 {len(data['items'])} 个大文件（耗时 {data['elapsed_ms']}ms）",
        path=str(real),
        size=data["total_items_size"],
        extra={
            "scanned_files": data["scanned_files"],
            "elapsed_ms": data["elapsed_ms"],
            "min_mb": data["min_mb"],
            "truncated": data["truncated"],
            "top_folders": data["top_folders"][:5],
            "files": [{"name": x["name"], "path": x["path"], "parent": x["parent"], "size": x["size"]} for x in data["items"][:10]],
        },
    )
    return {**data, "cached": False}


@app.get("/api/activity")
async def api_activity(pcfileweb_session: str | None = Cookie(default=None)) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    return {"items": _activity_log, "total": len(_activity_log)}


@app.post("/api/activity/clear")
async def api_activity_clear(pcfileweb_session: str | None = Cookie(default=None)) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    _activity_log.clear()
    try:
        ACTIVITY_LOG_PATH.write_text("[]", encoding="utf-8")
    except Exception:
        pass
    return {"ok": True}


@app.get("/api/list")
async def api_list(
    path: str = Query(...),
    sort: str = Query("name"),
    order: str = Query("asc"),
    show_hidden: bool = Query(False),
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    if _is_cloud_path(path):
        return await _cloud_json(
            "GET",
            "/api/list",
            params={"path": _cloud_rel(path), "sort": sort, "order": order, "show_hidden": "true" if show_hidden else "false"},
        )
    real = _resolve_existing_path(path)
    return await asyncio.to_thread(_list_directory_sync, real, sort, order, show_hidden)


@app.get("/api/search")
async def api_search(
    path: str = Query(...),
    q: str = Query(...),
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    if _is_cloud_path(path):
        return await _cloud_json("GET", "/api/search", params={"path": _cloud_rel(path), "q": q.strip()}, timeout=20)
    real = _resolve_existing_path(path)
    if not real.is_dir():
        raise HTTPException(status_code=400, detail="搜索起点必须是文件夹")
    items = await asyncio.to_thread(_search_directory_sync, real, q)
    return {"path": str(real), "query": q, "items": items, "total": len(items)}


@app.get("/api/thumb")
async def api_thumb(
    path: str = Query(...),
    w: int = Query(240, ge=80, le=2048),
    v: str = Query(""),
    pcfileweb_session: str | None = Cookie(default=None),
) -> Response:
    _require_auth(pcfileweb_session)
    v_clean = (v or "").strip()[:64]
    cc = "private, max-age=604800, immutable" if v_clean else "private, max-age=86400"
    if _is_cloud_path(path):
        rel = _cloud_rel(path)
        ext = Path(rel).suffix.lower()
        if ext not in THUMBNAILABLE_EXTS:
            raise HTTPException(status_code=400, detail="不支持生成缩略图")
        cached_file: Path | None = None
        if v_clean:
            THUMB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            ckey = hashlib.sha1(f"cth|{rel}|{w}|{v_clean}".encode("utf-8")).hexdigest()
            cached_file = THUMB_CACHE_DIR / f"cth_{ckey}.webp"
            if cached_file.is_file() and cached_file.stat().st_size > 0:
                return FileResponse(path=str(cached_file), media_type="image/webp", headers={"Cache-Control": cc})
        base, tok = _cloud_fs_info()
        async with _thumb_semaphore:
            try:
                sess = await _get_http_session()
                params = {"path": rel, "w": str(w)}
                if v_clean:
                    params["v"] = v_clean
                async with sess.get(
                    f"{base}/api/thumb",
                    params=params,
                    headers={"X-Cloud-Token": tok} if tok else {},
                    timeout=aiohttp.ClientTimeout(total=25),
                ) as resp:
                    if resp.status >= 400:
                        raise HTTPException(status_code=resp.status, detail="拉取云端缩略图失败")
                    raw_t = await resp.read()
                    ctype = resp.headers.get("Content-Type") or "image/webp"
                if cached_file is not None and "webp" in ctype.lower() and 0 < len(raw_t) < 2 * 1024 * 1024:
                    try:
                        tmp_p = THUMB_CACHE_DIR / f"{cached_file.stem}_{secrets.token_hex(4)}.tmp"
                        tmp_p.write_bytes(raw_t)
                        tmp_p.replace(cached_file)
                        _prune_thumb_cache()
                    except Exception:
                        pass
                return Response(content=raw_t, media_type=ctype, headers={"Cache-Control": cc})
            except HTTPException:
                raise
            except Exception as e:
                raise HTTPException(status_code=500, detail=f"生成云端缩略图失败: {e}")

    real = _resolve_existing_path(path)
    if not real.is_file():
        raise HTTPException(status_code=400, detail="目标不是文件")
    ext = real.suffix.lower()
    if ext == ".svg":
        return FileResponse(path=str(real), media_type="image/svg+xml", headers={"Cache-Control": cc})
    if ext in VIDEO_EXTS:
        async with _thumb_semaphore:
            try:
                thumb_path = await asyncio.to_thread(_build_video_thumbnail_sync, real, w)
            except Exception as e:
                raise HTTPException(status_code=404, detail=f"无法生成视频封面: {e}")
        return FileResponse(
            path=str(thumb_path),
            media_type="image/jpeg",
            headers={"Cache-Control": cc},
        )
    if ext not in THUMBNAILABLE_EXTS:
        raise HTTPException(status_code=400, detail="不支持生成缩略图")

    async with _thumb_semaphore:
        try:
            thumb_path = await asyncio.to_thread(_build_thumbnail_sync, real, w)
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"生成缩略图失败: {e}")
    return FileResponse(
        path=str(thumb_path),
        media_type="image/jpeg",
        headers={"Cache-Control": cc},
    )


@app.get("/api/image-meta")
async def api_image_meta(
    path: str = Query(...),
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    if _is_cloud_path(path):
        rel = _cloud_rel(path)
        fname = rel.split("/")[-1]
        base_meta: dict[str, Any] = {"name": fname, "width": 0, "height": 0, "format": Path(rel).suffix.lstrip(".").upper() or "IMG"}
        try:
            base, tok = _cloud_fs_info()
            headers = {"Range": "bytes=0-262143"}
            if tok:
                headers["X-Cloud-Token"] = tok
            sess = await _get_http_session()
            async with sess.get(
                f"{base}/api/raw",
                params={"path": rel},
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=8),
            ) as resp:
                if resp.status in (200, 206):
                    raw_head = await resp.read()
                    cr = resp.headers.get("Content-Range") or ""
                    if "/" in cr:
                        try:
                            base_meta["size"] = int(cr.rsplit("/", 1)[1])
                        except Exception:
                            pass
                    elif resp.headers.get("Content-Length"):
                        base_meta["size"] = int(resp.headers["Content-Length"])

                    def _parse_head(b: bytes) -> dict[str, Any]:
                        with Image.open(io.BytesIO(b)) as im:
                            d = {"width": im.size[0], "height": im.size[1]}
                            if im.format:
                                d["format"] = im.format
                            d.update(_extract_exif_meta(im))
                            return d

                    base_meta.update(await asyncio.to_thread(_parse_head, raw_head))
        except Exception:
            pass
        return base_meta
    real = _resolve_existing_path(path)
    if not real.is_file():
        raise HTTPException(status_code=400, detail="目标不是文件")
    try:
        return await asyncio.to_thread(_get_image_meta_sync, real)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"读取图片信息失败: {e}")


def _xlsx_col_to_index(cell_ref: str) -> int:
    idx = 0
    for ch in cell_ref:
        if "A" <= ch <= "Z":
            idx = idx * 26 + (ord(ch) - 64)
        elif "a" <= ch <= "z":
            idx = idx * 26 + (ord(ch) - 96)
        else:
            break
    return max(0, idx - 1)


def _parse_xlsx_bytes(raw: bytes, max_sheets: int = 12, max_rows: int = 300, max_cols: int = 40) -> list[dict[str, Any]]:
    ns_main = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    ns_rel_attr = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
    sheets_out: list[dict[str, Any]] = []
    with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
        names_set = set(zf.namelist())
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names_set:
            try:
                ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in ss_root.findall(f"{ns_main}si"):
                    parts = [t.text or "" for t in si.iter(f"{ns_main}t")]
                    shared_strings.append("".join(parts))
            except Exception:
                pass

        # Resolve sheet titles and zip entry paths
        sheet_specs: list[tuple[str, str]] = []
        rels_map: dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in names_set:
            try:
                rroot = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
                for rel in rroot:
                    rid = rel.attrib.get("Id") or ""
                    tgt = (rel.attrib.get("Target") or "").lstrip("/")
                    if rid and tgt:
                        rels_map[rid] = tgt if tgt.startswith("xl/") else f"xl/{tgt}"
            except Exception:
                pass
        if "xl/workbook.xml" in names_set:
            try:
                wroot = ET.fromstring(zf.read("xl/workbook.xml"))
                for sh in wroot.iter(f"{ns_main}sheet"):
                    sname = sh.attrib.get("name") or f"Sheet{len(sheet_specs) + 1}"
                    rid = sh.attrib.get(ns_rel_attr) or ""
                    target = rels_map.get(rid, "")
                    if target in names_set:
                        sheet_specs.append((sname, target))
            except Exception:
                pass
        if not sheet_specs:
            ws_files = sorted(n for n in names_set if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
            sheet_specs = [(f"Sheet{i + 1}", wf) for i, wf in enumerate(ws_files)]

        for sname, ws_path in sheet_specs[:max_sheets]:
            try:
                ws_root = ET.fromstring(zf.read(ws_path))
            except Exception:
                continue
            rows: list[list[str]] = []
            total_rows = 0
            for row_el in ws_root.iter(f"{ns_main}row"):
                total_rows += 1
                if len(rows) >= max_rows:
                    continue
                cur_row: list[str] = []
                next_col = 0
                for c_el in row_el.findall(f"{ns_main}c"):
                    ref = c_el.attrib.get("r") or ""
                    col_idx = _xlsx_col_to_index(ref) if ref else next_col
                    next_col = col_idx + 1
                    if col_idx >= max_cols:
                        continue
                    ctype = c_el.attrib.get("t") or ""
                    val = ""
                    if ctype == "s":
                        v_el = c_el.find(f"{ns_main}v")
                        if v_el is not None and v_el.text is not None:
                            try:
                                val = shared_strings[int(v_el.text.strip())]
                            except Exception:
                                val = v_el.text.strip()
                    elif ctype == "inlineStr":
                        is_el = c_el.find(f"{ns_main}is")
                        if is_el is not None:
                            val = "".join(t.text or "" for t in is_el.iter(f"{ns_main}t"))
                    elif ctype == "b":
                        v_el = c_el.find(f"{ns_main}v")
                        val = "TRUE" if (v_el is not None and (v_el.text or "").strip() == "1") else "FALSE"
                    else:
                        v_el = c_el.find(f"{ns_main}v")
                        if v_el is not None and v_el.text is not None:
                            val = v_el.text
                    while len(cur_row) <= col_idx:
                        cur_row.append("")
                    cur_row[col_idx] = val
                if any(cell.strip() != "" for cell in cur_row):
                    rows.append(cur_row)
            max_w = max((len(r) for r in rows), default=0)
            norm_rows = [r + [""] * (max_w - len(r)) for r in rows]
            sheets_out.append({
                "name": sname,
                "rows": norm_rows,
                "total_rows": total_rows,
                "truncated": total_rows > max_rows,
            })
    return sheets_out


@app.get("/api/preview-xlsx")
async def api_preview_xlsx(
    path: str = Query(...),
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    max_xlsx_bytes = 20 * 1024 * 1024
    if _is_cloud_path(path):
        rel = _cloud_rel(path)
        fname = rel.split("/")[-1] or "sheet.xlsx"
        if not fname.lower().endswith(".xlsx"):
            raise HTTPException(status_code=400, detail="仅支持 .xlsx 表格在线预览")
        base, tok = _cloud_fs_info()
        headers = {"X-Cloud-Token": tok} if tok else {}
        sess = await _get_http_session()
        try:
            async with sess.get(
                f"{base}/api/raw",
                params={"path": rel},
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=20),
            ) as resp:
                if resp.status >= 400:
                    raise HTTPException(status_code=resp.status, detail="读取云端 Excel 文件失败")
                raw = await resp.read()
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=503, detail=f"连接云端读取 Excel 失败：{e}")
        if len(raw) > max_xlsx_bytes:
            raise HTTPException(status_code=413, detail="Excel 文件超过 20MB，请点击下载查看")
    else:
        real = _resolve_existing_path(path)
        if not real.is_file() or real.suffix.lower() != ".xlsx":
            raise HTTPException(status_code=400, detail="仅支持 .xlsx 表格在线预览")
        if real.stat().st_size > max_xlsx_bytes:
            raise HTTPException(status_code=413, detail="Excel 文件超过 20MB，请点击下载查看")
        fname = real.name
        raw = await asyncio.to_thread(real.read_bytes)

    try:
        sheets = await asyncio.to_thread(_parse_xlsx_bytes, raw)
    except zipfile.BadZipFile:
        raise HTTPException(status_code=400, detail="该文件不是有效的 .xlsx 格式（旧版 .xls 请下载查看）")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"解析 Excel 失败：{e}")
    return {"ok": True, "name": fname, "sheets": sheets}


@app.get("/api/preview-text")
async def api_preview_text(
    path: str = Query(...),
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    if _is_cloud_path(path):
        return await _cloud_json("GET", "/api/preview-text", params={"path": _cloud_rel(path)})
    real = _resolve_existing_path(path)
    if not real.is_file():
        raise HTTPException(status_code=400, detail="目标不是文件")

    ext = real.suffix.lower()
    if ext == ".docx":
        try:
            text = await asyncio.to_thread(_extract_docx_text, real, 30000)
            return {"name": real.name, "content": text or "（此 DOCX 未提取到纯文本内容，可点击下载查看原文件）"}
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"解析 DOCX 失败: {e}")

    if ext not in TEXT_EXTS:
        raise HTTPException(status_code=400, detail="不支持文本预览的文件类型")

    max_bytes = 512 * 1024
    raw = real.read_bytes()[:max_bytes]
    truncated = real.stat().st_size > max_bytes
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("gbk", errors="replace")
    if truncated:
        text += "\n\n...（文件超过 512KB，仅展示前 512KB，完整内容请点击下载）"
    return {"name": real.name, "content": text}


class DlTicketBody(BaseModel):
    path: str = ""
    zip_token: str = ""
    zip_path: str = ""
    zip_member: str = ""
    inline: bool = False


def _cleanup_dl_tickets() -> None:
    now = time.time()
    expired = [k for k, v in _dl_tickets.items() if now > v.get("expires", 0)]
    for k in expired:
        _dl_tickets.pop(k, None)


def _verify_dl_ticket(ticket: str | None, scope: str) -> bool:
    if not ticket:
        return False
    _cleanup_dl_tickets()
    info = _dl_tickets.get(ticket)
    if not info or time.time() > info.get("expires", 0):
        return False
    return info.get("scope") == scope


@app.post("/api/dl-ticket")
async def api_dl_ticket(
    body: DlTicketBody,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    _cleanup_dl_tickets()
    tok = secrets.token_urlsafe(18)
    ttl = 600
    if body.zip_token:
        z = body.zip_token.strip()
        zinfo = _zip_tokens.get(z)
        if not zinfo:
            raise HTTPException(status_code=404, detail="打包链接已过期")
        raw_url = f"/api/download-zip/{urllib.parse.quote(z)}?dt={tok}"
        zpath = Path(zinfo["path"])
        fsize = zpath.stat().st_size if zpath.exists() else 0
        _dl_tickets[tok] = {
            "scope": f"zip:{z}",
            "filename": zinfo.get("filename") or "打包下载.zip",
            "size": fsize,
            "raw_url": raw_url,
            "inline_url": "",
            "is_image": False,
            "expires": time.time() + ttl,
        }
        return {"ok": True, "url": f"/dl/{tok}", "raw_url": raw_url, "token": tok}
    if body.zip_path and body.zip_member:
        zp = body.zip_path.strip()
        zm = body.zip_member
        real = _resolve_existing_path(zp)
        if not real.is_file() or real.suffix.lower() != ".zip":
            raise HTTPException(status_code=400, detail="目标不是有效的 .zip 压缩包")
        with zipfile.ZipFile(real, "r") as zf:
            try:
                zinfo = zf.getinfo(zm)
            except KeyError:
                raise HTTPException(status_code=404, detail="压缩包内未找到该文件")
            if zinfo.is_dir():
                raise HTTPException(status_code=400, detail="不能直接下载文件夹条目")
            fsize = int(zinfo.file_size or 0)
            if fsize > MAX_ZIP_SINGLE_READ_BYTES:
                raise HTTPException(status_code=413, detail="单个内部文件超过 100MB，请先一键解压到电脑后再下载")
            disp = _decode_zip_filename(zinfo)
            fname = disp.rstrip("/").rsplit("/", 1)[-1] or "file.bin"
        ext = Path(fname).suffix.lower()
        is_image = ext in {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".heic", ".svg"}
        q_path = urllib.parse.quote(zp)
        q_mem = urllib.parse.quote(zm)
        raw_url = f"/api/zip-entry?path={q_path}&member={q_mem}&download=1&dt={tok}"
        inline_url = f"/api/zip-entry?path={q_path}&member={q_mem}&download=0&dt={tok}"
        _dl_tickets[tok] = {
            "scope": f"zipentry:{zp}::{zm}",
            "filename": fname,
            "size": fsize,
            "raw_url": raw_url,
            "inline_url": inline_url,
            "is_image": is_image,
            "expires": time.time() + ttl,
        }
        return {
            "ok": True,
            "url": f"/dl/{tok}",
            "raw_url": inline_url if body.inline else raw_url,
            "token": tok,
        }
    p = (body.path or "").strip()
    if not p:
        raise HTTPException(status_code=400, detail="缺少文件路径")
    fsize = 0
    if _is_cloud_path(p):
        fname = _cloud_rel(p).split("/")[-1] or "file"
    else:
        real = _resolve_existing_path(p)
        if not real.is_file():
            raise HTTPException(status_code=400, detail="目标不是文件")
        fname = real.name
        fsize = real.stat().st_size
    ext = Path(fname).suffix.lower()
    is_image = ext in {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".heic", ".svg"}
    raw_url = f"/api/raw?path={urllib.parse.quote(p)}&download=1&dt={tok}"
    inline_url = f"/api/raw?path={urllib.parse.quote(p)}&download=0&dt={tok}"
    _dl_tickets[tok] = {
        "scope": f"raw:{p}",
        "filename": fname,
        "size": fsize,
        "raw_url": raw_url,
        "inline_url": inline_url,
        "is_image": is_image,
        "expires": time.time() + ttl,
    }
    return {
        "ok": True,
        "url": f"/dl/{tok}",
        "raw_url": inline_url if body.inline else raw_url,
        "token": tok,
    }


def _fmt_bytes_py(num: int) -> str:
    n = float(num or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024.0 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024.0
    return f"{num} B"


@app.get("/dl/{token}", response_class=HTMLResponse)
async def api_dl_landing(token: str, go: int = Query(0)) -> HTMLResponse:
    import html as _html

    _cleanup_dl_tickets()
    info = _dl_tickets.get(token)
    if not info or time.time() > info.get("expires", 0):
        return HTMLResponse(
            "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'/>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'/>"
            "<title>链接已过期</title>"
            "<style>body{font-family:-apple-system,sans-serif;display:flex;align-items:center;"
            "justify-content:center;min-height:100vh;margin:0;background:#f2f3f7;color:#111;padding:20px;}"
            ".card{background:#fff;padding:24px;border-radius:16px;max-width:360px;width:100%;text-align:center;"
            "box-shadow:0 4px 20px rgba(0,0,0,.08);}</style></head><body><div class='card'>"
            "<div style='font-size:38px;margin-bottom:8px;'>⌛</div>"
            "<h3 style='margin:0 0 8px;'>下载链接已过期</h3>"
            "<p style='font-size:13px;color:#666;margin:0;'>请返回「PC Mobile Drive」重新点击下载即可（链接有效期 10 分钟）。</p>"
            "</div></body></html>",
            status_code=410,
        )

    fname = _html.escape(info.get("filename") or "文件")
    size_txt = _fmt_bytes_py(int(info.get("size") or 0)) if info.get("size") else "云端文件"
    raw_url = info["raw_url"]
    inline_url = info.get("inline_url") or raw_url
    is_image = bool(info.get("is_image"))
    ext = Path(info.get("filename") or "").suffix.lower()
    ico = "🖼️" if is_image else ("🎬" if ext in {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm"} else ("📦" if ext == ".zip" else "📄"))
    img_block = (
        f"<div style='margin:14px 0;text-align:center;'>"
        f"<img src='{_html.escape(inline_url)}' alt='{fname}' "
        f"style='max-width:100%;max-height:52vh;border-radius:12px;object-fit:contain;background:#00000010;-webkit-touch-callout:default;' />"
        f"<div style='font-size:12px;color:#007aff;font-weight:600;margin-top:6px;'>👆 长按上方原图 → 点「存储到“照片”」</div>"
        f"</div>"
        if is_image
        else ""
    )
    page_html = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover" />
  <title>下载 {fname}</title>
  <style>
    :root {{ color-scheme: light dark; --bg:#f2f3f7; --card:#fff; --text:#111; --sub:#666; --accent:#007aff; --soft:rgba(0,122,255,.12); }}
    @media (prefers-color-scheme: dark) {{ :root {{ --bg:#000; --card:#1c1c1e; --text:#f5f5f7; --sub:#98989f; --accent:#0a84ff; --soft:rgba(10,132,255,.22); }} }}
    * {{ box-sizing:border-box; }}
    body {{ margin:0; min-height:100dvh; display:flex; align-items:center; justify-content:center; padding:20px; background:var(--bg); color:var(--text); font-family:-apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif; }}
    .card {{ width:100%; max-width:400px; background:var(--card); border-radius:20px; padding:22px 18px; box-shadow:0 8px 28px rgba(0,0,0,.1); }}
    .head {{ display:flex; align-items:center; gap:12px; margin-bottom:14px; }}
    .ico {{ font-size:34px; flex-shrink:0; }}
    .name {{ font-size:16px; font-weight:700; word-break:break-all; line-height:1.35; }}
    .meta {{ font-size:12.5px; color:var(--sub); margin-top:3px; }}
    .btn {{ display:block; width:100%; padding:13px 14px; border-radius:13px; text-align:center; text-decoration:none; font-size:15px; font-weight:700; border:none; cursor:pointer; margin-top:10px; }}
    .btn.primary {{ background:var(--accent); color:#fff; }}
    .btn.soft {{ background:var(--soft); color:var(--accent); }}
    .tip {{ margin-top:14px; padding:11px 12px; border-radius:12px; background:var(--soft); font-size:12.5px; line-height:1.6; }}
    .hidden {{ display:none !important; }}
  </style>
</head>
<body>
  <div class="card">
    <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:14px;">
      <button id="backBtn" type="button" style="border:none;background:var(--soft);color:var(--accent);padding:6px 12px;border-radius:999px;font-size:13px;font-weight:700;cursor:pointer;">← 返回网盘</button>
      <span style="font-size:12px;color:var(--sub);">PC Mobile Drive · 下载</span>
    </div>
    <div class="head">
      <div class="ico">{ico}</div>
      <div style="min-width:0;flex:1;">
        <div class="name">{fname}</div>
        <div class="meta">{size_txt} · 10 分钟内免登录有效</div>
      </div>
    </div>
    {img_block}
    <a id="openRealSafariBtn" class="btn primary hidden" href="#">🧭 用 Safari 打开并下载（推荐）</a>
    <a id="directDlBtn" class="btn primary" href="{_html.escape(raw_url)}">⬇️ 立即下载文件</a>
    <button id="copyBtn" class="btn soft" type="button">📋 复制下载直链</button>
    <div class="tip">
      <strong>💡 苹果手机下载提示：</strong><br/>
      • 请直接点上方蓝色<strong>「🧭 用 Safari 打开并下载」</strong>，会自动跳到 Safari 浏览器并弹出下载。<br/>
      • 下载完成后文件在 iPhone 自带的 <strong>「文件」App → 下载项</strong> 中（视频在「文件」里点分享 → <strong>存储视频</strong> 即可进相册）。
    </div>
  </div>
  <script>
    (function() {{
      document.getElementById("backBtn").addEventListener("click", function() {{
        if (window.history.length > 1) window.history.back();
        else window.location.href = "/";
      }});
      var rawUrl = {_json_for_script(raw_url)};
      var autoGo = {1 if (go == 1 and not is_image) else 0};
      var isHttps = location.protocol === "https:";
      var openBtn = document.getElementById("openRealSafariBtn");
      var dlBtn = document.getElementById("directDlBtn");
      if (isHttps && !autoGo) {{
        openBtn.href = "x-safari-https://" + location.host + location.pathname + "?go=1";
        openBtn.classList.remove("hidden");
        dlBtn.className = "btn soft";
      }}
      if (autoGo) {{
        setTimeout(function() {{ window.location.href = rawUrl; }}, 260);
      }}
      document.getElementById("copyBtn").addEventListener("click", function() {{
        var full = location.origin + rawUrl;
        if (navigator.clipboard && navigator.clipboard.writeText) {{
          navigator.clipboard.writeText(full).then(function() {{
            document.getElementById("copyBtn").textContent = "✅ 已复制，可粘贴到 Safari 下载";
          }}).catch(function() {{ prompt("长按复制下载链接：", full); }});
        }} else {{
          prompt("长按复制下载链接：", full);
        }}
      }});
    }})();
  </script>
</body>
</html>"""
    return HTMLResponse(page_html, headers={"Cache-Control": "no-store"})


@app.get("/api/raw")
async def api_raw(
    request: Request,
    path: str = Query(...),
    download: int = Query(0),
    dt: str | None = Query(default=None),
    pcfileweb_session: str | None = Cookie(default=None),
):
    if not _verify_dl_ticket(dt, f"raw:{path}"):
        _require_auth(pcfileweb_session)
    if _is_cloud_path(path):
        rel = _cloud_rel(path)
        fname = rel.split("/")[-1] or "file"
        base, tok = _cloud_fs_info()
        up_headers = {"X-Cloud-Token": tok} if tok else {}
        if request.headers.get("range"):
            up_headers["Range"] = request.headers["range"]
        sess = await _get_http_session()
        try:
            resp = await sess.get(
                f"{base}/api/raw",
                params={"path": rel},
                headers=up_headers,
                timeout=aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=120),
            )
        except Exception:
            raise HTTPException(status_code=503, detail="连接云端空间下载文件失败")
        if resp.status >= 400:
            txt = await resp.text()
            resp.release()
            raise HTTPException(status_code=resp.status, detail=txt[:200] or "云端文件读取失败")

        media_type = resp.headers.get("Content-Type") or mimetypes.guess_type(fname)[0] or "application/octet-stream"
        is_danger, force_attach = _is_dangerous_inline(fname, media_type)
        out_headers = {
            "Content-Disposition": _content_disposition(fname, as_attachment=(bool(download) or force_attach)),
            "Cache-Control": "private, max-age=60",
            "Accept-Ranges": "bytes",
            "X-Content-Type-Options": "nosniff",
        }
        if is_danger:
            out_headers["Content-Security-Policy"] = "sandbox; default-src 'none'; style-src 'unsafe-inline'"
        if resp.headers.get("Content-Length"):
            out_headers["Content-Length"] = resp.headers["Content-Length"]
        if resp.headers.get("Content-Range"):
            out_headers["Content-Range"] = resp.headers["Content-Range"]

        rng = (request.headers.get("range") or "").strip().lower()
        if download and (not rng or rng.startswith("bytes=0-")):
            parent_rel = "/".join(rel.split("/")[:-1])
            parent_uri = f"cloud://{parent_rel}" if parent_rel else "cloud://"
            try:
                fsize = int(resp.headers.get("Content-Length") or 0)
            except Exception:
                fsize = 0
            _record_activity(
                "download",
                f"下载云端文件：{fname}",
                detail=parent_uri,
                path=parent_uri,
                size=fsize,
                extra={"file_path": path},
            )

        async def _stream_cloud():
            try:
                async for chunk in resp.content.iter_chunked(256 * 1024):
                    yield chunk
            finally:
                resp.release()

        return StreamingResponse(_stream_cloud(), status_code=resp.status, media_type=media_type, headers=out_headers)

    real = _resolve_existing_path(path)
    if not real.is_file():
        raise HTTPException(status_code=400, detail="目标不是文件")

    media_type, _ = mimetypes.guess_type(str(real))
    if not media_type:
        media_type = "application/octet-stream"
    is_danger, force_attach = _is_dangerous_inline(real.name, media_type)

    headers = {
        "Content-Disposition": _content_disposition(real.name, as_attachment=(bool(download) or force_attach)),
        "Cache-Control": "private, max-age=60",
        "X-Content-Type-Options": "nosniff",
    }
    if is_danger:
        headers["Content-Security-Policy"] = "sandbox; default-src 'none'; style-src 'unsafe-inline'"
    rng = (request.headers.get("range") or "").strip().lower()
    if download and (not rng or rng.startswith("bytes=0-")):
        try:
            fsize = real.stat().st_size
        except Exception:
            fsize = 0
        _record_activity(
            "download",
            f"下载文件：{real.name}",
            detail=str(real.parent),
            path=str(real.parent),
            size=fsize,
            extra={"file_path": str(real)},
        )
    return FileResponse(path=str(real), media_type=media_type, headers=headers)


@app.get("/api/llbot-fetch/{token}")
async def api_llbot_fetch(token: str, request: Request) -> FileResponse:
    client_ip = request.client.host if request.client else ""
    if not _is_tailscale_or_local_ip(client_ip):
        raise HTTPException(status_code=403, detail="仅允许 Tailscale 内网或本机访问")
    _cleanup_llbot_fetch_tokens()
    info = _llbot_fetch_tokens.get(token)
    if not info or time.time() > info["expires"]:
        raise HTTPException(status_code=404, detail="一次性文件链接已失效")
    real = Path(info["path"])
    if not real.is_file():
        raise HTTPException(status_code=404, detail="目标文件不存在")
    media_type, _ = mimetypes.guess_type(str(real))
    if not media_type:
        media_type = "application/octet-stream"
    headers = {
        "Content-Disposition": _content_disposition(real.name, as_attachment=True),
        "Cache-Control": "no-store",
    }
    return FileResponse(path=str(real), media_type=media_type, headers=headers)


@app.post("/api/send-to-qq")
async def api_send_to_qq(
    req: SendQQReq,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    target_qq = int(CONFIG.get("qq_target_id", DEFAULT_QQ_TARGET_ID))
    if _is_cloud_path(req.path):
        fname, parent_uri = await _send_cloud_file_via_llbot(req.path, target_qq)
        _record_activity(
            "qq",
            f"云端秒发 QQ：{fname}",
            f"QQ {target_qq}",
            path=parent_uri,
            size=0,
            extra={"target_qq": target_qq, "file_path": req.path, "files": [{"name": fname, "path": req.path, "parent": parent_uri, "size": 0}]},
        )
        return {"ok": True, "name": fname, "size": 0, "target_qq": target_qq}

    real = _resolve_existing_path(req.path)
    if not real.is_file():
        raise HTTPException(status_code=400, detail="只能发送文件，不能发送文件夹")

    size = real.stat().st_size
    if size == 0:
        raise HTTPException(status_code=400, detail="空文件（0B）无法通过 QQ 发送")
    max_mb = int(CONFIG.get("qq_max_file_mb", QQ_MAX_FILE_MB))
    if size > max_mb * 1024 * 1024:
        raise HTTPException(
            status_code=400,
            detail=f"文件超过 QQ 推送上限（{max_mb}MB），建议改用「下载」按钮",
        )

    target_qq = int(CONFIG.get("qq_target_id", DEFAULT_QQ_TARGET_ID))
    await _send_file_via_llbot(real, target_qq)
    _record_activity(
        "qq",
        f"发送到 QQ：{real.name}",
        f"QQ {target_qq}",
        path=str(real.parent),
        size=size,
        extra={
            "target_qq": target_qq,
            "file_path": str(real),
            "files": [{"name": real.name, "path": str(real), "parent": str(real.parent), "size": size}],
        },
    )
    return {"ok": True, "name": real.name, "size": size, "target_qq": target_qq}


@app.post("/api/batch-send-qq")
async def api_batch_send_qq(
    req: BatchPathsReq,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    if not req.paths:
        raise HTTPException(status_code=400, detail="未选择任何文件")
    if len(req.paths) > MAX_BATCH_QQ_FILES:
        raise HTTPException(status_code=400, detail=f"单次批量发 QQ 最多支持 {MAX_BATCH_QQ_FILES} 个文件（更多请用打包下载）")

    max_mb = int(CONFIG.get("qq_max_file_mb", QQ_MAX_FILE_MB))
    max_bytes = max_mb * 1024 * 1024
    target_qq = int(CONFIG.get("qq_target_id", DEFAULT_QQ_TARGET_ID))

    sent: list[str] = []
    sent_items: list[dict[str, Any]] = []
    total_sent_size = 0
    failed: list[str] = []
    for raw_p in req.paths:
        try:
            if _is_cloud_path(raw_p):
                fname, parent_uri = await _send_cloud_file_via_llbot(raw_p, target_qq)
                sent.append(fname)
                sent_items.append({"name": fname, "path": raw_p, "parent": parent_uri, "size": 0})
                await asyncio.sleep(0.35)
                continue
            real = _resolve_existing_path(raw_p)
            if not real.is_file():
                failed.append(f"{Path(raw_p).name}（不是文件）")
                continue
            size = real.stat().st_size
            if size == 0 or size > max_bytes:
                failed.append(f"{real.name}（大小不符限制）")
                continue
            await _send_file_via_llbot(real, target_qq)
            sent.append(real.name)
            total_sent_size += size
            sent_items.append({"name": real.name, "path": str(real), "parent": str(real.parent), "size": size})
            await asyncio.sleep(0.35)
        except Exception as e:
            detail = e.detail if isinstance(e, HTTPException) else str(e)
            failed.append(f"{Path(raw_p).name}（{detail}）")

    if sent:
        _record_activity(
            "qq",
            f"批量发 QQ（{len(sent)} 个文件）",
            "、".join(sent[:3]) + (" 等" if len(sent) > 3 else ""),
            path=str(Path(req.paths[0]).parent) if req.paths else "",
            size=total_sent_size,
            status="warn" if failed else "ok",
            extra={"target_qq": target_qq, "files": sent_items, "failed": failed},
        )
    return {"ok": True, "sent": sent, "failed": failed, "target_qq": target_qq}


@app.post("/api/prepare-zip")
async def api_prepare_zip(
    req: BatchPathsReq,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    _cleanup_expired_zips()

    if not req.paths:
        raise HTTPException(status_code=400, detail="未选择任何文件")
    if len(req.paths) > MAX_ZIP_FILES:
        raise HTTPException(status_code=400, detail=f"单次最多打包 {MAX_ZIP_FILES} 个文件")

    valid_files: list[Path] = []
    total_size = 0
    for raw_p in req.paths:
        real = _resolve_existing_path(raw_p)
        if real.is_file():
            sz = real.stat().st_size
            total_size += sz
            if total_size > MAX_ZIP_TOTAL_BYTES:
                raise HTTPException(status_code=400, detail="所选文件总大小超过 1.5GB 打包上限，请分批打包")
            valid_files.append(real)

    if not valid_files:
        raise HTTPException(status_code=400, detail="所选项目中没有可打包的文件")

    token = secrets.token_urlsafe(16)
    ts = datetime.now().strftime("%m%d_%H%M%S")
    fname = f"电脑文件打包_{len(valid_files)}项_{ts}.zip"
    out_zip = ZIP_TMP_DIR / f"{token}.zip"
    zip_size = await asyncio.to_thread(_build_zip_sync, valid_files, out_zip)
    _zip_tokens[token] = {
        "path": str(out_zip),
        "filename": fname,
        "expires": time.time() + 900,
    }
    _record_activity(
        "zip",
        f"打包下载（{len(valid_files)} 项）",
        fname,
        path=str(valid_files[0].parent),
        size=zip_size,
        extra={
            "zip_name": fname,
            "count": len(valid_files),
            "files": [{"name": fp.name, "path": str(fp), "parent": str(fp.parent), "size": fp.stat().st_size} for fp in valid_files[:20]],
        },
    )
    return {"token": token, "filename": fname, "count": len(valid_files), "size": zip_size}


@app.get("/api/download-zip/{token}")
async def api_download_zip(
    token: str,
    dt: str | None = Query(default=None),
    pcfileweb_session: str | None = Cookie(default=None),
) -> FileResponse:
    if not _verify_dl_ticket(dt, f"zip:{token}"):
        _require_auth(pcfileweb_session)
    info = _zip_tokens.get(token)
    if not info or time.time() > info["expires"]:
        raise HTTPException(status_code=404, detail="打包下载链接已过期，请重新打包")
    zip_path = Path(info["path"])
    if not zip_path.exists():
        raise HTTPException(status_code=404, detail="打包文件不存在")
    headers = {
        "Content-Disposition": _content_disposition(info["filename"], as_attachment=True),
        "Cache-Control": "no-store",
    }
    return FileResponse(path=str(zip_path), media_type="application/zip", headers=headers)


BLOCKED_UPLOAD_ROOTS = {
    "windows",
    "program files",
    "program files (x86)",
    "programdata",
    "$recycle.bin",
    "system volume information",
    "recovery",
}


def _resolve_upload_target(raw_dir: str) -> Path:
    p_str = (raw_dir or "").strip()
    if not p_str:
        default_dir = Path(CONFIG.get("upload_dir", str(UPLOAD_DIR)))
        default_dir.mkdir(parents=True, exist_ok=True)
        return default_dir

    real = _resolve_existing_path(p_str)
    if not real.is_dir():
        raise HTTPException(status_code=400, detail="上传目标必须是已存在的文件夹")

    parts = [pt.lower() for pt in real.parts]
    drive = parts[0] if parts else ""
    if drive.startswith("c:") and len(parts) == 1:
        raise HTTPException(status_code=403, detail="为保护系统安全，禁止直接上传到 C 盘根目录")
    if len(parts) >= 2 and parts[1] in BLOCKED_UPLOAD_ROOTS:
        raise HTTPException(status_code=403, detail="为保护系统安全，禁止上传到系统受保护目录")
    if any(pt in {"$recycle.bin", "system volume information"} for pt in parts):
        raise HTTPException(status_code=403, detail="禁止上传到系统回收站或保护目录")
    try:
        if os.path.commonpath([str(real).lower(), str(BASE_DIR.resolve()).lower()]) == str(BASE_DIR.resolve()).lower():
            raise HTTPException(status_code=403, detail="为保护程序与配置安全，禁止修改网盘程序自身目录")
    except ValueError:
        pass
    return real


# ==================== 文本在线轻编辑 / 新建笔记 / ZIP 在线浏览与安全提取 ====================


class SaveTextReq(BaseModel):
    path: str
    content: str


class NewFileReq(BaseModel):
    parent_dir: str
    name: str
    content: str = ""


class ZipExtractReq(BaseModel):
    path: str
    member: str = ""


MAX_EDIT_TEXT_BYTES = 2 * 1024 * 1024
MAX_ZIP_EXTRACT_FILES = 1000
MAX_ZIP_EXTRACT_BYTES = 1500 * 1024 * 1024
MAX_ZIP_SINGLE_READ_BYTES = 100 * 1024 * 1024


def _decode_zip_filename(info: zipfile.ZipInfo) -> str:
    raw_name = info.filename
    # 若未置 UTF-8 标志位 (0x800)，Windows 压缩工具常以 GBK/CP936 写入中文名
    if not (info.flag_bits & 0x800):
        try:
            return raw_name.encode("cp437").decode("gbk")
        except Exception:
            try:
                return raw_name.encode("cp437").decode("utf-8")
            except Exception:
                return raw_name
    return raw_name


def _safe_zip_rel_parts(display_name: str) -> list[str]:
    norm = (display_name or "").replace("\\", "/").lstrip("/")
    parts = [p for p in norm.split("/") if p and p != "."]
    if not parts or any(p == ".." or ":" in p for p in parts):
        raise HTTPException(status_code=400, detail=f"检测到不安全的压缩包路径：{display_name}")
    return parts


@app.post("/api/save-text")
async def api_save_text(
    req: SaveTextReq,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    if _is_cloud_path(req.path):
        raise HTTPException(status_code=400, detail="暂仅支持在线编辑电脑本地文本/笔记文件")
    real = _ensure_mutable_pc_path(req.path)
    if not real.is_file():
        raise HTTPException(status_code=400, detail="目标不是文件")
    if real.suffix.lower() not in TEXT_EXTS:
        raise HTTPException(status_code=400, detail="该文件类型不支持在线文本编辑")
    raw_bytes = (req.content or "").encode("utf-8")
    if len(raw_bytes) > MAX_EDIT_TEXT_BYTES:
        raise HTTPException(status_code=400, detail="文本内容超过 2MB 上限")
    tmp = real.with_name(f".{real.name}.tmp_{secrets.token_hex(4)}")
    try:
        await asyncio.to_thread(tmp.write_bytes, raw_bytes)
        await asyncio.to_thread(os.replace, str(tmp), str(real))
    except OSError as e:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise HTTPException(status_code=500, detail=f"保存失败：{e}")
    _record_activity(
        "manage",
        f"编辑文档：{real.name}",
        str(real.parent),
        path=str(real.parent),
        size=len(raw_bytes),
        extra={"file_path": str(real)},
    )
    return {"ok": True, "path": str(real), "name": real.name, "size": len(raw_bytes)}


@app.post("/api/new-file")
async def api_new_file(
    req: NewFileReq,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    if _is_cloud_path(req.parent_dir):
        raise HTTPException(status_code=400, detail="暂仅支持在电脑本地目录新建笔记")
    parent = _resolve_upload_target(req.parent_dir)
    name = (req.name or "").strip()
    if not name or name in (".", "..") or len(name) > 100:
        raise HTTPException(status_code=400, detail="请输入有效的文件名（1~100 字）")
    if any(ch in '\\/:*?"<>|' for ch in name) or name.endswith("."):
        raise HTTPException(status_code=400, detail='文件名不能包含 \\ / : * ? " < > | 或以小数点结尾')
    if not Path(name).suffix:
        name = f"{name}.md"
    ext = Path(name).suffix.lower()
    if ext not in TEXT_EXTS:
        raise HTTPException(status_code=400, detail=f"不支持新建 {ext} 类型文件，请使用 .md / .txt / 代码文本后缀")
    target = parent / name
    if target.exists():
        raise HTTPException(status_code=400, detail="该目录已存在同名文件，请换一个名称")
    raw_bytes = (req.content or "").encode("utf-8")
    if len(raw_bytes) > MAX_EDIT_TEXT_BYTES:
        raise HTTPException(status_code=400, detail="初始内容超过 2MB 上限")
    try:
        await asyncio.to_thread(target.write_bytes, raw_bytes)
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"新建文件失败：{e}")
    st = target.stat()
    item = {
        "name": target.name,
        "path": str(target),
        "is_dir": False,
        "size": int(st.st_size),
        "mtime": int(st.st_mtime),
        "ext": ext,
        "kind": _classify_ext(ext),
    }
    _record_activity("manage", f"新建笔记：{target.name}", str(parent), path=str(parent), size=int(st.st_size), extra={"file_path": str(target)})
    return {"ok": True, "item": item}


@app.get("/api/zip-list")
async def api_zip_list(
    path: str = Query(...),
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    if _is_cloud_path(path):
        raise HTTPException(status_code=400, detail="暂仅支持在线浏览电脑本地 .zip 压缩包")
    real = _resolve_existing_path(path)
    if not real.is_file() or real.suffix.lower() != ".zip":
        raise HTTPException(status_code=400, detail="目标不是有效的 .zip 压缩包")

    def _read_zip() -> dict[str, Any]:
        entries: list[dict[str, Any]] = []
        total_uncomp = 0
        file_cnt = 0
        with zipfile.ZipFile(real, "r") as zf:
            infos = zf.infolist()
            for info in infos:
                disp = _decode_zip_filename(info)
                is_dir = info.is_dir() or disp.endswith("/")
                if not is_dir:
                    file_cnt += 1
                    total_uncomp += int(info.file_size or 0)
                if len(entries) < 500 and not is_dir:
                    leaf = disp.rstrip("/").rsplit("/", 1)[-1]
                    ext = Path(leaf).suffix.lower()
                    entries.append({
                        "member": info.filename,
                        "display": disp,
                        "name": leaf,
                        "size": int(info.file_size or 0),
                        "compressed_size": int(info.compress_size or 0),
                        "ext": ext,
                        "kind": _classify_ext(ext),
                    })
        entries.sort(key=lambda x: x["display"].lower())
        return {
            "ok": True,
            "name": real.name,
            "path": str(real),
            "file_count": file_cnt,
            "total_uncompressed": total_uncomp,
            "truncated": file_cnt > 500,
            "entries": entries,
        }

    try:
        return await asyncio.to_thread(_read_zip)
    except zipfile.BadZipFile:
        raise HTTPException(status_code=400, detail="压缩包已损坏或不是标准 ZIP 格式")


@app.get("/api/zip-entry")
async def api_zip_entry(
    path: str = Query(...),
    member: str = Query(...),
    download: int = Query(1),
    dt: str | None = Query(default=None),
    pcfileweb_session: str | None = Cookie(default=None),
) -> Response:
    if not _verify_dl_ticket(dt, f"zipentry:{path}::{member}"):
        _require_auth(pcfileweb_session)
    if _is_cloud_path(path):
        raise HTTPException(status_code=400, detail="暂仅支持电脑本地 .zip 压缩包")
    real = _resolve_existing_path(path)
    if not real.is_file() or real.suffix.lower() != ".zip":
        raise HTTPException(status_code=400, detail="目标不是有效的 .zip 压缩包")

    def _read_member() -> tuple[str, bytes]:
        with zipfile.ZipFile(real, "r") as zf:
            try:
                info = zf.getinfo(member)
            except KeyError:
                raise HTTPException(status_code=404, detail="压缩包内未找到该文件")
            if info.is_dir():
                raise HTTPException(status_code=400, detail="不能直接下载文件夹条目")
            if int(info.file_size or 0) > MAX_ZIP_SINGLE_READ_BYTES:
                raise HTTPException(status_code=413, detail="单个内部文件超过 100MB，请先一键解压到电脑后再下载")
            disp = _decode_zip_filename(info)
            leaf = disp.rstrip("/").rsplit("/", 1)[-1] or "file.bin"
            data = zf.read(info)
            return leaf, data

    leaf, data = await asyncio.to_thread(_read_member)
    media_type, _ = mimetypes.guess_type(leaf)
    if not media_type:
        media_type = "application/octet-stream"
    ext = Path(leaf).suffix.lower()
    is_danger = media_type in {"text/html", "application/xhtml+xml", "image/svg+xml", "text/xml", "application/xml", "text/javascript", "application/javascript"} or ext in {".html", ".htm", ".xhtml", ".svg", ".xml", ".js"}
    force_attach = ext in {".html", ".htm", ".xhtml", ".mhtml", ".js"}
    hdrs = {
        "Content-Disposition": _content_disposition(leaf, as_attachment=(bool(download) or force_attach)),
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    }
    if is_danger:
        hdrs["Content-Security-Policy"] = "sandbox; default-src 'none'; style-src 'unsafe-inline'"
    return Response(content=data, media_type=media_type, headers=hdrs)


@app.get("/api/zip-entry-text")
async def api_zip_entry_text(
    path: str = Query(...),
    member: str = Query(...),
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    real = _resolve_existing_path(path)
    if not real.is_file() or real.suffix.lower() != ".zip":
        raise HTTPException(status_code=400, detail="目标不是有效的 .zip 压缩包")

    def _read_txt() -> dict[str, Any]:
        with zipfile.ZipFile(real, "r") as zf:
            try:
                info = zf.getinfo(member)
            except KeyError:
                raise HTTPException(status_code=404, detail="压缩包内未找到该文件")
            if info.is_dir():
                raise HTTPException(status_code=400, detail="目标不是文件")
            disp = _decode_zip_filename(info)
            leaf = disp.rstrip("/").rsplit("/", 1)[-1] or "file.txt"
            with zf.open(info, "r") as fp:
                raw = fp.read(512 * 1024 + 1)
            truncated = len(raw) > 512 * 1024
            raw = raw[: 512 * 1024]
            try:
                content = raw.decode("utf-8")
            except UnicodeDecodeError:
                content = raw.decode("gbk", errors="replace")
            if truncated:
                content += "\n\n...（文件超过 512KB，仅展示前 512KB）"
            return {"ok": True, "name": leaf, "ext": Path(leaf).suffix.lower(), "content": content}

    return await asyncio.to_thread(_read_txt)


@app.post("/api/zip-extract")
async def api_zip_extract(
    req: ZipExtractReq,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    if _is_cloud_path(req.path):
        raise HTTPException(status_code=400, detail="暂仅支持解压电脑本地 .zip 压缩包")
    real = _resolve_existing_path(req.path)
    if not real.is_file() or real.suffix.lower() != ".zip":
        raise HTTPException(status_code=400, detail="目标不是有效的 .zip 压缩包")
    parent_dir = _resolve_upload_target(str(real.parent))

    def _do_extract() -> dict[str, Any]:
        with zipfile.ZipFile(real, "r") as zf:
            if req.member:
                try:
                    info = zf.getinfo(req.member)
                except KeyError:
                    raise HTTPException(status_code=404, detail="压缩包内未找到该文件")
                if info.is_dir():
                    raise HTTPException(status_code=400, detail="不能单独提取文件夹")
                if int(info.file_size or 0) > MAX_ZIP_EXTRACT_BYTES:
                    raise HTTPException(status_code=413, detail="文件过大，超过安全解压上限")
                disp = _decode_zip_filename(info)
                parts = _safe_zip_rel_parts(disp)
                leaf = "".join("_" if c in '\\/:*?"<>|' else c for c in parts[-1]).strip() or "extracted.bin"
                dest = _unique_pc_dest(parent_dir, leaf)
                with zf.open(info, "r") as src, dest.open("wb") as out:
                    shutil.copyfileobj(src, out, length=512 * 1024)
                return {"ok": True, "mode": "single", "dest_dir": str(parent_dir), "file_path": str(dest), "name": dest.name, "count": 1, "total_bytes": int(dest.stat().st_size)}

            infos = [i for i in zf.infolist() if not (i.is_dir() or _decode_zip_filename(i).endswith("/"))]
            if len(infos) > MAX_ZIP_EXTRACT_FILES:
                raise HTTPException(status_code=400, detail=f"压缩包内文件数超过安全上限（最多 {MAX_ZIP_EXTRACT_FILES} 个）")
            total_declared = sum(int(i.file_size or 0) for i in infos)
            if total_declared > MAX_ZIP_EXTRACT_BYTES:
                raise HTTPException(status_code=400, detail="解压后总大小超过 1.5GB 安全上限")

            base_folder = _unique_pc_dest(parent_dir, real.stem)
            base_folder.mkdir(parents=True, exist_ok=True)
            base_resolved = base_folder.resolve()
            extracted_bytes = 0
            extracted_cnt = 0
            for info in infos:
                disp = _decode_zip_filename(info)
                parts = _safe_zip_rel_parts(disp)
                clean_parts = ["".join("_" if c in ':*?"<>|' else c for c in p).strip() or "_" for p in parts]
                dest = (base_resolved / Path(*clean_parts)).resolve()
                if os.path.commonpath([str(dest), str(base_resolved)]) != str(base_resolved):
                    raise HTTPException(status_code=400, detail="拦截到非法压缩包穿越路径 (Zip Slip)")
                dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, dest.open("wb") as out:
                    while True:
                        chunk = src.read(512 * 1024)
                        if not chunk:
                            break
                        extracted_bytes += len(chunk)
                        if extracted_bytes > MAX_ZIP_EXTRACT_BYTES:
                            raise HTTPException(status_code=400, detail="实际解压体积超过 1.5GB 安全上限，已中止")
                        out.write(chunk)
                extracted_cnt += 1
            return {"ok": True, "mode": "all", "dest_dir": str(base_folder), "name": base_folder.name, "count": extracted_cnt, "total_bytes": extracted_bytes}

    res = await asyncio.to_thread(_do_extract)
    if res["mode"] == "single":
        _record_activity("manage", f"从压缩包提取：{res['name']}", res["dest_dir"], path=res["dest_dir"], size=res["total_bytes"], extra={"file_path": res["file_path"]})
    else:
        _record_activity("manage", f"解压 {real.name} → {res['name']}（{res['count']} 个文件）", res["dest_dir"], path=res["dest_dir"], size=res["total_bytes"])
    return res


@app.post("/api/mkdir")
async def api_mkdir(
    req: MkdirReq,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    if _is_cloud_path(req.parent_dir):
        return await _cloud_json("POST", "/api/mkdir", json_body={"parent_dir": _cloud_rel(req.parent_dir), "name": (req.name or "").strip()})
    parent = _resolve_upload_target(req.parent_dir)
    name = (req.name or "").strip()
    if not name or name in (".", "..") or len(name) > 80:
        raise HTTPException(status_code=400, detail="请输入有效的文件夹名称（1~80 字）")
    if any(ch in '\\/:*?"<>|' for ch in name) or name.endswith("."):
        raise HTTPException(status_code=400, detail='文件夹名不能包含 \\ / : * ? " < > | 或以小数点结尾')

    target = parent / name
    if target.exists():
        if target.is_dir():
            return {"ok": True, "path": str(target), "name": target.name, "existed": True}
        raise HTTPException(status_code=400, detail="该位置已存在同名文件，请换个名称")
    try:
        target.mkdir(parents=False, exist_ok=False)
    except PermissionError:
        raise HTTPException(status_code=403, detail=f"无权在此目录新建文件夹：{parent}")
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"新建文件夹失败：{e}")
    return {"ok": True, "path": str(target), "name": target.name, "existed": False}


# ==================== 文件整理（重命名 / 移动 / 回收站删除 / 电脑↔云端直传） & 共享剪贴板 ====================


class RenameReq(BaseModel):
    path: str
    new_name: str


class MoveReq(BaseModel):
    paths: list[str]
    target_dir: str


class DeleteReq(BaseModel):
    paths: list[str]


class TransferReq(BaseModel):
    paths: list[str]
    target_dir: str = ""


class ClipboardReq(BaseModel):
    text: str


def _ensure_mutable_pc_path(raw_path: str) -> Path:
    real = _resolve_existing_path(raw_path)
    parts = [pt.lower() for pt in real.parts]
    if len(parts) <= 1:
        raise HTTPException(status_code=403, detail="禁止修改或删除磁盘根目录")
    if parts[1] in BLOCKED_UPLOAD_ROOTS:
        raise HTTPException(status_code=403, detail="为保护系统安全，禁止修改系统目录内容")
    if any(pt in {"$recycle.bin", "system volume information"} for pt in parts):
        raise HTTPException(status_code=403, detail="禁止修改系统保护目录")
    try:
        if os.path.commonpath([str(real).lower(), str(BASE_DIR).lower()]) == str(BASE_DIR).lower():
            raise HTTPException(status_code=403, detail="禁止修改或删除网盘程序自身目录")
    except ValueError:
        pass
    return real


def _send_to_recycle_bin_sync(target: Path) -> None:
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", ctypes.c_uint),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_ushort),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    op = SHFILEOPSTRUCTW()
    op.wFunc = 3  # FO_DELETE
    op.pFrom = str(target) + "\0\0"
    op.pTo = None
    # FOF_SILENT=0x04 | FOF_NOCONFIRMATION=0x10 | FOF_ALLOWUNDO=0x40 | FOF_NOERRORUI=0x0400
    op.fFlags = 0x04 | 0x10 | 0x40 | 0x0400
    res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if res != 0 or op.fAnyOperationsAborted:
        raise RuntimeError(f"移入回收站失败（错误码 {res}）")


def _unique_pc_dest(directory: Path, name: str) -> Path:
    stem, suf = Path(name).stem, Path(name).suffix
    dest = directory / name
    c = 1
    while dest.exists():
        dest = directory / f"{stem} ({c}){suf}"
        c += 1
    return dest


_MAX_CLIPBOARD_IMG_BYTES = 20 * 1024 * 1024
_WIN_CLIP_IMG_CACHE: dict[str, Any] = {"seq": -1, "data": b"", "mime": "image/png", "w": 0, "h": 0}
_WIN_CLIP_IMG_LOCK = threading.Lock()
_CLIP_IMG_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}


def _win_clip_seq() -> int:
    try:
        import ctypes
        return int(ctypes.windll.user32.GetClipboardSequenceNumber())
    except Exception:
        return int(time.time() * 1000)


def _win_clipboard_state_sync() -> dict[str, Any]:
    import win32clipboard
    import win32con

    seq = _win_clip_seq()
    txt = ""
    has_img = False
    for _ in range(4):
        try:
            win32clipboard.OpenClipboard()
            try:
                if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                    val = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
                    txt = str(val or "")[:65536]
                if (
                    win32clipboard.IsClipboardFormatAvailable(win32con.CF_DIB)
                    or win32clipboard.IsClipboardFormatAvailable(getattr(win32con, "CF_DIBV5", 17))
                    or win32clipboard.IsClipboardFormatAvailable(win32con.CF_BITMAP)
                ):
                    has_img = True
                elif win32clipboard.IsClipboardFormatAvailable(win32con.CF_HDROP):
                    try:
                        files = win32clipboard.GetClipboardData(win32con.CF_HDROP)
                        if isinstance(files, (tuple, list)) and len(files) == 1:
                            p = Path(str(files[0]))
                            if p.is_file() and p.suffix.lower() in _CLIP_IMG_EXTS:
                                has_img = True
                    except Exception:
                        pass
                break
            finally:
                win32clipboard.CloseClipboard()
        except Exception:
            time.sleep(0.03)

    img_w = img_h = img_size = 0
    if has_img:
        with _WIN_CLIP_IMG_LOCK:
            if _WIN_CLIP_IMG_CACHE["seq"] == seq and _WIN_CLIP_IMG_CACHE["data"]:
                img_w = int(_WIN_CLIP_IMG_CACHE["w"])
                img_h = int(_WIN_CLIP_IMG_CACHE["h"])
                img_size = len(_WIN_CLIP_IMG_CACHE["data"])
    return {
        "ok": True,
        "text": txt,
        "length": len(txt),
        "has_image": has_img,
        "image_seq": seq if has_img else 0,
        "image_w": img_w,
        "image_h": img_h,
        "image_size": img_size,
        "source": "pc",
    }


def _read_win_clipboard_image_sync() -> tuple[bytes, str, int, int, int]:
    from PIL import ImageGrab

    seq = _win_clip_seq()
    with _WIN_CLIP_IMG_LOCK:
        if _WIN_CLIP_IMG_CACHE["seq"] == seq and _WIN_CLIP_IMG_CACHE["data"]:
            return (
                _WIN_CLIP_IMG_CACHE["data"],
                _WIN_CLIP_IMG_CACHE["mime"],
                int(_WIN_CLIP_IMG_CACHE["w"]),
                int(_WIN_CLIP_IMG_CACHE["h"]),
                seq,
            )

    raw_obj = None
    for _ in range(4):
        try:
            raw_obj = ImageGrab.grabclipboard()
            break
        except Exception:
            time.sleep(0.04)

    im = None
    if isinstance(raw_obj, Image.Image):
        im = raw_obj
    elif isinstance(raw_obj, list) and len(raw_obj) == 1:
        fp = Path(str(raw_obj[0]))
        if fp.is_file() and fp.suffix.lower() in _CLIP_IMG_EXTS:
            with Image.open(fp) as loaded:
                im = ImageOps.exif_transpose(loaded).copy()

    if im is None:
        raise FileNotFoundError("电脑剪贴板当前没有图片")

    try:
        if max(im.size) > 2560:
            im.thumbnail((2560, 2560), Image.Resampling.LANCZOS)
        w, h = im.size
        has_alpha = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
        if has_alpha:
            if im.mode != "RGBA":
                im = im.convert("RGBA")
            buf = io.BytesIO()
            im.save(buf, format="PNG", optimize=True)
            data, mime = buf.getvalue(), "image/png"
        else:
            if im.mode != "RGB":
                im = im.convert("RGB")
            png_buf = io.BytesIO()
            im.save(png_buf, format="PNG", optimize=True)
            png_bytes = png_buf.getvalue()
            # Keep lossless PNG for crisp UI screenshots <= 1.6MB; use Q90 JPEG for large photos over 5G
            if len(png_bytes) <= 1600 * 1024:
                data, mime = png_bytes, "image/png"
            else:
                jpg_buf = io.BytesIO()
                im.save(jpg_buf, format="JPEG", quality=90, optimize=True)
                data, mime = jpg_buf.getvalue(), "image/jpeg"
    finally:
        try:
            im.close()
        except Exception:
            pass

    with _WIN_CLIP_IMG_LOCK:
        _WIN_CLIP_IMG_CACHE.update({"seq": seq, "data": data, "mime": mime, "w": w, "h": h})
    return data, mime, w, h, seq


def _write_win_clipboard_image_sync(raw_bytes: bytes) -> dict[str, Any]:
    import win32clipboard
    import win32con

    if not raw_bytes or len(raw_bytes) > _MAX_CLIPBOARD_IMG_BYTES:
        raise ValueError("图片为空或超过 20MB 限制")
    with Image.open(io.BytesIO(raw_bytes)) as src_im:
        im = ImageOps.exif_transpose(src_im)
        if max(im.size) > 4096:
            im.thumbnail((4096, 4096), Image.Resampling.LANCZOS)
        w, h = im.size
        # 1. PNG payload (for PS / Word / Chrome / modern apps supporting transparency)
        png_im = im.convert("RGBA") if (im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)) else im.convert("RGB")
        png_buf = io.BytesIO()
        png_im.save(png_buf, format="PNG")
        png_data = png_buf.getvalue()
        # 2. Universal Win32 CF_DIB (24-bit RGB BMP without 14-byte BITMAPFILEHEADER)
        if png_im.mode == "RGBA":
            rgb = Image.new("RGB", png_im.size, (255, 255, 255))
            rgb.paste(png_im, mask=png_im.split()[-1])
        else:
            rgb = png_im
        bmp_buf = io.BytesIO()
        rgb.save(bmp_buf, format="BMP")
        dib_data = bmp_buf.getvalue()[14:]

        # Preview cache payload (compact <= 2560px)
        prev_im = png_im.copy()
        if max(prev_im.size) > 2560:
            prev_im.thumbnail((2560, 2560), Image.Resampling.LANCZOS)
        pbuf = io.BytesIO()
        if prev_im.mode == "RGBA":
            prev_im.save(pbuf, format="PNG", optimize=True)
            prev_data, prev_mime = pbuf.getvalue(), "image/png"
        else:
            prev_im.save(pbuf, format="JPEG", quality=90, optimize=True)
            prev_data, prev_mime = pbuf.getvalue(), "image/jpeg"

    png_fmt = win32clipboard.RegisterClipboardFormat("PNG")
    written = False
    for _ in range(5):
        try:
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardData(win32con.CF_DIB, dib_data)
                win32clipboard.SetClipboardData(png_fmt, png_data)
                written = True
                break
            finally:
                win32clipboard.CloseClipboard()
        except Exception:
            time.sleep(0.04)
    if not written:
        raise RuntimeError("写入电脑剪贴板失败（剪贴板正被其他程序占用）")

    new_seq = _win_clip_seq()
    with _WIN_CLIP_IMG_LOCK:
        _WIN_CLIP_IMG_CACHE.update({"seq": new_seq, "data": prev_data, "mime": prev_mime, "w": w, "h": h})
    return {"ok": True, "width": w, "height": h, "size": len(png_data), "image_seq": new_seq, "source": "pc"}


def _read_win_clipboard_sync() -> str:
    return str(_win_clipboard_state_sync().get("text") or "")


def _write_win_clipboard_sync(text: str) -> None:
    import win32clipboard
    import win32con

    for _ in range(4):
        try:
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
                return
            finally:
                win32clipboard.CloseClipboard()
        except Exception:
            time.sleep(0.03)
    raise RuntimeError("写入电脑剪贴板失败（剪贴板正被其他程序占用）")


@app.post("/api/rename")
async def api_rename(
    req: RenameReq,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    new_name = (req.new_name or "").strip()
    if not new_name or new_name in (".", "..") or len(new_name) > 160:
        raise HTTPException(status_code=400, detail="请输入有效的新名称")
    if any(ch in '\\/:*?"<>|' for ch in new_name) or new_name.endswith("."):
        raise HTTPException(status_code=400, detail='名称不能包含 \\ / : * ? " < > | 或以小数点结尾')
    if _is_cloud_path(req.path):
        res = await _cloud_json("POST", "/api/rename", json_body={"path": _cloud_rel(req.path), "new_name": new_name})
        parent_rel = "/".join(_cloud_rel(req.path).split("/")[:-1])
        parent_uri = f"cloud://{parent_rel}" if parent_rel else "cloud://"
        _record_activity("manage", f"云端重命名 → {new_name}", parent_uri, path=parent_uri)
        return res
    real = _ensure_mutable_pc_path(req.path)
    target = real.parent / new_name
    if target == real:
        return {"ok": True, "path": str(real), "name": real.name}
    if target.exists() and str(target).lower() != str(real).lower():
        raise HTTPException(status_code=400, detail="同目录下已存在同名文件或文件夹")
    old_name = real.name
    try:
        real.rename(target)
    except OSError as e:
        raise HTTPException(status_code=500, detail=f"重命名失败：{e}")
    _record_activity("manage", f"重命名：{old_name} → {target.name}", str(target.parent), path=str(target.parent), extra={"file_path": str(target)})
    return {"ok": True, "path": str(target), "name": target.name}


@app.post("/api/move")
async def api_move(
    req: MoveReq,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    if not req.paths:
        raise HTTPException(status_code=400, detail="未选择任何文件")
    target_cloud = _is_cloud_path(req.target_dir)
    all_cloud = all(_is_cloud_path(p) for p in req.paths)
    any_cloud = any(_is_cloud_path(p) for p in req.paths)
    if target_cloud and all_cloud:
        res = await _cloud_json(
            "POST",
            "/api/move",
            json_body={"paths": [_cloud_rel(p) for p in req.paths], "target_dir": _cloud_rel(req.target_dir)},
        )
        _record_activity("manage", f"云端移动 {len(res.get('moved') or [])} 项", req.target_dir, path=req.target_dir)
        return res
    if target_cloud or any_cloud:
        raise HTTPException(status_code=400, detail="跨端移动请使用「电脑 ↔ 云端直传」功能")

    dest_dir = _resolve_upload_target(req.target_dir)
    moved: list[dict[str, Any]] = []
    failed: list[str] = []
    for raw_p in req.paths[:50]:
        try:
            src = _ensure_mutable_pc_path(raw_p)
            if src.parent.resolve() == dest_dir.resolve():
                continue
            if src.is_dir():
                try:
                    if os.path.commonpath([str(dest_dir.resolve()).lower(), str(src.resolve()).lower()]) == str(src.resolve()).lower():
                        failed.append(f"{src.name}（不能移入自身子目录）")
                        continue
                except ValueError:
                    pass
            dst = _unique_pc_dest(dest_dir, src.name)
            await asyncio.to_thread(shutil.move, str(src), str(dst))
            moved.append({"name": dst.name, "path": str(dst)})
        except Exception as e:
            failed.append(f"{Path(raw_p).name}（{getattr(e, 'detail', None) or e}）")
    if moved:
        _record_activity(
            "manage",
            f"移动 {len(moved)} 项到「{dest_dir.name or str(dest_dir)}」",
            str(dest_dir),
            path=str(dest_dir),
            status="warn" if failed else "ok",
            extra={"failed": failed} if failed else None,
        )
    return {"ok": True, "moved": moved, "failed": failed, "target_dir": str(dest_dir)}


@app.post("/api/delete")
async def api_delete(
    req: DeleteReq,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    if not req.paths:
        raise HTTPException(status_code=400, detail="未选择任何文件")
    cloud_paths = [p for p in req.paths[:50] if _is_cloud_path(p)]
    pc_paths = [p for p in req.paths[:50] if not _is_cloud_path(p)]
    deleted: list[str] = []
    failed: list[str] = []

    cloud_recycle = False
    cloud_trash_ids: list[str] = []
    if cloud_paths:
        res = await _cloud_json("POST", "/api/delete", json_body={"paths": [_cloud_rel(p) for p in cloud_paths]})
        deleted.extend(res.get("deleted") or [])
        failed.extend(res.get("failed") or [])
        cloud_recycle = bool(res.get("recycle_bin"))
        cloud_trash_ids = list(res.get("trash_ids") or [])
        if any("/摄影画廊/" in f"/{_cloud_rel(p)}/" or _cloud_rel(p).startswith("摄影画廊/") for p in cloud_paths):
            _invalidate_local_gallery_cache()

    last_parent = ""
    for raw_p in pc_paths:
        try:
            src = _ensure_mutable_pc_path(raw_p)
            last_parent = str(src.parent)
            await asyncio.to_thread(_send_to_recycle_bin_sync, src)
            deleted.append(src.name)
        except Exception as e:
            failed.append(f"{Path(raw_p).name}（{getattr(e, 'detail', None) or e}）")

    if deleted:
        where = "回收站" if pc_paths and not cloud_paths else ("云端回收站" if (cloud_paths and not pc_paths and cloud_recycle) else ("云端空间" if cloud_paths and not pc_paths else "回收站/云端"))
        preview = "、".join(deleted[:2]) + (f" 等 {len(deleted)} 项" if len(deleted) > 2 else "")
        _record_activity(
            "manage",
            f"删除（{where}）：{preview}",
            last_parent or "cloud://",
            path=last_parent or "cloud://",
            status="warn" if failed else "ok",
            extra={"failed": failed} if failed else None,
        )
    return {"ok": True, "deleted": deleted, "failed": failed, "recycle_bin": bool(pc_paths) or cloud_recycle, "trash_ids": cloud_trash_ids}


@app.get("/api/cloud/trash")
async def api_cloud_trash_list(pcfileweb_session: str | None = Cookie(default=None)) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    return await _cloud_json("GET", "/api/cloud/trash")


@app.post("/api/cloud/trash/restore")
async def api_cloud_trash_restore(
    request: Request,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    body = await request.json()
    res = await _cloud_json("POST", "/api/cloud/trash/restore", json_body=body if isinstance(body, dict) else {})
    if any(isinstance(x, dict) and x.get("is_gallery") for x in (res.get("restored") or [])):
        _invalidate_local_gallery_cache()
    return res


@app.post("/api/cloud/trash/purge")
async def api_cloud_trash_purge(
    request: Request,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    body = await request.json()
    return await _cloud_json("POST", "/api/cloud/trash/purge", json_body=body if isinstance(body, dict) else {})


@app.post("/api/transfer")
async def api_transfer(
    req: TransferReq,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    if not req.paths:
        raise HTTPException(status_code=400, detail="未选择任何文件")
    base, tok = _cloud_fs_info()
    sess = await _get_http_session()
    transferred: list[dict[str, Any]] = []
    failed: list[str] = []
    total_bytes = 0

    first_cloud = _is_cloud_path(req.paths[0])
    if not first_cloud:
        # 电脑 → 云端网盘（Tailscale 后台流式直传）
        cloud_dir = req.target_dir.strip() if _is_cloud_path(req.target_dir.strip()) else "cloud://"
        rel_dir = _cloud_rel(cloud_dir)
        for raw_p in req.paths[:20]:
            try:
                real = _resolve_existing_path(raw_p)
                if not real.is_file():
                    failed.append(f"{real.name}（仅支持文件直传）")
                    continue
                fsize = real.stat().st_size

                async def _file_gen(fp: Path = real):
                    with fp.open("rb") as f:
                        while True:
                            chunk = await asyncio.to_thread(f.read, 512 * 1024)
                            if not chunk:
                                break
                            yield chunk

                headers = {"Content-Length": str(fsize)}
                if tok:
                    headers["X-Cloud-Token"] = tok
                async with sess.post(
                    f"{base}/api/upload",
                    params={"target_dir": rel_dir, "filename": real.name},
                    headers=headers,
                    data=_file_gen(),
                    timeout=aiohttp.ClientTimeout(total=600),
                ) as resp:
                    res = await resp.json(content_type=None)
                    if resp.status >= 400:
                        raise RuntimeError(res.get("detail") or f"HTTP {resp.status}")
                    transferred.append({"name": res.get("name") or real.name, "path": res.get("path") or "", "size": fsize, "parent": cloud_dir})
                    total_bytes += fsize
            except Exception as e:
                failed.append(f"{Path(raw_p).name}（{e}）")
        if transferred:
            preview = "、".join(x["name"] for x in transferred[:2]) + (f" 等 {len(transferred)} 个" if len(transferred) > 2 else "")
            _record_activity(
                "transfer",
                f"备份到云端网盘：{preview}",
                cloud_dir,
                path=cloud_dir,
                size=total_bytes,
                status="warn" if failed else "ok",
                extra={"files": transferred, "failed": failed},
            )
        return {"ok": True, "direction": "to_cloud", "transferred": transferred, "failed": failed, "target_dir": cloud_dir}

    # 云端网盘 → 电脑（Tailscale 后台流式直传）
    pc_dir_str = req.target_dir.strip() or str(CONFIG.get("upload_dir") or str(UPLOAD_DIR))
    dest_dir = _resolve_upload_target(pc_dir_str)
    for raw_p in req.paths[:20]:
        try:
            rel = _cloud_rel(raw_p)
            fname = rel.split("/")[-1] or "cloud_file"
            headers = {"X-Cloud-Token": tok} if tok else {}
            async with sess.get(
                f"{base}/api/raw",
                params={"path": rel},
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=600),
            ) as resp:
                if resp.status >= 400:
                    raise RuntimeError(f"云端读取失败 ({resp.status})")
                dest = _unique_pc_dest(dest_dir, fname)
                written = 0
                with dest.open("wb") as out:
                    async for chunk in resp.content.iter_chunked(512 * 1024):
                        out.write(chunk)
                        written += len(chunk)
                transferred.append({"name": dest.name, "path": str(dest), "size": written, "parent": str(dest_dir)})
                total_bytes += written
        except Exception as e:
            failed.append(f"{raw_p.split('/')[-1]}（{e}）")
    if transferred:
        preview = "、".join(x["name"] for x in transferred[:2]) + (f" 等 {len(transferred)} 个" if len(transferred) > 2 else "")
        _record_activity(
            "transfer",
            f"从云盘拉回电脑：{preview}",
            str(dest_dir),
            path=str(dest_dir),
            size=total_bytes,
            status="warn" if failed else "ok",
            extra={"files": transferred, "failed": failed},
        )
    return {"ok": True, "direction": "to_pc", "transferred": transferred, "failed": failed, "target_dir": str(dest_dir)}


@app.get("/api/clipboard")
async def api_get_clipboard(pcfileweb_session: str | None = Cookie(default=None)) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    return await asyncio.to_thread(_win_clipboard_state_sync)


@app.post("/api/clipboard")
async def api_set_clipboard(
    req: ClipboardReq,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    txt = req.text or ""
    if len(txt) > 65536:
        raise HTTPException(status_code=400, detail="剪贴板内容最多 64KB")
    await asyncio.to_thread(_write_win_clipboard_sync, txt)
    return {"ok": True, "length": len(txt), "source": "pc"}


@app.get("/api/clipboard/image")
async def api_get_clipboard_image(pcfileweb_session: str | None = Cookie(default=None)) -> Response:
    _require_auth(pcfileweb_session)
    try:
        data, mime, w, h, seq = await asyncio.to_thread(_read_win_clipboard_image_sync)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="电脑剪贴板当前没有图片")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"读取电脑剪贴板图片失败：{e}")
    return Response(
        content=data,
        media_type=mime,
        headers={
            "Cache-Control": "no-store",
            "X-Clip-Width": str(w),
            "X-Clip-Height": str(h),
            "X-Clip-Seq": str(seq),
        },
    )


@app.post("/api/clipboard/image")
async def api_set_clipboard_image(
    request: Request,
    pcfileweb_session: str | None = Cookie(default=None),
) -> dict[str, Any]:
    _require_auth(pcfileweb_session)
    clen = int(request.headers.get("content-length") or "0")
    if clen > _MAX_CLIPBOARD_IMG_BYTES:
        raise HTTPException(status_code=413, detail="图片不能超过 20MB")
    raw = await request.body()
    if not raw or len(raw) > _MAX_CLIPBOARD_IMG_BYTES:
        raise HTTPException(status_code=400, detail="图片为空或超过 20MB 限制")
    try:
        res = await asyncio.to_thread(_write_win_clipboard_image_sync, raw)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"写入电脑剪贴板图片失败：{e}")
    return res


@app.post("/api/upload")
async def api_upload(
    files: list[UploadFile] = File(...),
    target_dir: str = Form(default=""),
    ut: str | None = Query(default=None),
    pcfileweb_session: str | None = Cookie(default=None),
) -> JSONResponse:
    if not _verify_upload_ticket(ut):
        _require_auth(pcfileweb_session)
    effective_dir = target_dir.strip() or str(CONFIG.get("upload_dir") or str(UPLOAD_DIR))
    if _is_cloud_path(effective_dir):
        rel = _cloud_rel(effective_dir)
        base, tok = _cloud_fs_info()
        saved: list[dict[str, Any]] = []
        sess = await _get_http_session()
        for uf in files:
            orig = Path(uf.filename or "upload.bin").name
            uf.file.seek(0, os.SEEK_END)
            fsize = uf.file.tell()
            uf.file.seek(0)

            async def _chunk_gen(upload_f=uf):
                while True:
                    chunk = await upload_f.read(512 * 1024)
                    if not chunk:
                        break
                    yield chunk

            headers = {"Content-Length": str(fsize)}
            if tok:
                headers["X-Cloud-Token"] = tok
            try:
                async with sess.post(
                    f"{base}/api/upload",
                    params={"target_dir": rel, "filename": orig},
                    headers=headers,
                    data=_chunk_gen(),
                    timeout=aiohttp.ClientTimeout(total=600),
                ) as resp:
                    res = await resp.json(content_type=None)
                    if resp.status >= 400:
                        raise HTTPException(status_code=resp.status, detail=res.get("detail") or "上传到云端失败")
                    saved.append({"name": res["name"], "path": res["path"], "size": int(res.get("size") or fsize)})
            except HTTPException:
                raise
            except Exception as e:
                raise HTTPException(status_code=503, detail=f"上传到云端空间失败：{e}")
        _cloud_info_cache["ts"] = 0.0
        cloud_dir = _cloud_uri(rel)
        folder_label = rel.split("/")[-1] if rel else "云端空间"
        if saved:
            total_up = sum(x["size"] for x in saved)
            names_preview = "、".join(x["name"] for x in saved[:2]) + (f" 等 {len(saved)} 个" if len(saved) > 2 else "")
            _record_activity(
                "upload",
                f"上传到「☁️ {folder_label}」：{names_preview}",
                cloud_dir,
                path=cloud_dir,
                size=total_up,
                extra={
                    "count": len(saved),
                    "file_path": saved[0]["path"] if len(saved) == 1 else "",
                    "files": [{"name": x["name"], "path": x["path"], "parent": cloud_dir, "size": x["size"]} for x in saved[:20]],
                },
            )
        return JSONResponse({"ok": True, "saved": saved, "upload_dir": cloud_dir, "folder_name": folder_label})

    upload_root = _resolve_upload_target(target_dir)

    saved: list[dict[str, Any]] = []
    for uf in files:
        orig = Path(uf.filename or "upload.bin").name
        safe = "".join("_" if c in '\\/:*?"<>|' else c for c in orig).strip()
        if not safe or safe in (".", ".."):
            safe = "upload.bin"
        stem = Path(safe).stem
        suffix = Path(safe).suffix
        target = upload_root / safe
        counter = 1
        while target.exists():
            target = upload_root / f"{stem} ({counter}){suffix}"
            counter += 1

        total_bytes = 0
        try:
            with target.open("wb") as out:
                while True:
                    chunk = await uf.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    total_bytes += len(chunk)
        except PermissionError:
            raise HTTPException(status_code=403, detail=f"无权写入该目录：{upload_root}")
        saved.append({"name": target.name, "path": str(target), "size": total_bytes})

    folder_label = upload_root.name or str(upload_root)
    if saved:
        total_up = sum(x["size"] for x in saved)
        names_preview = "、".join(x["name"] for x in saved[:2]) + (f" 等 {len(saved)} 个" if len(saved) > 2 else "")
        _record_activity(
            "upload",
            f"上传到「{folder_label}」：{names_preview}",
            str(upload_root),
            path=str(upload_root),
            size=total_up,
            extra={
                "count": len(saved),
                "file_path": saved[0]["path"] if len(saved) == 1 else "",
                "files": [{"name": x["name"], "path": x["path"], "parent": str(upload_root), "size": x["size"]} for x in saved[:20]],
            },
        )
    return JSONResponse({"ok": True, "saved": saved, "upload_dir": str(upload_root), "folder_name": folder_label})


# ==================== 笔记本远程轻控接口（仅限已登录会话） ====================


class ClipboardSetBody(BaseModel):
    text: str


class ShutdownBody(BaseModel):
    minutes: int = 30
    cancel: bool = False


@app.get("/api/pc/screenshot")
def api_pc_screenshot(
    pcfileweb_session: str | None = Cookie(default=None),
) -> Response:
    _require_auth(pcfileweb_session)
    try:
        from PIL import ImageGrab

        img = ImageGrab.grab()
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        max_w = 1600
        if img.width > max_w:
            ratio = max_w / float(img.width)
            img = img.resize((max_w, max(1, int(img.height * ratio))), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=82, optimize=True)
        return Response(content=buf.getvalue(), media_type="image/jpeg", headers={"Cache-Control": "no-store"})
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"截屏失败（可能处于锁屏或无桌面会话状态）：{e}")


@app.get("/api/pc/clipboard")
def api_pc_get_clipboard(
    pcfileweb_session: str | None = Cookie(default=None),
) -> JSONResponse:
    _require_auth(pcfileweb_session)
    try:
        ps = "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); $c = Get-Clipboard -Raw -ErrorAction SilentlyContinue; if ($null -ne $c) { [Console]::Out.Write($c) }"
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True,
            timeout=6,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        txt = (res.stdout or b"").decode("utf-8", errors="replace")
        return JSONResponse({"ok": True, "text": txt[:16000], "truncated": len(txt) > 16000})
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"读取剪贴板失败：{e}")


@app.post("/api/pc/clipboard")
def api_pc_set_clipboard(
    body: ClipboardSetBody,
    pcfileweb_session: str | None = Cookie(default=None),
) -> JSONResponse:
    _require_auth(pcfileweb_session)
    txt = body.text or ""
    if len(txt) > 32000:
        raise HTTPException(status_code=400, detail="剪贴板内容过长（最多 32000 字）")
    try:
        ps = "[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false); $t = [Console]::In.ReadToEnd(); Set-Clipboard -Value $t"
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            input=txt.encode("utf-8"),
            capture_output=True,
            timeout=6,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode != 0:
            err = (res.stderr or b"").decode("utf-8", errors="replace").strip()
            raise RuntimeError(err or f"exit {res.returncode}")
        return JSONResponse({"ok": True, "length": len(txt)})
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"写入剪贴板失败：{e}")


@app.post("/api/pc/lock")
def api_pc_lock(
    pcfileweb_session: str | None = Cookie(default=None),
) -> JSONResponse:
    _require_auth(pcfileweb_session)
    try:
        import ctypes

        ok = bool(ctypes.windll.user32.LockWorkStation())
        if not ok:
            raise RuntimeError("系统拒绝锁屏请求")
        return JSONResponse({"ok": True, "message": "笔记本已锁定屏幕"})
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"锁屏失败：{e}")


@app.post("/api/pc/shutdown")
def api_pc_shutdown(
    body: ShutdownBody,
    pcfileweb_session: str | None = Cookie(default=None),
) -> JSONResponse:
    _require_auth(pcfileweb_session)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if body.cancel:
        res = subprocess.run(["shutdown", "/a"], capture_output=True, timeout=6, creationflags=flags)
        if res.returncode == 0:
            return JSONResponse({"ok": True, "message": "已取消笔记本的定时关机计划"})
        return JSONResponse({"ok": True, "message": "当前没有正在倒计时的关机计划"})
    mins = int(body.minutes or 0)
    if not (1 <= mins <= 720):
        raise HTTPException(status_code=400, detail="定时关机分钟数必须在 1～720 之间")
    res = subprocess.run(
        ["shutdown", "/s", "/t", str(mins * 60)],
        capture_output=True,
        timeout=6,
        creationflags=flags,
    )
    if res.returncode != 0:
        raise HTTPException(status_code=500, detail="设置定时关机失败（可能已有其他关机计划，请先取消）")
    return JSONResponse({"ok": True, "minutes": mins, "message": f"已设置 {mins} 分钟后自动关机"})


if __name__ == "__main__":
    import uvicorn

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    THUMB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    ZIP_TMP_DIR.mkdir(parents=True, exist_ok=True)
    log_path = BASE_DIR / "server.log"
    if sys.stdout is None or sys.stderr is None:
        log_fp = log_path.open("a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = log_fp
        if sys.stderr is None:
            sys.stderr = log_fp

    host = CONFIG.get("host", "0.0.0.0")
    port = int(os.environ.get("PCFILEWEB_PORT") or CONFIG.get("port", 8090))

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if s.connect_ex(("127.0.0.1", port)) == 0:
            print(f"[PCFileWeb] 端口 {port} 已在运行，跳过重复启动。")
            sys.exit(0)

    print(f"[PCFileWeb] 启动手机可视化文件管理器 v2.0: http://{host}:{port}")
    uvicorn.run(app, host=host, port=port, log_level="info", use_colors=False)
