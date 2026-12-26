import base64
import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import shutil
import socket
import struct
import tempfile
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(os.environ.get("CLOUD_FS_ROOT", "/opt/qqbot/shared/cloud_workspace")).resolve()
WEB_DIR = Path(os.environ.get("CLOUD_WEB_DIR", "/opt/qqbot/web_standby")).resolve()
TOKEN = os.environ.get("CLOUD_FS_TOKEN", "").strip()
PORT = int(os.environ.get("CLOUD_FS_PORT", "8091"))
ZIP_TMP = Path(os.environ.get("CLOUD_ZIP_TMP", "/tmp/pcfileweb_cloud_zips"))

COOKIE_NAME = "pcfileweb_session"
SESSION_TTL_SECONDS = 14 * 24 * 3600
MAX_LOGIN_FAILS = 10
LOGIN_WINDOW_SECONDS = 300
MAX_BATCH_QQ_FILES = 10
MAX_ZIP_FILES = 100
MAX_ZIP_TOTAL_BYTES = 1500 * 1024 * 1024
MAX_JSON_BODY_BYTES = 2 * 1024 * 1024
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


def _json_for_script(val) -> str:
    return (
        json.dumps(val, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


def _is_dangerous_inline(filename: str, media_type: str) -> tuple[bool, bool]:
    mime_base = (media_type or "").split(";", 1)[0].strip().lower()
    ext = Path(filename or "").suffix.lower()
    is_danger = mime_base in DANGEROUS_INLINE_MIMES or ext in FORCE_ATTACHMENT_EXTS or ext in {".svg", ".xml"}
    force_attach = ext in FORCE_ATTACHMENT_EXTS or mime_base in {"text/html", "application/xhtml+xml", "text/javascript", "application/javascript"}
    return is_danger, force_attach


def _is_trusted_proxy_ip(ip_str: str) -> bool:
    import ipaddress as _ipaddr
    s = (ip_str or "").strip()
    if not s:
        return False
    try:
        ip = _ipaddr.ip_address(s)
        if ip.is_loopback:
            return True
        if isinstance(ip, _ipaddr.IPv4Address) and ip in _ipaddr.ip_network("100.64.0.0/10"):
            return True
        return False
    except ValueError:
        return False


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


def _parse_xlsx_path(fpath: Path, max_sheets: int = 12, max_rows: int = 300, max_cols: int = 40) -> list[dict]:
    ns_main = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    ns_rel_attr = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
    sheets_out: list[dict] = []
    with zipfile.ZipFile(fpath, "r") as zf:
        names_set = set(zf.namelist())
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names_set:
            try:
                ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in ss_root.findall(f"{ns_main}si"):
                    shared_strings.append("".join(t.text or "" for t in si.iter(f"{ns_main}t")))
            except Exception:
                pass
        sheet_specs: list[tuple[str, str]] = []
        rels_map: dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in names_set:
            try:
                for rel in ET.fromstring(zf.read("xl/_rels/workbook.xml.rels")):
                    rid = rel.attrib.get("Id") or ""
                    tgt = (rel.attrib.get("Target") or "").lstrip("/")
                    if rid and tgt:
                        rels_map[rid] = tgt if tgt.startswith("xl/") else f"xl/{tgt}"
            except Exception:
                pass
        if "xl/workbook.xml" in names_set:
            try:
                for sh in ET.fromstring(zf.read("xl/workbook.xml")).iter(f"{ns_main}sheet"):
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
            sheets_out.append({
                "name": sname,
                "rows": [r + [""] * (max_w - len(r)) for r in rows],
                "total_rows": total_rows,
                "truncated": total_rows > max_rows,
            })
    return sheets_out

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".svg", ".heic", ".ico", ".avif"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}
AUDIO_EXTS = {".mp3", ".m4a", ".wav", ".ogg", ".flac", ".aac"}
OFFICE_EXTS = {".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx"}
ARCHIVE_EXTS = {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz"}
TEXT_EXTS = {
    ".txt", ".md", ".markdown", ".py", ".json", ".yaml", ".yml", ".csv", ".tsv",
    ".log", ".ini", ".cfg", ".toml", ".xml", ".html", ".htm", ".js", ".ts",
    ".css", ".sql", ".sh", ".bat", ".ps1", ".env", ".gitignore", ".conf",
}

mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("text/markdown", ".md")
mimetypes.add_type("video/mp4", ".mp4")
mimetypes.add_type("video/quicktime", ".mov")
mimetypes.add_type("audio/mp4", ".m4a")

_lock = threading.Lock()
_cfg_cache = {"mtime": -1.0, "data": {}}
_login_failures: dict[str, list[float]] = {}
_zip_tokens: dict[str, dict] = {}
_dl_tickets: dict[str, dict] = {}
_start_ts = time.time()
_start_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
CLIPBOARD_PATH = WEB_DIR / "cloud_clipboard.json"


def _cleanup_dl_tickets() -> None:
    now = time.time()
    with _lock:
        expired = [k for k, v in _dl_tickets.items() if now > v.get("expires", 0)]
        for k in expired:
            _dl_tickets.pop(k, None)


def _verify_dl_ticket(ticket: str, scope: str) -> bool:
    if not ticket:
        return False
    _cleanup_dl_tickets()
    with _lock:
        info = _dl_tickets.get(ticket)
    if not info or time.time() > info.get("expires", 0):
        return False
    return info.get("scope") == scope


def _fmt_bytes(num: int) -> str:
    n = float(num or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024.0 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024.0
    return f"{num} B"


def _render_dl_landing_html(info: dict, go: int) -> bytes:
    import html as _html

    fname = _html.escape(info.get("filename") or "文件")
    size_txt = _fmt_bytes(int(info.get("size") or 0)) if info.get("size") else "云端文件"
    raw_url = info["raw_url"]
    inline_url = info.get("inline_url") or raw_url
    is_image = bool(info.get("is_image"))
    ext = Path(info.get("filename") or "").suffix.lower()
    ico = "🖼️" if is_image else ("🎬" if ext in VIDEO_EXTS else ("📦" if ext == ".zip" else "📄"))
    img_block = (
        f"<div style='margin:14px 0;text-align:center;'>"
        f"<img src='{_html.escape(inline_url)}' alt='{fname}' "
        f"style='max-width:100%;max-height:52vh;border-radius:12px;object-fit:contain;background:#00000010;-webkit-touch-callout:default;' />"
        f"<div style='font-size:12px;color:#007aff;font-weight:600;margin-top:6px;'>👆 长按上方原图 → 点「存储到“照片”」</div>"
        f"</div>"
        if is_image
        else ""
    )
    page = f"""<!doctype html>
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
      <span style="font-size:12px;color:var(--sub);">PC Mobile Drive · 云端下载</span>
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
      • 下载完成后文件在 iPhone 自带的 <strong>「文件」App → 下载项</strong> 中。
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
      var openBtn = document.getElementById("openRealSafariBtn");
      var dlBtn = document.getElementById("directDlBtn");
      if (location.protocol === "https:" && !autoGo) {{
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
    return page.encode("utf-8")


def load_cfg() -> dict:
    cfg_path = WEB_DIR / "standby_config.json"
    with _lock:
        try:
            mt = cfg_path.stat().st_mtime
        except OSError:
            return _cfg_cache["data"]
        if mt != _cfg_cache["mtime"]:
            try:
                data = json.loads(cfg_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    _cfg_cache["data"] = data
                    _cfg_cache["mtime"] = mt
            except Exception:
                pass
        return _cfg_cache["data"]


def _verify_password(password: str, stored: str) -> bool:
    if not stored or not stored.startswith("pbkdf2_sha256$"):
        return False
    try:
        _, salt_hex, _ = stored.split("$", 2)
        salt = bytes.fromhex(salt_hex)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 200_000)
        calc = f"pbkdf2_sha256${salt.hex()}${dk.hex()}"
        return hmac.compare_digest(calc, stored)
    except Exception:
        return False


def _make_cookie_token(secret_key: str) -> str:
    exp = int(time.time()) + SESSION_TTL_SECONDS
    nonce = secrets.token_hex(8)
    payload = f"{exp}.{nonce}"
    sig = hmac.new(secret_key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def _verify_cookie_token(tok: str | None, secret_key: str) -> bool:
    if not tok or not secret_key:
        return False
    parts = tok.split(".")
    if len(parts) != 3:
        return False
    exp_s, nonce, sig = parts
    try:
        if int(exp_s) < int(time.time()):
            return False
    except ValueError:
        return False
    payload = f"{exp_s}.{nonce}"
    expected = hmac.new(secret_key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def _content_disposition(filename: str, as_attachment: bool) -> str:
    kind = "attachment" if as_attachment else "inline"
    ascii_name = re.sub(r'[^\x20-\x7e]+', "_", filename).replace('"', "_") or "file"
    quoted = urllib.parse.quote(filename, safe="")
    return f"{kind}; filename=\"{ascii_name}\"; filename*=UTF-8''{quoted}"


def classify(ext: str) -> str:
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


def norm_rel(raw: str) -> str:
    s = (raw or "").strip()
    if s.lower().startswith("cloud://"):
        s = s[8:]
    s = s.replace("\\", "/").strip("/")
    parts = [p for p in s.split("/") if p and p != "."]
    if any(p == ".." for p in parts):
        raise ValueError("Invalid relative path")
    return "/".join(parts)


def cloud_uri(rel: str) -> str:
    return f"cloud://{rel}" if rel else "cloud://"


def resolve_path(raw: str) -> tuple[Path, str]:
    rel = norm_rel(raw)
    target = (ROOT / rel).resolve() if rel else ROOT
    if os.path.commonpath([str(target), str(ROOT)]) != str(ROOT):
        raise PermissionError("Path outside cloud root")
    return target, rel


def _unique_dest(parent: Path, raw_name: str) -> Path:
    orig = Path(raw_name or "upload.bin").name
    safe = "".join("_" if c in '\\/:*?"<>|' else c for c in orig).strip()
    if not safe or safe in (".", ".."):
        safe = "upload.bin"
    stem, suf = Path(safe).stem, Path(safe).suffix
    dest = parent / safe
    c = 1
    while dest.exists():
        dest = parent / f"{stem} ({c}){suf}"
        c += 1
    return dest


def build_breadcrumbs(rel: str) -> list[dict]:
    crumbs = [{"name": "云端空间", "path": "cloud://"}]
    if not rel:
        return crumbs
    acc = []
    for part in rel.split("/"):
        acc.append(part)
        crumbs.append({"name": part, "path": cloud_uri("/".join(acc))})
    return crumbs


def extract_docx(path: Path, max_chars: int = 30000) -> str:
    parts = []
    total = 0
    with zipfile.ZipFile(path, "r") as zf:
        if "word/document.xml" not in zf.namelist():
            return ""
        root = ET.fromstring(zf.read("word/document.xml"))
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    for p in root.findall(".//w:p", ns):
        line = "".join(t.text for t in p.findall(".//w:t", ns) if t.text).strip()
        if line:
            parts.append(line)
            total += len(line) + 1
            if total >= max_chars:
                break
    return "\n".join(parts)[:max_chars]


def _load_activity() -> list[dict]:
    p = WEB_DIR / "activity.json"
    try:
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data[:40]
    except Exception:
        pass
    return []


def _record_activity(kind: str, title: str, detail: str = "", path: str = "", size: int = 0, status: str = "ok", extra: dict | None = None) -> None:
    WEB_DIR.mkdir(parents=True, exist_ok=True)
    p = WEB_DIR / "activity.json"
    now_dt = datetime.now()
    entry: dict = {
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
        entry["extra"] = extra
    with _lock:
        acts = _load_activity()
        acts.insert(0, entry)
        del acts[40:]
        try:
            p.write_text(json.dumps(acts, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass


def _probe_tcp(host: str, port: int, timeout: float = 0.8) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False


def _read_cloud_status() -> dict:
    up_sec = max(0, int(time.time() - _start_ts))
    cpu_pct = 0.0
    mem_pct = 0.0
    avail_gb = 0.0
    total_gb = 0.0
    try:
        up_p = Path("/proc/uptime")
        if up_p.exists():
            up_sec = int(float(up_p.read_text(encoding="utf-8").split()[0]))
        la_p = Path("/proc/loadavg")
        if la_p.exists():
            load1 = float(la_p.read_text(encoding="utf-8").split()[0])
            ncpu = max(1, os.cpu_count() or 1)
            cpu_pct = round(min(100.0, (load1 / ncpu) * 100.0), 1)
        mi_p = Path("/proc/meminfo")
        if mi_p.exists():
            kv = {}
            for line in mi_p.read_text(encoding="utf-8").splitlines():
                parts = line.split()
                if len(parts) >= 2:
                    kv[parts[0].rstrip(":")] = int(parts[1])
            tot_kb = kv.get("MemTotal", 0)
            av_kb = kv.get("MemAvailable", kv.get("MemFree", 0))
            if tot_kb > 0:
                total_gb = round(tot_kb / (1024 * 1024), 1)
                avail_gb = round(av_kb / (1024 * 1024), 1)
                mem_pct = round(((tot_kb - av_kb) / tot_kb) * 100.0, 1)
    except Exception:
        pass
    return {
        "ok": True,
        "standby_mode": True,
        "time": datetime.now().strftime("%H:%M"),
        "cpu": cpu_pct,
        "mem_percent": mem_pct,
        "mem_avail_gb": avail_gb,
        "mem_total_gb": total_gb,
        "uptime_seconds": up_sec,
        "net_down_kbps": 0.0,
        "net_up_kbps": 0.0,
    }


def _cleanup_expired_zips() -> None:
    now = time.time()
    with _lock:
        for k in [k for k, v in _zip_tokens.items() if now > v["expires"]]:
            info = _zip_tokens.pop(k, None)
            if info:
                try:
                    Path(info["path"]).unlink(missing_ok=True)
                except OSError:
                    pass
    if ZIP_TMP.exists():
        for p in ZIP_TMP.glob("*.zip"):
            try:
                if now - p.stat().st_mtime > 1800:
                    p.unlink(missing_ok=True)
            except OSError:
                pass


# Pure-stdlib RFC 6455 WebSocket client for local LLBot (127.0.0.1:3001)
def _ws_recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("WebSocket closed")
        buf.extend(chunk)
    return bytes(buf)


def _ws_send_text(sock: socket.socket, text: str) -> None:
    data = text.encode("utf-8")
    n = len(data)
    header = bytearray([0x81])
    if n < 126:
        header.append(0x80 | n)
    elif n < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", n))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", n))
    mask = secrets.token_bytes(4)
    header.extend(mask)
    masked = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
    sock.sendall(bytes(header) + masked)


def _ws_recv_frame(sock: socket.socket) -> tuple[int, bytes]:
    b0, b1 = _ws_recv_exact(sock, 2)
    opcode = b0 & 0x0F
    length = b1 & 0x7F
    if length == 126:
        length = struct.unpack("!H", _ws_recv_exact(sock, 2))[0]
    elif length == 127:
        length = struct.unpack("!Q", _ws_recv_exact(sock, 8))[0]
    masked = bool(b1 & 0x80)
    mask_key = _ws_recv_exact(sock, 4) if masked else b""
    payload = _ws_recv_exact(sock, length) if length else b""
    if masked:
        payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
    return opcode, payload


def _ws_call_local_llbot(ws_token: str, payload: dict, timeout: float = 120.0) -> dict:
    echo_id = payload.get("echo")
    key = base64.b64encode(secrets.token_bytes(16)).decode("ascii")
    req_lines = [
        "GET / HTTP/1.1",
        "Host: 127.0.0.1:3001",
        "Upgrade: websocket",
        "Connection: Upgrade",
        f"Sec-WebSocket-Key: {key}",
        "Sec-WebSocket-Version: 13",
    ]
    if ws_token:
        req_lines.append(f"Authorization: Bearer {ws_token}")
    req_raw = ("\r\n".join(req_lines) + "\r\n\r\n").encode("ascii")

    with socket.create_connection(("127.0.0.1", 3001), timeout=8) as sock:
        sock.settimeout(timeout)
        sock.sendall(req_raw)
        resp_buf = bytearray()
        while b"\r\n\r\n" not in resp_buf:
            chunk = sock.recv(4096)
            if not chunk:
                raise ConnectionError("LLBot WS handshake closed")
            resp_buf.extend(chunk)
            if len(resp_buf) > 16384:
                raise RuntimeError("LLBot WS handshake too large")
        head_line = resp_buf.split(b"\r\n", 1)[0].decode("latin1", errors="replace")
        if "101" not in head_line:
            raise RuntimeError(f"LLBot WS 握手失败: {head_line}")
        _ws_send_text(sock, json.dumps(payload, ensure_ascii=False))
        deadline = time.time() + timeout
        while time.time() < deadline:
            op, data = _ws_recv_frame(sock)
            if op == 0x8:
                raise RuntimeError("LLBot WebSocket 连接断开（请检查 Token）")
            if op == 0x9:  # ping -> pong
                sock.sendall(bytes([0x8A, 0x80]) + b"\x00\x00\x00\x00")
                continue
            if op == 0x1:
                obj = json.loads(data.decode("utf-8", errors="replace"))
                if obj.get("echo") == echo_id:
                    return obj
    raise TimeoutError("等待 QQ 上传文件超时")


def _parse_multipart_stream(rfile, content_length: int, boundary: bytes):
    """Streaming multipart/form-data parser using bounded memory (~256KB buffer).
    Yields (field_name, filename_or_None, temp_or_bytes).
    For file parts, writes directly to a temp file path and yields (name, filename, tmp_path).
    For text fields, yields (name, None, decoded_str).
    """
    delim = b"--" + boundary
    end_marker = b"\r\n" + delim
    rem = content_length
    buf = bytearray()

    def fill(need: int = 1) -> None:
        nonlocal rem
        while len(buf) < need and rem > 0:
            chunk = rfile.read(min(262144, rem))
            if not chunk:
                rem = 0
                break
            rem -= len(chunk)
            buf.extend(chunk)

    # Seek to first boundary
    fill(len(delim) + 4)
    idx = buf.find(delim)
    if idx < 0:
        return
    del buf[: idx + len(delim)]

    while True:
        fill(4)
        if buf[:2] == b"--":
            break
        if buf[:2] == b"\r\n":
            del buf[:2]
        # Read part headers until \r\n\r\n
        while b"\r\n\r\n" not in buf and rem > 0:
            fill(len(buf) + 4096)
        h_end = buf.find(b"\r\n\r\n")
        if h_end < 0:
            break
        raw_headers = bytes(buf[:h_end]).decode("utf-8", errors="replace")
        del buf[: h_end + 4]

        disp = ""
        for line in raw_headers.split("\r\n"):
            if line.lower().startswith("content-disposition:"):
                disp = line.split(":", 1)[1].strip()
                break
        m_name = re.search(r'name="([^"]+)"', disp)
        fname = None
        m_fn_star = re.search(r"filename\*\s*=\s*(?:UTF-8|utf-8)''([^;\s]+)", disp)
        m_fn = re.search(r'filename="([^"]*)"', disp)
        if m_fn_star:
            fname = urllib.parse.unquote(m_fn_star.group(1))
        elif m_fn:
            fname = m_fn.group(1)
        field_name = m_name.group(1) if m_name else ""

        keep_tail = len(end_marker) + 2
        if fname is not None:
            fd, tmp_path_s = tempfile.mkstemp(prefix="cfs_up_")
            tmp_path = Path(tmp_path_s)
            try:
                with os.fdopen(fd, "wb") as out:
                    while True:
                        pos = buf.find(end_marker)
                        if pos >= 0:
                            out.write(buf[:pos])
                            del buf[: pos + len(end_marker)]
                            break
                        if rem > 0:
                            if len(buf) > keep_tail:
                                flush_n = len(buf) - keep_tail
                                out.write(buf[:flush_n])
                                del buf[:flush_n]
                            fill(keep_tail + 262144)
                        else:
                            out.write(buf)
                            buf.clear()
                            break
                if fname:
                    yield field_name, fname, tmp_path
                else:
                    tmp_path.unlink(missing_ok=True)
            except Exception:
                tmp_path.unlink(missing_ok=True)
                raise
        else:
            val_buf = bytearray()
            while True:
                pos = buf.find(end_marker)
                if pos >= 0:
                    val_buf.extend(buf[:pos])
                    del buf[: pos + len(end_marker)]
                    break
                if rem > 0:
                    if len(buf) > keep_tail:
                        flush_n = len(buf) - keep_tail
                        val_buf.extend(buf[:flush_n])
                        del buf[:flush_n]
                    fill(keep_tail + 4096)
                else:
                    val_buf.extend(buf)
                    buf.clear()
                    break
            yield field_name, None, val_buf.decode("utf-8", errors="replace")


def _search_dir(target: Path, kw: str) -> list[dict]:
    items = []
    kw_low = kw.strip().lower()
    if not kw_low:
        return items
    for cur, dirs, fnames in os.walk(target):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        cur_rel = os.path.relpath(cur, ROOT).replace("\\", "/")
        cur_rel = "" if cur_rel == "." else cur_rel
        for d in dirs:
            if kw_low in d.lower():
                dp = Path(cur) / d
                drel = f"{cur_rel}/{d}" if cur_rel else d
                items.append({
                    "name": d,
                    "path": cloud_uri(drel),
                    "parent": cloud_uri(cur_rel),
                    "is_dir": True,
                    "size": 0,
                    "mtime": int(dp.stat().st_mtime),
                    "kind": "folder",
                })
        for f in fnames:
            if f.startswith("."):
                continue
            if kw_low in f.lower():
                fp = Path(cur) / f
                st = fp.stat()
                ext = fp.suffix.lower()
                frel = f"{cur_rel}/{f}" if cur_rel else f
                items.append({
                    "name": f,
                    "path": cloud_uri(frel),
                    "parent": cloud_uri(cur_rel),
                    "is_dir": False,
                    "size": int(st.st_size),
                    "mtime": int(st.st_mtime),
                    "ext": ext,
                    "kind": classify(ext),
                })
        if len(items) >= 100:
            break
    return items[:100]


def _cloud_info_obj() -> dict:
    ROOT.mkdir(parents=True, exist_ok=True)
    u = shutil.disk_usage(ROOT)
    pct = round((u.used / u.total) * 100, 1) if u.total else 0.0
    return {
        "ok": True,
        "name": "云端空间 (24h)",
        "path": "cloud://",
        "online": True,
        "free": u.free,
        "used": u.used,
        "total": u.total,
        "used_percent": pct,
    }


class CloudFSHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _token_ok(self) -> bool:
        got = (self.headers.get("X-Cloud-Token") or "").strip()
        return bool(TOKEN) and hmac.compare_digest(got, TOKEN)

    def _cookie_ok(self) -> bool:
        raw = self.headers.get("Cookie") or ""
        if not raw:
            return False
        sc = SimpleCookie()
        try:
            sc.load(raw)
        except Exception:
            return False
        morsel = sc.get(COOKIE_NAME)
        if not morsel:
            return False
        cfg = load_cfg()
        return _verify_cookie_token(morsel.value, str(cfg.get("secret_key") or ""))

    def _is_authed(self) -> bool:
        return self._token_ok() or self._cookie_ok()

    def _real_client_ip(self) -> str:
        peer = self.client_address[0] if self.client_address else "unknown"
        if _is_trusted_proxy_ip(peer):
            xff = (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
            xri = (self.headers.get("X-Real-IP") or "").strip()
            return xri or xff or peer
        return peer

    def _is_https_req(self) -> bool:
        peer = self.client_address[0] if self.client_address else ""
        if _is_trusted_proxy_ip(peer):
            proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
            if proto == "https":
                return True
        return False

    def _send_bytes(self, code: int, body: bytes, content_type: str, extra_headers: dict | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "same-origin")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _send_json(self, code: int, obj: dict, extra_headers: dict | None = None) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send_bytes(code, body, "application/json; charset=utf-8", extra_headers)

    def _read_json_body(self) -> dict:
        clen = int(self.headers.get("Content-Length") or "0")
        if clen <= 0:
            return {}
        if clen > MAX_JSON_BODY_BYTES:
            raise ValueError("Request body too large")
        return json.loads(self.rfile.read(clen).decode("utf-8"))

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path_only = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        qget = lambda k, d="": (qs.get(k) or [d])[0]

        # ---- Public routes ----
        if path_only == "/":
            idx = WEB_DIR / "index.html"
            if not idx.is_file():
                self._send_json(503, {"detail": "待机界面文件尚未同步"})
                return
            st = idx.stat()
            etag = f'W/"{st.st_mtime_ns:x}-{st.st_size:x}"'
            if (self.headers.get("If-None-Match") or "").strip() == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                return
            self._send_bytes(
                200,
                idx.read_bytes(),
                "text/html; charset=utf-8",
                {"ETag": etag, "Cache-Control": "no-cache"},
            )
            return

        if path_only in ("/apple-touch-icon.png", "/apple-touch-icon-precomposed.png", "/favicon.ico"):
            ico = WEB_DIR / "custom_icon.png"
            if not ico.is_file():
                self._send_json(404, {"detail": "icon missing"})
                return
            self._send_bytes(200, ico.read_bytes(), "image/png", {"Cache-Control": "public, max-age=86400"})
            return

        if path_only == "/login-bg.webp":
            bg = WEB_DIR / "login_bg.webp"
            if not bg.is_file():
                self._send_json(404, {"detail": "bg missing"})
                return
            self._send_bytes(200, bg.read_bytes(), "image/webp", {"Cache-Control": "public, max-age=86400"})
            return

        if path_only == "/manifest.json":
            cfg = load_cfg()
            sname = str(cfg.get("site_name") or "PC Mobile Drive")
            manifest = {
                "name": sname,
                "short_name": sname,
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
            self._send_bytes(
                200,
                json.dumps(manifest, ensure_ascii=False).encode("utf-8"),
                "application/manifest+json; charset=utf-8",
                {"Cache-Control": "public, max-age=300"},
            )
            return

        if path_only == "/api/me":
            cfg = load_cfg()
            self._send_json(200, {
                "authenticated": self._is_authed(),
                "standby_mode": True,
                "site_name": cfg.get("site_name") or "PC Mobile Drive",
                "site_icon": cfg.get("site_icon") or "🏠",
                "upload_dir": "cloud://",
                "qq_target_id": int(cfg.get("qq_target_id") or 0),
                "qq_max_file_mb": int(cfg.get("qq_max_file_mb") or 100),
            })
            return

        if path_only.startswith("/dl/"):
            _cleanup_dl_tickets()
            tok = path_only.split("/dl/", 1)[1].strip()
            with _lock:
                info = _dl_tickets.get(tok)
            if not info or time.time() > info.get("expires", 0):
                self._send_bytes(
                    410,
                    "<!doctype html><html lang='zh-CN'><meta charset='utf-8'/><meta name='viewport' content='width=device-width,initial-scale=1'/><body style='font-family:-apple-system,sans-serif;text-align:center;padding:40px;'><h3>下载链接已过期</h3><p>请返回「PC Mobile Drive」重新点击下载。</p></body></html>".encode("utf-8"),
                    "text/html; charset=utf-8",
                    {"Cache-Control": "no-store"},
                )
                return
            go_flag = 1 if qget("go", "0") == "1" else 0
            self._send_bytes(200, _render_dl_landing_html(info, go_flag), "text/html; charset=utf-8", {"Cache-Control": "no-store"})
            return

        # ---- Authenticated routes (or valid short-lived download ticket) ----
        dt_tok = qget("dt", "").strip()
        ticket_ok = False
        if dt_tok:
            if path_only == "/api/raw":
                raw_p = qget("path", "")
                ticket_ok = _verify_dl_ticket(dt_tok, f"raw:{raw_p}") or _verify_dl_ticket(dt_tok, f"raw:{cloud_uri(raw_p)}")
            elif path_only.startswith("/api/download-zip/"):
                zt = path_only.split("/api/download-zip/", 1)[1].strip()
                ticket_ok = _verify_dl_ticket(dt_tok, f"zip:{zt}")
        if not ticket_ok and not self._is_authed():
            self._send_json(401, {"detail": "请先登录"})
            return

        try:
            if path_only == "/api/info":
                self._send_json(200, _cloud_info_obj())
                return

            if path_only == "/api/home":
                acts = _load_activity()
                qdirs = [
                    {"name": "云端空间", "path": "cloud://"},
                    {"name": "QQ接收文件", "path": "cloud://QQ接收文件"},
                ]
                self._send_json(200, {
                    "standby_mode": True,
                    "quick_dirs": qdirs,
                    "favorites": qdirs,
                    "drives": [],
                    "cloud_drive": _cloud_info_obj(),
                    "upload_dir": "cloud://",
                    "activity_count": len(acts),
                    "activity_ids": [str(a.get("id") or "") for a in acts if a.get("id")],
                    "activity_timestamps": [int(a.get("ts") or 0) for a in acts],
                })
                return

            if path_only == "/api/pc-status":
                self._send_json(200, _read_cloud_status())
                return

            if path_only == "/api/list":
                target, rel = resolve_path(qget("path"))
                if not target.exists() or not target.is_dir():
                    self._send_json(404, {"detail": "云端目录不存在"})
                    return
                sort = qget("sort", "name")
                order = qget("order", "asc")
                show_hidden = qget("show_hidden", "false").lower() == "true"
                folders, files = [], []
                img_cnt = 0
                with os.scandir(target) as it:
                    for e in it:
                        if not show_hidden and e.name.startswith("."):
                            continue
                        try:
                            st = e.stat(follow_symlinks=False)
                            is_dir = e.is_dir(follow_symlinks=False)
                        except OSError:
                            continue
                        erel = f"{rel}/{e.name}" if rel else e.name
                        if is_dir:
                            folders.append({
                                "name": e.name,
                                "path": cloud_uri(erel),
                                "is_dir": True,
                                "size": 0,
                                "mtime": int(st.st_mtime),
                                "kind": "folder",
                            })
                        else:
                            ext = Path(e.name).suffix.lower()
                            kind = classify(ext)
                            if kind == "image":
                                img_cnt += 1
                            files.append({
                                "name": e.name,
                                "path": cloud_uri(erel),
                                "is_dir": False,
                                "size": int(st.st_size),
                                "mtime": int(st.st_mtime),
                                "ext": ext,
                                "kind": kind,
                            })
                rev = order == "desc"
                if sort == "mtime":
                    folders.sort(key=lambda x: x["mtime"], reverse=rev)
                    files.sort(key=lambda x: x["mtime"], reverse=rev)
                elif sort == "size":
                    folders.sort(key=lambda x: x["name"].lower())
                    files.sort(key=lambda x: x["size"], reverse=rev)
                else:
                    folders.sort(key=lambda x: x["name"].lower(), reverse=rev)
                    files.sort(key=lambda x: x["name"].lower(), reverse=rev)
                parent = "" if not rel else cloud_uri("/".join(rel.split("/")[:-1]))
                self._send_json(200, {
                    "path": cloud_uri(rel),
                    "parent": parent,
                    "breadcrumbs": build_breadcrumbs(rel),
                    "items": folders + files,
                    "total": len(folders) + len(files),
                    "folder_count": len(folders),
                    "file_count": len(files),
                    "image_count": img_cnt,
                })
                return

            if path_only in ("/api/search", "/api/global-search"):
                p_arg = "" if path_only == "/api/global-search" else qget("path")
                target, rel = resolve_path(p_arg)
                kw = qget("q").strip()
                if not kw:
                    self._send_json(400, {"detail": "关键词不能为空"})
                    return
                items = _search_dir(target, kw)
                self._send_json(200, {"path": cloud_uri(rel), "query": kw, "items": items, "total": len(items), "truncated": False})
                return

            if path_only == "/api/thumb":
                target, _ = resolve_path(qget("path"))
                if not target.is_file():
                    self._send_json(404, {"detail": "云端图片不存在"})
                    return
                ext = target.suffix.lower()
                if ext not in IMAGE_EXTS:
                    self._send_json(400, {"detail": "不支持生成缩略图"})
                    return
                if target.stat().st_size > 20 * 1024 * 1024:
                    self._send_json(413, {"detail": "图片过大"})
                    return
                ctype = mimetypes.guess_type(str(target))[0] or "image/jpeg"
                hdrs = {"Cache-Control": "private, max-age=86400"}
                is_danger, _ = _is_dangerous_inline(target.name, ctype)
                if is_danger:
                    hdrs["Content-Security-Policy"] = "sandbox; default-src 'none'; style-src 'unsafe-inline'"
                self._send_bytes(200, target.read_bytes(), ctype, hdrs)
                return

            if path_only == "/api/preview-xlsx":
                target, _ = resolve_path(qget("path"))
                if not target.is_file() or target.suffix.lower() != ".xlsx":
                    self._send_json(400, {"detail": "仅支持 .xlsx 表格在线预览"})
                    return
                if target.stat().st_size > 20 * 1024 * 1024:
                    self._send_json(413, {"detail": "Excel 文件超过 20MB，请点击下载查看"})
                    return
                sheets = _parse_xlsx_path(target)
                self._send_json(200, {"ok": True, "name": target.name, "sheets": sheets})
                return

            if path_only == "/api/image-meta":
                target, _ = resolve_path(qget("path"))
                self._send_json(200, {
                    "name": target.name,
                    "width": 0,
                    "height": 0,
                    "format": target.suffix.lstrip(".").upper() or "IMG",
                })
                return

            if path_only == "/api/preview-text":
                target, _ = resolve_path(qget("path"))
                if not target.is_file():
                    self._send_json(404, {"detail": "云端文件不存在"})
                    return
                ext = target.suffix.lower()
                if ext == ".docx":
                    txt = extract_docx(target)
                    self._send_json(200, {"name": target.name, "content": txt or "（此 DOCX 未提取到纯文本内容）"})
                    return
                if ext not in TEXT_EXTS:
                    self._send_json(400, {"detail": "不支持文本预览的文件类型"})
                    return
                raw = target.read_bytes()[: 512 * 1024]
                try:
                    txt = raw.decode("utf-8")
                except UnicodeDecodeError:
                    txt = raw.decode("gbk", errors="replace")
                if target.stat().st_size > 512 * 1024:
                    txt += "\n\n...（文件超过 512KB，仅展示前 512KB）"
                self._send_json(200, {"name": target.name, "content": txt})
                return

            if path_only == "/api/raw":
                target, rel = resolve_path(qget("path"))
                if not target.is_file():
                    self._send_json(404, {"detail": "云端文件不存在"})
                    return
                size = target.stat().st_size
                ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
                download = qget("download", "0") == "1"
                rng = self.headers.get("Range")
                if download and (not rng or rng.lower().startswith("bytes=0-")):
                    parent_uri = cloud_uri("/".join(rel.split("/")[:-1]))
                    _record_activity(
                        "download",
                        f"下载云端文件：{target.name}",
                        parent_uri,
                        path=parent_uri,
                        size=size,
                        extra={"file_path": cloud_uri(rel)},
                    )
                start, end = 0, size - 1
                code = 200
                if rng and rng.startswith("bytes=") and size > 0:
                    spec = rng[6:].split(",")[0].strip()
                    p1, _, p2 = spec.partition("-")
                    if p1:
                        start = max(0, int(p1))
                        end = min(size - 1, int(p2)) if p2 else size - 1
                    elif p2:
                        start = max(0, size - int(p2))
                    if start > end or start >= size:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    code = 206
                length = max(0, end - start + 1) if size > 0 else 0
                is_danger, force_attach = _is_dangerous_inline(target.name, ctype)
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Disposition", _content_disposition(target.name, download or force_attach))
                self.send_header("Cache-Control", "private, max-age=60")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "same-origin")
                if is_danger:
                    self.send_header("Content-Security-Policy", "sandbox; default-src 'none'; style-src 'unsafe-inline'")
                if code == 206:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.send_header("Content-Length", str(length))
                self.end_headers()
                if length > 0:
                    with target.open("rb") as f:
                        f.seek(start)
                        rem = length
                        while rem > 0:
                            chunk = f.read(min(256 * 1024, rem))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            rem -= len(chunk)
                return

            if path_only.startswith("/api/download-zip/"):
                _cleanup_expired_zips()
                tok = path_only.split("/api/download-zip/", 1)[1].strip()
                with _lock:
                    info = _zip_tokens.get(tok)
                if not info or time.time() > info["expires"]:
                    self._send_json(404, {"detail": "打包下载链接已过期，请重新打包"})
                    return
                zp = Path(info["path"])
                if not zp.is_file():
                    self._send_json(404, {"detail": "打包文件不存在"})
                    return
                size = zp.stat().st_size
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", _content_disposition(info["filename"], True))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(size))
                self.end_headers()
                with zp.open("rb") as f:
                    while True:
                        chunk = f.read(256 * 1024)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                return

            if path_only == "/api/activity":
                acts = _load_activity()
                self._send_json(200, {"items": acts, "total": len(acts)})
                return

            if path_only == "/api/clipboard":
                txt = ""
                if CLIPBOARD_PATH.is_file():
                    try:
                        txt = str(json.loads(CLIPBOARD_PATH.read_text(encoding="utf-8")).get("text") or "")
                    except Exception:
                        txt = ""
                self._send_json(200, {"ok": True, "text": txt, "length": len(txt), "source": "cloud"})
                return

            if path_only == "/api/settings-info":
                cfg = load_cfg()
                cd = _cloud_info_obj()
                qq_ok = _probe_tcp("127.0.0.1", 3001, 0.6)
                self._send_json(200, {
                    "version": "2.2.0-cloud",
                    "standby_mode": True,
                    "started_at": _start_str,
                    "uptime_seconds": max(0, int(time.time() - _start_ts)),
                    "site_name": cfg.get("site_name") or "PC Mobile Drive",
                    "site_icon": cfg.get("site_icon") or "🏠",
                    "upload_dir": "cloud://",
                    "qq_target_id": int(cfg.get("qq_target_id") or 0),
                    "qq_max_file_mb": int(cfg.get("qq_max_file_mb") or 100),
                    "llbot_mode": "cloud",
                    "llbot_online": qq_ok,
                    "llbot_url": "ws://127.0.0.1:3001",
                    "cloud_llbot_webui": "",
                    "cloud_astrbot_webui": "",
                    "cloud_drive": cd,
                    "system_status": {
                        "laptop": {"ok": False, "label": "笔记本", "detail": "💤 未开机（独立云盘模式）"},
                        "cloud_fs": {"ok": True, "label": "云端网盘", "detail": f"24h 在线 · 已用 {cd['used_percent']}%"},
                        "qq_bot": {"ok": qq_ok, "label": "QQ 机器人", "detail": "云端 LLBot 在线" if qq_ok else "云端 3001 未响应"},
                        "tailscale": {"ok": True, "label": "Tailscale", "detail": "云端总入口在线"},
                    },
                    "cache": {"thumb_count": 0, "thumb_bytes": 0, "zip_count": 0, "zip_bytes": 0, "total_bytes": 0},
                    "urls": {"cloud_gateway": "https://your-host.ts.net"},
                    "sessions_count": 1,
                    "cached": False,
                })
                return

            if path_only == "/api/sessions":
                now = int(time.time())
                ip = self.headers.get("X-Real-IP") or (self.client_address[0] if self.client_address else "未知")
                self._send_json(200, {
                    "items": [{
                        "sid": "cloud",
                        "device": "当前设备（云端待机模式）",
                        "ip": ip,
                        "login_at": now,
                        "last_seen": now,
                        "is_current": True,
                    }],
                    "total": 1,
                })
                return

            self._send_json(404, {"detail": "Not found"})
        except Exception as e:
            self._send_json(400, {"detail": str(e)})

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path_only = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        qget = lambda k, d="": (qs.get(k) or [d])[0]

        try:
            # ---- Public login/logout ----
            if path_only == "/api/login":
                client_ip = self._real_client_ip()
                now = time.time()
                with _lock:
                    recent = [t for t in _login_failures.get(client_ip, []) if now - t < LOGIN_WINDOW_SECONDS]
                    if len(recent) >= MAX_LOGIN_FAILS:
                        wait_sec = max(1, int(LOGIN_WINDOW_SECONDS - (now - min(recent))))
                        wm, ws = divmod(wait_sec, 60)
                        wait_txt = f"{wm} 分 {ws} 秒" if wm > 0 else f"{ws} 秒"
                        self._send_json(429, {"detail": f"密码错误次数过多，已暂时锁定，请 {wait_txt} 后再试"})
                        return
                data = self._read_json_body()
                pwd = str(data.get("password") or "")
                cfg = load_cfg()
                if not _verify_password(pwd, str(cfg.get("password_hash") or "")):
                    with _lock:
                        recent.append(now)
                        _login_failures[client_ip] = recent
                        left = max(0, MAX_LOGIN_FAILS - len(recent))
                    if left > 0:
                        self._send_json(401, {"detail": f"密码错误，还可尝试 {left} 次"})
                    else:
                        self._send_json(429, {"detail": f"密码错误次数过多，已暂时锁定 {max(1, LOGIN_WINDOW_SECONDS // 60)} 分钟，请稍后再试"})
                    return
                with _lock:
                    _login_failures.pop(client_ip, None)
                tok = _make_cookie_token(str(cfg.get("secret_key") or ""))
                sec = "; Secure" if self._is_https_req() else ""
                cookie_hdr = f"{COOKIE_NAME}={tok}; Max-Age={SESSION_TTL_SECONDS}; Path=/; HttpOnly; SameSite=Lax{sec}"
                self._send_json(200, {"ok": True}, {"Set-Cookie": cookie_hdr})
                return

            if path_only == "/api/logout":
                sec = "; Secure" if self._is_https_req() else ""
                cookie_hdr = f"{COOKIE_NAME}=; Max-Age=0; Path=/; HttpOnly; SameSite=Lax{sec}"
                self._send_json(200, {"ok": True}, {"Set-Cookie": cookie_hdr})
                return

            # ---- Token-only config sync from laptop ----
            if path_only == "/api/sync-config":
                if not self._token_ok():
                    self._send_json(401, {"detail": "Unauthorized"})
                    return
                data = self._read_json_body()
                WEB_DIR.mkdir(parents=True, exist_ok=True)
                (WEB_DIR / "standby_config.json").write_text(
                    json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                with _lock:
                    _cfg_cache["mtime"] = -1.0
                self._send_json(200, {"ok": True})
                return

            # ---- Authenticated routes ----
            if not self._is_authed():
                self._send_json(401, {"detail": "请先登录"})
                return

            if path_only in ("/api/settings/update", "/api/change-password", "/api/favorites/toggle", "/api/shortcuts/update"):
                self._send_json(400, {"detail": "当前笔记本未开机（云端待机模式），请等笔记本开机后再修改全局设置或密码"})
                return

            if path_only == "/api/sessions/revoke":
                self._send_json(400, {"detail": "当前笔记本未开机，请在电脑开机后管理登录设备"})
                return

            if path_only == "/api/cache/clear":
                _cleanup_expired_zips()
                self._send_json(200, {"ok": True, "removed_files": 0, "freed_bytes": 0})
                return

            if path_only == "/api/activity/clear":
                p = WEB_DIR / "activity.json"
                with _lock:
                    try:
                        p.write_text("[]", encoding="utf-8")
                    except Exception:
                        pass
                self._send_json(200, {"ok": True})
                return

            if path_only == "/api/mkdir":
                data = self._read_json_body()
                parent, prel = resolve_path(data.get("parent_dir", ""))
                name = str(data.get("name") or "").strip()
                if not name or name in (".", "..") or any(c in '\\/:*?"<>|' for c in name):
                    self._send_json(400, {"detail": "文件夹名称不合法"})
                    return
                target = parent / name
                existed = target.is_dir()
                if target.exists() and not existed:
                    self._send_json(400, {"detail": "已存在同名文件"})
                    return
                target.mkdir(parents=False, exist_ok=True)
                nrel = f"{prel}/{name}" if prel else name
                self._send_json(200, {"ok": True, "path": cloud_uri(nrel), "name": name, "existed": existed})
                return

            if path_only == "/api/upload":
                ctype = self.headers.get("Content-Type") or ""
                clen = int(self.headers.get("Content-Length") or "0")
                if ctype.lower().startswith("multipart/form-data"):
                    m = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', ctype)
                    if not m:
                        self._send_json(400, {"detail": "无效的上传请求"})
                        return
                    boundary = (m.group(1) or m.group(2)).encode("latin1")
                    target_dir = "cloud://"
                    tmp_files: list[tuple[str, Path]] = []
                    try:
                        for field_name, fname, val in _parse_multipart_stream(self.rfile, clen, boundary):
                            if fname is None:
                                if field_name == "target_dir":
                                    target_dir = val.strip() or "cloud://"
                            else:
                                tmp_files.append((fname, val))
                        parent, prel = resolve_path(target_dir)
                        parent.mkdir(parents=True, exist_ok=True)
                        saved = []
                        for fname, tmp_path in tmp_files:
                            dest = _unique_dest(parent, fname)
                            shutil.move(str(tmp_path), str(dest))
                            frel = f"{prel}/{dest.name}" if prel else dest.name
                            saved.append({"name": dest.name, "path": cloud_uri(frel), "size": dest.stat().st_size})
                    finally:
                        for _, tp in tmp_files:
                            if tp.exists():
                                tp.unlink(missing_ok=True)
                    folder_label = prel.split("/")[-1] if prel else "云端空间"
                    if saved:
                        total_up = sum(x["size"] for x in saved)
                        preview = "、".join(x["name"] for x in saved[:2]) + (f" 等 {len(saved)} 个" if len(saved) > 2 else "")
                        _record_activity(
                            "upload",
                            f"上传到「☁️ {folder_label}」：{preview}",
                            cloud_uri(prel),
                            path=cloud_uri(prel),
                            size=total_up,
                            extra={
                                "count": len(saved),
                                "file_path": saved[0]["path"] if len(saved) == 1 else "",
                                "files": [{"name": x["name"], "path": x["path"], "parent": cloud_uri(prel), "size": x["size"]} for x in saved[:20]],
                            },
                        )
                    self._send_json(200, {"ok": True, "saved": saved, "upload_dir": cloud_uri(prel), "folder_name": folder_label})
                    return

                # Raw stream upload (from laptop server.py)
                parent, prel = resolve_path(qget("target_dir"))
                parent.mkdir(parents=True, exist_ok=True)
                dest = _unique_dest(parent, urllib.parse.unquote(qget("filename", "upload.bin")))
                rem = clen
                total = 0
                with dest.open("wb") as out:
                    while rem > 0:
                        chunk = self.rfile.read(min(262144, rem))
                        if not chunk:
                            break
                        out.write(chunk)
                        total += len(chunk)
                        rem -= len(chunk)
                frel = f"{prel}/{dest.name}" if prel else dest.name
                self._send_json(200, {"ok": True, "name": dest.name, "path": cloud_uri(frel), "size": total})
                return

            if path_only == "/api/send-to-qq":
                cfg = load_cfg()
                data = self._read_json_body()
                target, rel = resolve_path(data.get("path", ""))
                if not rel or not target.is_file():
                    self._send_json(400, {"detail": "只能发送文件，不能发送文件夹"})
                    return
                size = target.stat().st_size
                max_mb = int(cfg.get("qq_max_file_mb") or 100)
                if size == 0:
                    self._send_json(400, {"detail": "空文件（0B）无法通过 QQ 发送"})
                    return
                if size > max_mb * 1024 * 1024:
                    self._send_json(400, {"detail": f"文件超过 QQ 上限（{max_mb}MB）"})
                    return
                target_qq = int(cfg.get("qq_target_id") or 0)
                ws_tok = str(cfg.get("llbot_ws_token") or TOKEN)
                echo = f"cfs_{secrets.token_hex(6)}"
                ret = _ws_call_local_llbot(ws_tok, {
                    "action": "upload_private_file",
                    "params": {
                        "user_id": target_qq,
                        "file": f"/shared/cloud_workspace/{rel}",
                        "name": target.name,
                    },
                    "echo": echo,
                })
                if ret.get("status") != "ok":
                    self._send_json(502, {"detail": ret.get("message") or ret.get("wording") or "LLBot 发送失败"})
                    return
                parent_uri = cloud_uri("/".join(rel.split("/")[:-1]))
                _record_activity(
                    "qq",
                    f"云端秒发 QQ：{target.name}",
                    f"QQ {target_qq}",
                    path=parent_uri,
                    size=size,
                    extra={"target_qq": target_qq, "file_path": cloud_uri(rel), "files": [{"name": target.name, "path": cloud_uri(rel), "parent": parent_uri, "size": size}]},
                )
                self._send_json(200, {"ok": True, "name": target.name, "size": size, "target_qq": target_qq})
                return

            if path_only == "/api/batch-send-qq":
                cfg = load_cfg()
                data = self._read_json_body()
                paths = data.get("paths") or []
                if not paths:
                    self._send_json(400, {"detail": "未选择任何文件"})
                    return
                if len(paths) > MAX_BATCH_QQ_FILES:
                    self._send_json(400, {"detail": f"单次批量发 QQ 最多 {MAX_BATCH_QQ_FILES} 个文件"})
                    return
                target_qq = int(cfg.get("qq_target_id") or 0)
                max_bytes = int(cfg.get("qq_max_file_mb") or 100) * 1024 * 1024
                ws_tok = str(cfg.get("llbot_ws_token") or TOKEN)
                sent, failed, items = [], [], []
                tot = 0
                for raw_p in paths:
                    try:
                        target, rel = resolve_path(raw_p)
                        if not rel or not target.is_file():
                            failed.append(f"{Path(raw_p).name}（不是文件）")
                            continue
                        sz = target.stat().st_size
                        if sz == 0 or sz > max_bytes:
                            failed.append(f"{target.name}（大小不符限制）")
                            continue
                        ret = _ws_call_local_llbot(ws_tok, {
                            "action": "upload_private_file",
                            "params": {"user_id": target_qq, "file": f"/shared/cloud_workspace/{rel}", "name": target.name},
                            "echo": f"cfs_{secrets.token_hex(6)}",
                        })
                        if ret.get("status") != "ok":
                            failed.append(f"{target.name}（{ret.get('message') or '发送失败'}）")
                            continue
                        sent.append(target.name)
                        tot += sz
                        parent_uri = cloud_uri("/".join(rel.split("/")[:-1]))
                        items.append({"name": target.name, "path": cloud_uri(rel), "parent": parent_uri, "size": sz})
                        time.sleep(0.3)
                    except Exception as e:
                        failed.append(f"{Path(raw_p).name}（{e}）")
                if sent:
                    _record_activity(
                        "qq",
                        f"云端批量发 QQ（{len(sent)} 个）",
                        "、".join(sent[:3]) + (" 等" if len(sent) > 3 else ""),
                        path=items[0]["parent"],
                        size=tot,
                        status="warn" if failed else "ok",
                        extra={"target_qq": target_qq, "files": items, "failed": failed},
                    )
                self._send_json(200, {"ok": True, "sent": sent, "failed": failed, "target_qq": target_qq})
                return

            if path_only == "/api/dl-ticket":
                _cleanup_dl_tickets()
                data = self._read_json_body()
                tok = secrets.token_urlsafe(18)
                z = str(data.get("zip_token") or "").strip()
                if z:
                    with _lock:
                        zinfo = _zip_tokens.get(z)
                    if not zinfo:
                        self._send_json(404, {"detail": "打包链接已过期"})
                        return
                    raw_url = f"/api/download-zip/{urllib.parse.quote(z)}?dt={tok}"
                    zp = Path(zinfo["path"])
                    with _lock:
                        _dl_tickets[tok] = {
                            "scope": f"zip:{z}",
                            "filename": zinfo.get("filename") or "打包下载.zip",
                            "size": zp.stat().st_size if zp.is_file() else 0,
                            "raw_url": raw_url,
                            "inline_url": "",
                            "is_image": False,
                            "expires": time.time() + 600,
                        }
                    self._send_json(200, {"ok": True, "url": f"/dl/{tok}", "raw_url": raw_url, "token": tok})
                    return
                p = str(data.get("path") or "").strip()
                target, rel = resolve_path(p)
                if not rel or not target.is_file():
                    self._send_json(400, {"detail": "目标不是云端文件"})
                    return
                uri = cloud_uri(rel)
                raw_url = f"/api/raw?path={urllib.parse.quote(uri)}&download=1&dt={tok}"
                inline_url = f"/api/raw?path={urllib.parse.quote(uri)}&download=0&dt={tok}"
                is_image = target.suffix.lower() in IMAGE_EXTS
                with _lock:
                    _dl_tickets[tok] = {
                        "scope": f"raw:{uri}",
                        "filename": target.name,
                        "size": target.stat().st_size,
                        "raw_url": raw_url,
                        "inline_url": inline_url,
                        "is_image": is_image,
                        "expires": time.time() + 600,
                    }
                self._send_json(200, {"ok": True, "url": f"/dl/{tok}", "raw_url": inline_url if data.get("inline") else raw_url, "token": tok})
                return

            if path_only == "/api/rename":
                data = self._read_json_body()
                target, rel = resolve_path(data.get("path", ""))
                new_name = str(data.get("new_name") or "").strip()
                if not rel or not target.exists():
                    self._send_json(404, {"detail": "目标不存在"})
                    return
                if not new_name or new_name in (".", "..") or any(c in '\\/:*?"<>|' for c in new_name) or len(new_name) > 160:
                    self._send_json(400, {"detail": "名称不合法"})
                    return
                dest = target.parent / new_name
                if dest.exists() and dest != target:
                    self._send_json(400, {"detail": "同目录已存在同名文件或文件夹"})
                    return
                old_name = target.name
                target.rename(dest)
                prel = "/".join(rel.split("/")[:-1])
                nrel = f"{prel}/{dest.name}" if prel else dest.name
                _record_activity("manage", f"云端重命名：{old_name} → {dest.name}", cloud_uri(prel), path=cloud_uri(prel))
                self._send_json(200, {"ok": True, "path": cloud_uri(nrel), "name": dest.name})
                return

            if path_only == "/api/move":
                data = self._read_json_body()
                paths = data.get("paths") or []
                dest_dir, drel = resolve_path(data.get("target_dir", ""))
                if not dest_dir.is_dir():
                    self._send_json(400, {"detail": "目标不是有效文件夹"})
                    return
                moved, failed = [], []
                for raw_p in paths[:50]:
                    try:
                        src, srel = resolve_path(raw_p)
                        if not srel or not src.exists():
                            failed.append(f"{raw_p}（不存在）")
                            continue
                        if src.parent.resolve() == dest_dir.resolve():
                            continue
                        if src.is_dir() and (dest_dir.resolve() == src.resolve() or str(dest_dir.resolve()).startswith(str(src.resolve()) + os.sep)):
                            failed.append(f"{src.name}（不能移入自身）")
                            continue
                        dst = _unique_dest(dest_dir, src.name)
                        shutil.move(str(src), str(dst))
                        nrel = f"{drel}/{dst.name}" if drel else dst.name
                        moved.append({"name": dst.name, "path": cloud_uri(nrel)})
                    except Exception as e:
                        failed.append(f"{raw_p}（{e}）")
                if moved:
                    _record_activity("manage", f"云端移动 {len(moved)} 项", cloud_uri(drel), path=cloud_uri(drel))
                self._send_json(200, {"ok": True, "moved": moved, "failed": failed, "target_dir": cloud_uri(drel)})
                return

            if path_only == "/api/delete":
                data = self._read_json_body()
                paths = data.get("paths") or []
                deleted, failed = [], []
                for raw_p in paths[:50]:
                    try:
                        src, srel = resolve_path(raw_p)
                        if not srel or src.resolve() == ROOT:
                            failed.append("禁止删除云端根目录")
                            continue
                        if not src.exists():
                            continue
                        if src.is_dir():
                            shutil.rmtree(src)
                        else:
                            src.unlink()
                        deleted.append(src.name)
                    except Exception as e:
                        failed.append(f"{raw_p}（{e}）")
                if deleted:
                    _record_activity("manage", f"云端删除：{', '.join(deleted[:2])}{' 等' if len(deleted) > 2 else ''}", "cloud://", path="cloud://")
                self._send_json(200, {"ok": True, "deleted": deleted, "failed": failed, "recycle_bin": False})
                return

            if path_only == "/api/clipboard":
                data = self._read_json_body()
                txt = str(data.get("text") or "")
                if len(txt) > 65536:
                    self._send_json(400, {"detail": "内容超过 64KB 上限"})
                    return
                CLIPBOARD_PATH.parent.mkdir(parents=True, exist_ok=True)
                CLIPBOARD_PATH.write_text(json.dumps({"text": txt, "ts": int(time.time())}, ensure_ascii=False), encoding="utf-8")
                self._send_json(200, {"ok": True, "length": len(txt), "source": "cloud"})
                return

            if path_only == "/api/prepare-zip":
                _cleanup_expired_zips()
                data = self._read_json_body()
                paths = data.get("paths") or []
                if not paths:
                    self._send_json(400, {"detail": "未选择任何文件"})
                    return
                if len(paths) > MAX_ZIP_FILES:
                    self._send_json(400, {"detail": f"单次最多打包 {MAX_ZIP_FILES} 个文件"})
                valid = []
                tot = 0
                for raw_p in paths:
                    target, rel = resolve_path(raw_p)
                    if rel and target.is_file():
                        sz = target.stat().st_size
                        tot += sz
                        if tot > MAX_ZIP_TOTAL_BYTES:
                            self._send_json(400, {"detail": "总大小超过 1.5GB 打包上限"})
                            return
                        valid.append((target, rel, sz))
                if not valid:
                    self._send_json(400, {"detail": "没有可打包的文件"})
                    return
                ZIP_TMP.mkdir(parents=True, exist_ok=True)
                tok = secrets.token_urlsafe(16)
                ts = datetime.now().strftime("%m%d_%H%M%S")
                fname = f"云盘打包_{len(valid)}项_{ts}.zip"
                out_zip = ZIP_TMP / f"{tok}.zip"
                with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_STORED) as zf:
                    used = set()
                    for fp, _, _ in valid:
                        arc = fp.name
                        c = 1
                        while arc in used:
                            arc = f"{fp.stem} ({c}){fp.suffix}"
                            c += 1
                        used.add(arc)
                        zf.write(fp, arcname=arc)
                zsize = out_zip.stat().st_size
                with _lock:
                    _zip_tokens[tok] = {"path": str(out_zip), "filename": fname, "expires": time.time() + 900}
                self._send_json(200, {"ok": True, "token": tok, "url": f"/api/download-zip/{tok}", "filename": fname, "size": zsize, "count": len(valid)})
                return

            self._send_json(404, {"detail": "Not found"})
        except Exception as e:
            self._send_json(400, {"detail": str(e)})


if __name__ == "__main__":
    ROOT.mkdir(parents=True, exist_ok=True)
    WEB_DIR.mkdir(parents=True, exist_ok=True)
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), CloudFSHandler)
    print(f"[cloud_fs_standby] listening on 0.0.0.0:{PORT}, root={ROOT}, web={WEB_DIR}", flush=True)
    srv.serve_forever()
