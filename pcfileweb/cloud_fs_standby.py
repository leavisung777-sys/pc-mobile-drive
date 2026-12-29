import base64
import gzip
import hashlib
import hmac
import io
import json
import math
import mimetypes
from operator import mul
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
from collections import OrderedDict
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


GALLERY_DIR = ROOT / "摄影画廊"
GALLERY_CACHE_DIR = WEB_DIR / ".gallery_cache"
CHUNK_UPLOAD_DIR = ROOT / ".upload_chunks"
CHUNK_EXPIRE_SECONDS = 24 * 3600
MAX_CHUNK_SIZE = 16 * 1024 * 1024
MAX_TOTAL_CHUNKS = 2048
RAW_IMAGE_EXTS = {".nef", ".dng", ".arw", ".cr2", ".cr3", ".raf", ".orf", ".rw2", ".pef"}
GALLERY_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".heic", ".avif"} | RAW_IMAGE_EXTS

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


def _cleanup_expired_chunks() -> None:
    try:
        if not CHUNK_UPLOAD_DIR.is_dir():
            return
        now = time.time()
        for d in CHUNK_UPLOAD_DIR.iterdir():
            if not d.is_dir():
                continue
            try:
                if now - d.stat().st_mtime > CHUNK_EXPIRE_SECONDS:
                    shutil.rmtree(d, ignore_errors=True)
            except OSError:
                pass
    except Exception:
        pass


def _valid_chunk_uid(uid: str) -> str:
    s = (uid or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{16,40}", s):
        raise ValueError("无效的 upload_id")
    return s


def _expected_chunk_len(total_size: int, chunk_size: int, total_chunks: int, idx: int) -> int:
    if idx < 0 or idx >= total_chunks:
        return -1
    if idx < total_chunks - 1:
        return chunk_size
    rem = total_size - (total_chunks - 1) * chunk_size
    return rem if rem > 0 else 0
_gallery_exif_mem: dict | None = None
_gallery_meta_mem: dict | None = None
_gallery_lock = threading.RLock()
_prewarm_lock = threading.Lock()
_prewarm_queue: list[Path] = []
_prewarm_running = False


def _rat_to_float(val) -> float | None:
    try:
        if isinstance(val, tuple) and len(val) == 2 and val[1]:
            return float(val[0]) / float(val[1])
        return float(val)
    except Exception:
        return None


def _apply_pil_orientation(im, orient: int):
    from PIL import Image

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


def _parse_raw_tiff_meta_and_preview_loc(fpath: Path) -> tuple[dict, int, tuple[int, int] | None]:
    """Zero-dependency 0.4ms TIFF/EXIF + embedded JPEG offset parser for NEF/DNG/CR2/ARW."""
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

    def read_ifd(off: int) -> tuple[dict, int]:
        if off <= 0 or off + 2 > fsize:
            return {}, 0
        raw_cnt = read_bytes_at(off, 2)
        if len(raw_cnt) < 2:
            return {}, 0
        cnt = struct.unpack(u16, raw_cnt)[0]
        if cnt > 512:
            return {}, 0
        raw_entries = read_bytes_at(off + 2, cnt * 12 + 4)
        tags = {}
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
    visited = set()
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

    ex: dict = {}
    if ifd0.get(271):
        ex["make"] = str(ifd0[271]).strip()
    if ifd0.get(272):
        ex["model"] = str(ifd0[272]).strip()
    dt = str(sub.get(36867) or sub.get(36868) or ifd0.get(36867) or ifd0.get(306) or "").strip()
    if len(dt) >= 10:
        ex["taken_at"] = dt[:10].replace(":", ".")
        if len(dt) >= 16 and dt[10] in (" ", "T"):
            ex["taken_time"] = dt[11:16]
        ex["taken_full"] = dt[:19].replace(":", ".", 2).replace("T", " ")
    if sub.get(42036):
        ex["lens"] = str(sub[42036]).strip()
    fl = sub.get(37386) or sub.get(41989)
    if isinstance(fl, (int, float)) and fl > 0:
        ex["focal_mm"] = round(float(fl), 1)
        ex["focal"] = f"{int(round(fl))}mm" if abs(fl - round(fl)) < 0.15 else f"{fl:.1f}mm"
    fn = sub.get(33437)
    if isinstance(fn, (int, float)) and fn > 0:
        ex["fnumber"] = f"f/{int(fn)}" if abs(fn - round(fn)) < 0.05 else f"f/{fn:.1f}"
    et = sub.get(33434)
    if isinstance(et, (int, float)) and et > 0:
        ex["exposure"] = (f"{et:.1f}".rstrip("0").rstrip(".") + "s") if et >= 1 else f"1/{max(1, int(round(1.0 / et)))}s"
    iso = sub.get(34855) or sub.get(34867)
    if isinstance(iso, list) and iso:
        iso = iso[0]
    if isinstance(iso, int) and iso > 0:
        ex["iso"] = f"ISO {iso}"
    return ex, orient, best_loc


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
        # Fallback SOI/EOI scan inside first 8MB for non-TIFF RAWs (e.g. CR3/RAF)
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


def _clean_exif_str(val) -> str:
    return str(val or "").replace("\x00", "").strip()


def _normalize_exif_date(val) -> str:
    s = _clean_exif_str(val)
    if not s:
        return ""
    m = re.match(r"^(\d{4})[.\-\/:年](\d{1,2})[.\-\/:月](\d{1,2})", s)
    if m:
        return f"{m.group(1)}.{int(m.group(2)):02d}.{int(m.group(3)):02d}"
    return s[:10]


def _normalize_exif_time(val) -> str:
    s = _clean_exif_str(val)
    if not s:
        return ""
    m = re.match(r"^(\d{1,2}):(\d{1,2})", s)
    if m:
        return f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"
    return s[:5]


def _extract_xmp_create_date(im) -> str:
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


def _extract_gallery_meta(fpath: Path) -> tuple[int, int, dict]:
    w, h = 0, 0
    ex: dict = {}
    if fpath.suffix.lower() in RAW_IMAGE_EXTS:
        try:
            ex, orient, loc = _parse_raw_tiff_meta_and_preview_loc(fpath)
            if loc:
                from PIL import Image

                off, length = loc
                with fpath.open("rb") as f:
                    f.seek(off)
                    jpg_bytes = f.read(length)
                with Image.open(io.BytesIO(jpg_bytes)) as im:
                    w, h = im.size
                    j_ex = im.getexif()
                    j_ori = int(j_ex.get(274, 1)) if j_ex else 1
                    eff_ori = j_ori if j_ori != 1 else orient
                    if eff_ori in (5, 6, 7, 8):
                        w, h = h, w
        except Exception:
            pass
        return w, h, ex
    try:
        from PIL import Image, ImageOps

        with Image.open(fpath) as im:
            raw_exif = im.getexif()
            orient = int(raw_exif.get(274, 1)) if raw_exif else 1
            w, h = im.size
            if orient in (5, 6, 7, 8):
                w, h = h, w
            if raw_exif:
                make = _clean_exif_str(raw_exif.get(271))
                model = _clean_exif_str(raw_exif.get(272))
                if make:
                    ex["make"] = make
                if model:
                    ex["model"] = model
                sub = {}
                try:
                    sub = raw_exif.get_ifd(0x8769) or {}
                except Exception:
                    sub = {}
                exif_dto = _clean_exif_str(
                    sub.get(36867)
                    or sub.get(36868)
                    or raw_exif.get(36867)
                )
                xmp_dt = _extract_xmp_create_date(im)
                if exif_dto and xmp_dt and xmp_dt[:19] < exif_dto[:19] and xmp_dt[:4] >= "2000":
                    dt = xmp_dt
                else:
                    dt = exif_dto or xmp_dt or _clean_exif_str(raw_exif.get(306))
                if dt:
                    ex["taken_at"] = dt[:10].replace(":", ".")
                    if len(dt) >= 16 and dt[10:11] in (" ", "T"):
                        ex["taken_time"] = dt[11:16]
                    ex["taken_full"] = dt[:19].replace(":", ".", 2).replace("T", " ")
                lens = _clean_exif_str(sub.get(42036))
                if lens:
                    ex["lens"] = lens
                fl = _rat_to_float(sub.get(37386))
                fl35 = _rat_to_float(sub.get(41989))
                use_fl = fl or fl35
                if use_fl and use_fl > 0:
                    ex["focal_mm"] = round(use_fl, 1)
                    ex["focal"] = f"{int(round(use_fl))}mm" if abs(use_fl - round(use_fl)) < 0.15 else f"{use_fl:.1f}mm"
                fn = _rat_to_float(sub.get(33437))
                if fn and fn > 0:
                    ex["fnumber"] = f"f/{int(fn)}" if abs(fn - round(fn)) < 0.05 else f"f/{fn:.1f}"
                et = _rat_to_float(sub.get(33434))
                if et and et > 0:
                    if et >= 1.0:
                        ex["exposure"] = f"{et:.1f}s".rstrip("0").rstrip(".") + "s" if "." in f"{et:.1f}" else f"{int(round(et))}s"
                        if ex["exposure"].endswith("ss"):
                            ex["exposure"] = ex["exposure"][:-1]
                    else:
                        denom = max(1, int(round(1.0 / et)))
                        ex["exposure"] = f"1/{denom}s"
                iso = sub.get(34855) or sub.get(34867)
                if isinstance(iso, (list, tuple)) and iso:
                    iso = iso[0]
                if iso:
                    try:
                        iv = int(iso)
                        if iv > 0:
                            ex["iso"] = f"ISO {iv}"
                    except Exception:
                        pass
    except Exception:
        pass
    return w, h, ex


def _load_gallery_exif_cache() -> dict:
    global _gallery_exif_mem
    with _gallery_lock:
        if _gallery_exif_mem is not None:
            return _gallery_exif_mem
        idx_file = GALLERY_CACHE_DIR / "exif_index.json"
        try:
            if idx_file.is_file():
                d = json.loads(idx_file.read_text(encoding="utf-8"))
                if isinstance(d, dict):
                    _gallery_exif_mem = d
                    return d
        except Exception:
            pass
        _gallery_exif_mem = {}
        return _gallery_exif_mem


_thumb_ram_lock = threading.Lock()
_thumb_ram_cache: OrderedDict[str, tuple[bytes, str]] = OrderedDict()
_thumb_ram_bytes = 0
_THUMB_RAM_MAX_BYTES = 24 * 1024 * 1024
_THUMB_RAM_MAX_ITEMS = 600

_static_html_lock = threading.Lock()
_static_html_cache: dict[str, dict] = {}

_gallery_scan_lock = threading.Lock()
_gallery_scan_cache: dict | None = None
_GALLERY_SCAN_TTL = 4.0


def _invalidate_gallery_cache() -> None:
    global _gallery_scan_cache
    with _gallery_scan_lock:
        _gallery_scan_cache = None


def _thumb_ram_get(key: str) -> tuple[bytes, str] | None:
    with _thumb_ram_lock:
        val = _thumb_ram_cache.get(key)
        if val is not None:
            _thumb_ram_cache.move_to_end(key)
        return val


def _thumb_ram_put(key: str, data: bytes, ctype: str) -> None:
    global _thumb_ram_bytes
    sz = len(data)
    if sz > 512 * 1024:
        return
    with _thumb_ram_lock:
        old = _thumb_ram_cache.pop(key, None)
        if old is not None:
            _thumb_ram_bytes -= len(old[0])
        _thumb_ram_cache[key] = (data, ctype)
        _thumb_ram_bytes += sz
        while len(_thumb_ram_cache) > _THUMB_RAM_MAX_ITEMS or _thumb_ram_bytes > _THUMB_RAM_MAX_BYTES:
            _, evicted = _thumb_ram_cache.popitem(last=False)
            _thumb_ram_bytes -= len(evicted[0])


def _get_cached_static_html(fp: Path) -> tuple[str, bytes, bytes]:
    st = fp.stat()
    sig = (st.st_mtime_ns, st.st_size)
    k = str(fp)
    with _static_html_lock:
        entry = _static_html_cache.get(k)
        if entry and entry["sig"] == sig:
            return entry["etag"], entry["raw"], entry["gz"]
    raw = fp.read_bytes()
    gz = gzip.compress(raw, compresslevel=6)
    etag = f'W/"{st.st_mtime_ns:x}-{st.st_size:x}"'
    with _static_html_lock:
        _static_html_cache[k] = {"sig": sig, "etag": etag, "raw": raw, "gz": gz}
    return etag, raw, gz


def _save_gallery_exif_cache(cache: dict) -> None:
    with _gallery_lock:
        try:
            GALLERY_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            tmp_idx = GALLERY_CACHE_DIR / "exif_index.json.tmp"
            tmp_idx.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
            os.replace(str(tmp_idx), str(GALLERY_CACHE_DIR / "exif_index.json"))
        except Exception:
            pass
    _invalidate_gallery_cache()


def _load_gallery_meta() -> dict:
    global _gallery_meta_mem
    with _gallery_lock:
        if _gallery_meta_mem is not None:
            return _gallery_meta_mem
        mf = GALLERY_CACHE_DIR / "gallery_meta.json"
        try:
            if mf.is_file():
                d = json.loads(mf.read_text(encoding="utf-8"))
                if isinstance(d, dict):
                    d.setdefault("cover_rel", "")
                    if not isinstance(d.get("items"), dict):
                        d["items"] = {}
                    _gallery_meta_mem = d
                    return d
        except Exception:
            pass
        _gallery_meta_mem = {"cover_rel": "", "items": {}}
        return _gallery_meta_mem


def _save_gallery_meta(meta: dict) -> None:
    with _gallery_lock:
        try:
            GALLERY_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            tmp_m = GALLERY_CACHE_DIR / "gallery_meta.json.tmp"
            tmp_m.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
            os.replace(str(tmp_m), str(GALLERY_CACHE_DIR / "gallery_meta.json"))
        except Exception:
            pass
    _invalidate_gallery_cache()


def _resolve_gallery_photo(raw_rel: str) -> tuple[Path, str]:
    rel = norm_rel(raw_rel)
    if not rel:
        raise ValueError("Empty gallery photo path")
    GALLERY_DIR.mkdir(parents=True, exist_ok=True)
    gal_root = GALLERY_DIR.resolve()
    target = (gal_root / rel).resolve()
    if os.path.commonpath([str(target), str(gal_root)]) != str(gal_root):
        raise PermissionError("Path outside gallery directory")
    return target, rel


def _compute_gallery_vfp(fpath: Path, st=None) -> dict | None:
    """Compute compact aspect-preserving 20px RGB fingerprint (v2) for crop- & tone-resilient ZNCC matching."""
    try:
        from PIL import Image, ImageOps

        if st is None:
            st = fpath.stat()
        src_p = fpath
        for cand_w in (480, 640, 180):
            key = hashlib.sha1(f"{fpath}:{st.st_mtime_ns}:{st.st_size}:{cand_w}".encode("utf-8")).hexdigest()
            thumb_p = GALLERY_CACHE_DIR / f"{key}.webp"
            if thumb_p.is_file():
                src_p = thumb_p
                break
        with Image.open(src_p) as im:
            if src_p == fpath:
                try:
                    if getattr(im, "format", "") == "JPEG":
                        im.draft("RGB", (128, 128))
                except Exception:
                    pass
                im = ImageOps.exif_transpose(im)
            rgb_im = im.convert("RGB")
            ow, oh = rgb_im.size
            sc = 20.0 / max(ow, oh, 1)
            cw = max(8, int(round(ow * sc)))
            ch = max(8, int(round(oh * sc)))
            small = rgb_im.resize((cw, ch), Image.Resampling.BILINEAR)
            b64 = base64.b64encode(small.tobytes()).decode("ascii")
            return {"v": 2, "w": cw, "h": ch, "rgb": b64}
    except Exception:
        return None


def _has_real_exif(ex: dict | None) -> bool:
    if not isinstance(ex, dict):
        return False
    return bool(ex.get("model") or ex.get("focal") or ex.get("fnumber") or ex.get("exposure") or ex.get("iso"))


def _clean_stem_token(name: str) -> str:
    s = Path(name or "").stem.lower().strip()
    s = re.sub(r"\s*\(\d+\)\s*$", "", s).strip()
    s = re.sub(r"[\s_-]*(copy|副本|修图|ps|edit|final|v\d+)+$", "", s, flags=re.I).strip()
    return s


def _vfp2_decode_planes(v: dict) -> tuple[int, int, list[float], list[float], list[float]] | None:
    try:
        cw = int(v.get("w") or 0)
        ch = int(v.get("h") or 0)
        raw = base64.b64decode(v["rgb"])
        n = cw * ch
        if n <= 0 or len(raw) != n * 3:
            return None
        lum_raw = [0.0] * n
        cb = [0.0] * n
        cr = [0.0] * n
        for i in range(n):
            r = raw[i * 3]
            g = raw[i * 3 + 1]
            b = raw[i * 3 + 2]
            lr = 0.2126 * r + 0.7152 * g + 0.0722 * b
            lum_raw[i] = lr
            cb[i] = b - lr
            cr[i] = r - lr
        return cw, ch, lum_raw, cb, cr
    except Exception:
        return None


def _zncc_vec(a: list[float], b: list[float]) -> float:
    n = len(a)
    if n < 8 or n != len(b):
        return 0.0
    ma = sum(a) / n
    mb = sum(b) / n
    da = [x - ma for x in a]
    db = [y - mb for y in b]
    na = math.sqrt(sum(map(mul, da, da)))
    nb = math.sqrt(sum(map(mul, db, db)))
    if na < 1e-5 or nb < 1e-5:
        return 0.0
    v = sum(map(mul, da, db)) / (na * nb)
    return max(-1.0, min(1.0, v))


def _resample_plane_bilinear(plane: list[float], sw: int, sh: int, x0: float, y0: float, rw: float, rh: float, dw: int, dh: int) -> list[float]:
    out = [0.0] * (dw * dh)
    max_x = sw - 1
    max_y = sh - 1
    for r in range(dh):
        fy = y0 + (r + 0.5) * rh / dh - 0.5
        if fy < 0.0:
            fy = 0.0
        elif fy > max_y:
            fy = float(max_y)
        iy0 = int(fy)
        iy1 = iy0 + 1 if iy0 < max_y else max_y
        wy = fy - iy0
        wy0 = 1.0 - wy
        r0 = iy0 * sw
        r1 = iy1 * sw
        rd = r * dw
        for c in range(dw):
            fx = x0 + (c + 0.5) * rw / dw - 0.5
            if fx < 0.0:
                fx = 0.0
            elif fx > max_x:
                fx = float(max_x)
            ix0 = int(fx)
            ix1 = ix0 + 1 if ix0 < max_x else max_x
            wx = fx - ix0
            wx0 = 1.0 - wx
            v0 = plane[r0 + ix0] * wx0 + plane[r0 + ix1] * wx
            v1 = plane[r1 + ix0] * wx0 + plane[r1 + ix1] * wx
            out[rd + c] = v0 * wy0 + v1 * wy
    return out


def _plane_struct_channels(lum_raw: list[float], w: int, h: int) -> tuple[list[float], list[float], list[float]]:
    n = w * h
    lum = [math.sqrt(max(0.0, v) + 4.0) for v in lum_raw]
    gx = [0.0] * n
    gy = [0.0] * n
    for r in range(h):
        ro = r * w
        for c in range(1, w - 1):
            gx[ro + c] = math.asinh((lum_raw[ro + c + 1] - lum_raw[ro + c - 1]) * 0.12)
    for r in range(1, h - 1):
        ru = (r - 1) * w
        rm = r * w
        rd = (r + 1) * w
        for c in range(w):
            gy[rm + c] = math.asinh((lum_raw[rd + c] - lum_raw[ru + c]) * 0.12)
    return lum, gx, gy


def _calibrate_cloud_zncc(raw_val: float) -> int:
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


def _vfp_similarity(v1: dict | None, v2: dict | None, name1: str = "", name2: str = "", w1: int = 0, h1: int = 0, w2: int = 0, h2: int = 0) -> int:
    if not v1 or not v2:
        return 0
    try:
        s1 = _clean_stem_token(name1)
        s2 = _clean_stem_token(name2)
        name_hit = bool(s1 and s2 and (s1 == s2 or (len(s1) >= 5 and len(s2) >= 5 and (s1 in s2 or s2 in s1))))

        if v1.get("v") == 2 and v2.get("v") == 2:
            d1 = _vfp2_decode_planes(v1)
            d2 = _vfp2_decode_planes(v2)
            if not d1 or not d2:
                return 96 if name_hit else 0
            cw1, ch1, lr1, cb1, cr1 = d1
            cw2, ch2, lr2, cb2, cr2 = d2

            gw, gh = (16, 11) if cw1 >= ch1 else (11, 16)
            best_raw = -1.0

            def _eval_pair(a_box, b_box, col_w=0.10, bias=0.0):
                ax, ay, aw, ah = a_box
                bx, by, bw, bh = b_box
                r1 = _resample_plane_bilinear(lr1, cw1, ch1, ax, ay, aw, ah, gw, gh)
                r2 = _resample_plane_bilinear(lr2, cw2, ch2, bx, by, bw, bh, gw, gh)
                l1, gx1, gy1 = _plane_struct_channels(r1, gw, gh)
                l2, gx2, gy2 = _plane_struct_channels(r2, gw, gh)
                pcb1 = _resample_plane_bilinear(cb1, cw1, ch1, ax, ay, aw, ah, gw, gh)
                pcb2 = _resample_plane_bilinear(cb2, cw2, ch2, bx, by, bw, bh, gw, gh)
                pcr1 = _resample_plane_bilinear(cr1, cw1, ch1, ax, ay, aw, ah, gw, gh)
                pcr2 = _resample_plane_bilinear(cr2, cw2, ch2, bx, by, bw, bh, gw, gh)
                zl = _zncc_vec(l1, l2)
                zx = _zncc_vec(gx1, gx2)
                zy = _zncc_vec(gy1, gy2)
                zc = 0.5 * (max(0.0, _zncc_vec(pcb1, pcb2)) + max(0.0, _zncc_vec(pcr1, pcr2)))
                return (0.28 * zl + 0.31 * zx + 0.31 * zy + col_w * zc) + bias

            # 1. Full frame
            best_raw = max(best_raw, _eval_pair((0, 0, cw1, ch1), (0, 0, cw2, ch2)))

            # 2. Aspect-preserving 5-step slide alignment (handles 16:9 <-> 3:2 & vertical crop from landscape!)
            ar1 = cw1 / max(ch1, 1)
            ar2 = cw2 / max(ch2, 1)
            if abs(ar1 - ar2) > 0.08:
                if ar1 > ar2:
                    sub_h = cw2 / ar1
                    for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
                        oy = max(0.0, (ch2 - sub_h) * frac)
                        best_raw = max(best_raw, _eval_pair((0, 0, cw1, ch1), (0, oy, cw2, sub_h)))
                else:
                    sub_w = ch2 * ar1
                    for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
                        ox = max(0.0, (cw2 - sub_w) * frac)
                        best_raw = max(best_raw, _eval_pair((0, 0, cw1, ch1), (ox, 0, sub_w, ch2)))

            # 3. Zoomed-in center 76% crop (either direction)
            best_raw = max(
                best_raw,
                _eval_pair((0, 0, cw1, ch1), (cw2 * 0.12, ch2 * 0.12, cw2 * 0.76, ch2 * 0.76), bias=-0.02),
                _eval_pair((cw1 * 0.12, ch1 * 0.12, cw1 * 0.76, ch1 * 0.76), (0, 0, cw2, ch2), bias=-0.02),
            )

            # 4. Middle horizontal band & bottom-60% band (tolerates sky replacement + fake water reflection)
            if best_raw < 0.60:
                best_raw = max(
                    best_raw,
                    _eval_pair((0, ch1 * 0.22, cw1, ch1 * 0.44), (0, ch2 * 0.22, cw2, ch2 * 0.44), bias=-0.08),
                    _eval_pair((0, ch1 * 0.40, cw1, ch1 * 0.60), (0, ch2 * 0.40, cw2, ch2 * 0.60), bias=-0.07),
                )

            sc = _calibrate_cloud_zncc(best_raw)
            if name_hit:
                sc = max(sc, 96 if s1 == s2 else 92)
            return sc

        # Legacy v1 fallback
        dh_dist = (int(v1["dh"], 16) ^ int(v2["dh"], 16)).bit_count()
        dv_dist = (int(v1["dv"], 16) ^ int(v2["dv"], 16)).bit_count()
        struct_sim = (128.0 - dh_dist - dv_dist) / 128.0
        rgb1 = v1.get("rgb") or []
        rgb2 = v2.get("rgb") or []
        color_sim = (1.0 - (sum(abs(a - b) for a, b in zip(rgb1, rgb2)) / (48.0 * 255.0))) if (len(rgb1) == 48 and len(rgb2) == 48) else struct_sim
        score = struct_sim * 0.68 + color_sim * 0.32
        if name_hit:
            score += 0.18
        return max(0, min(100, int(round(score * 100))))
    except Exception:
        return 0


def _ensure_gallery_vfps(photos: list[dict], only_rels: set[str] | None = None) -> dict[str, dict]:
    gal_root = GALLERY_DIR.resolve()
    vfps: dict[str, dict] = {}
    dirty = False
    with _gallery_lock:
        cache = _load_gallery_exif_cache()
        for p in photos:
            rel = p["rel"]
            if only_rels is not None and rel not in only_rels:
                continue
            c = cache.get(rel)
            if isinstance(c, dict) and isinstance(c.get("vfp"), dict) and c["vfp"].get("v") == 2 and c["vfp"].get("rgb"):
                vfps[rel] = c["vfp"]
                continue
            fp = gal_root / rel
            if not fp.is_file():
                continue
            try:
                st = fp.stat()
            except OSError:
                continue
            vfp = _compute_gallery_vfp(fp, st)
            if vfp:
                vfps[rel] = vfp
                if isinstance(c, dict):
                    c["vfp"] = vfp
                    dirty = True
        if dirty:
            _save_gallery_exif_cache(cache)
    return vfps


def _find_similar_exif_matches(target_rel: str, limit: int = 6) -> list[dict]:
    scan = _scan_gallery()
    photos = scan.get("photos") or []
    by_rel = {p["rel"]: p for p in photos}
    tgt = by_rel.get(target_rel)
    if not tgt:
        return []
    exif_photos = [p for p in photos if p["rel"] != target_rel and _has_real_exif(p.get("exif"))]
    if not exif_photos:
        return []
    need_rels = {target_rel} | {p["rel"] for p in exif_photos}
    vfps = _ensure_gallery_vfps(photos, need_rels)
    tv = vfps.get(target_rel)
    if not tv:
        return []
    scored = []
    for p in exif_photos:
        sc = _vfp_similarity(
            tv, vfps.get(p["rel"]),
            tgt["name"], p["name"],
            tgt.get("width", 0), tgt.get("height", 0),
            p.get("width", 0), p.get("height", 0),
        )
        tag = "🎯 精准同图" if sc >= 85 else ("✨ 高度相似" if sc >= 70 else ("📷 场景相近" if sc >= 52 else "⚠️ 弱参考"))
        scored.append({
            "rel": p["rel"],
            "name": p["name"],
            "album": p["album"],
            "mtime": p["mtime"],
            "size": p["size"],
            "score": sc,
            "tag": tag,
            "exif": p.get("exif") or {},
        })
    scored.sort(key=lambda x: x["score"], reverse=True)
    # Prefer confident hits (>=52%); if none pass, still return top 3 honestly labeled as 弱参考
    good = [x for x in scored if x["score"] >= 52]
    lim = max(1, min(int(limit or 6), 20))
    return (good if good else scored[:3])[:lim]


_thumb_decode_sem = threading.Semaphore(2)
_thumb_inflight_guard = threading.Lock()
_thumb_inflight_locks: dict[str, threading.Lock] = {}


def _quantize_gallery_w(width: int) -> int:
    w = int(width or 480)
    if w <= 220:
        return 180
    if w <= 680:
        return 480
    if w <= 1350:
        return 1280
    if w <= 1900:
        return 1800
    if w <= 2400:
        return 2048
    return 3200


def _build_gallery_thumb(fpath: Path, width: int) -> tuple[bytes, str]:
    w_clamped = _quantize_gallery_w(width)
    st = fpath.stat()
    key = hashlib.sha1(f"{fpath}:{st.st_mtime_ns}:{st.st_size}:{w_clamped}".encode("utf-8")).hexdigest()
    ram_hit = _thumb_ram_get(key)
    if ram_hit is not None:
        return ram_hit
    GALLERY_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cached = GALLERY_CACHE_DIR / f"{key}.webp"
    if cached.is_file() and cached.stat().st_size > 0:
        data = cached.read_bytes()
        _thumb_ram_put(key, data, "image/webp")
        return data, "image/webp"

    # Singleflight per key: identical concurrent requests wait once instead of double-decoding giant PNGs
    with _thumb_inflight_guard:
        klock = _thumb_inflight_locks.get(key)
        if klock is None:
            klock = threading.Lock()
            _thumb_inflight_locks[key] = klock

    with klock:
        ram_hit = _thumb_ram_get(key)
        if ram_hit is not None:
            return ram_hit
        if cached.is_file() and cached.stat().st_size > 0:
            data = cached.read_bytes()
            _thumb_ram_put(key, data, "image/webp")
            return data, "image/webp"
        try:
            with _thumb_decode_sem:
                from PIL import Image, ImageOps

                is_raw = fpath.suffix.lower() in RAW_IMAGE_EXTS
                raw_ori = 1
                if is_raw:
                    jpg_bytes, raw_ori = _read_raw_embedded_jpeg(fpath)
                    if not jpg_bytes:
                        raise RuntimeError("No embedded RAW preview")
                    im_ctx = Image.open(io.BytesIO(jpg_bytes))
                else:
                    im_ctx = Image.open(fpath)

                with im_ctx as im:
                    try:
                        if getattr(im, "format", "") == "JPEG":
                            draft_dim = w_clamped if w_clamped <= 480 else w_clamped * 2
                            im.draft("RGB", (draft_dim, draft_dim))
                    except Exception:
                        pass
                    j_ex = im.getexif()
                    j_ori = int(j_ex.get(274, 1)) if j_ex else 1
                    if j_ori != 1:
                        im = ImageOps.exif_transpose(im)
                    elif is_raw and raw_ori != 1:
                        im = _apply_pil_orientation(im, raw_ori)
                    if im.mode not in ("RGB", "RGBA"):
                        im = im.convert("RGB")
                    if im.width > w_clamped or im.height > w_clamped:
                        resample = Image.Resampling.BICUBIC if w_clamped <= 480 else Image.Resampling.LANCZOS
                        im.thumbnail((w_clamped, w_clamped), resample)
                    buf = io.BytesIO()
                    q = 74 if w_clamped <= 240 else (78 if w_clamped <= 520 else (92 if w_clamped > 2400 else 83))
                    im.save(buf, format="WEBP", quality=q, method=1)
                    out = buf.getvalue()
            try:
                tmp_p = GALLERY_CACHE_DIR / f"{key}_{secrets.token_hex(4)}.tmp"
                tmp_p.write_bytes(out)
                os.replace(str(tmp_p), str(cached))
                _maybe_prune_gallery_thumb_cache_async()
            except OSError:
                pass
            _thumb_ram_put(key, out, "image/webp")
            return out, "image/webp"
        except Exception:
            ctype = mimetypes.guess_type(str(fpath))[0] or "image/jpeg"
            return fpath.read_bytes(), ctype
        finally:
            with _thumb_inflight_guard:
                if _thumb_inflight_locks.get(key) is klock and len(_thumb_inflight_locks) > 512:
                    _thumb_inflight_locks.pop(key, None)


GALLERY_THUMB_MAX_BYTES = 1500 * 1024 * 1024
GALLERY_THUMB_TARGET_BYTES = 1100 * 1024 * 1024
_thumb_prune_lock = threading.Lock()
_thumb_prune_last_ts = 0.0
_thumb_prune_running = False


def _maybe_prune_gallery_thumb_cache_async() -> None:
    """Prune oldest .webp thumbnails only when cache exceeds 1.5 GB (never touches originals or metadata)."""
    global _thumb_prune_last_ts, _thumb_prune_running
    now = time.time()
    with _thumb_prune_lock:
        if _thumb_prune_running or (now - _thumb_prune_last_ts) < 1800:
            return
        _thumb_prune_running = True
        _thumb_prune_last_ts = now

    def _worker() -> None:
        global _thumb_prune_running
        try:
            if not GALLERY_CACHE_DIR.is_dir():
                return
            entries: list[tuple[float, int, Path]] = []
            total = 0
            for fp in GALLERY_CACHE_DIR.iterdir():
                if not fp.is_file() or fp.suffix.lower() != ".webp":
                    continue
                try:
                    st = fp.stat()
                    total += st.st_size
                    entries.append((max(st.st_atime, st.st_mtime), st.st_size, fp))
                except OSError:
                    pass
            if total <= GALLERY_THUMB_MAX_BYTES:
                return
            entries.sort(key=lambda x: x[0])
            for _, sz, fp in entries:
                if total <= GALLERY_THUMB_TARGET_BYTES:
                    break
                try:
                    fp.unlink(missing_ok=True)
                    total -= sz
                except OSError:
                    pass
        except Exception:
            pass
        finally:
            with _thumb_prune_lock:
                _thumb_prune_running = False

    threading.Thread(target=_worker, daemon=True).start()


def _prewarm_gallery_files(paths: list[Path]) -> None:
    """Bounded single-worker background prewarm so concurrent uploads never choke 2-core CPU."""
    global _prewarm_running
    valid = [fp for fp in paths if fp.suffix.lower() in GALLERY_IMAGE_EXTS]
    if not valid:
        return

    def _worker():
        global _prewarm_running
        gal_root = GALLERY_DIR.resolve()
        while True:
            with _prewarm_lock:
                if not _prewarm_queue:
                    _prewarm_running = False
                    return
                fp = _prewarm_queue.pop(0)
            try:
                if not fp.is_file():
                    continue
                _build_gallery_thumb(fp, 480)
                _build_gallery_thumb(fp, 180)
                st = fp.stat()
                rel = fp.resolve().relative_to(gal_root).as_posix()
                w, h, ex = _extract_gallery_meta(fp)
                with _gallery_lock:
                    cache = _load_gallery_exif_cache()
                    cache[rel] = {"v": 3, "mtime": st.st_mtime_ns, "size": st.st_size, "w": w, "h": h, "exif": ex}
                    _save_gallery_exif_cache(cache)
            except Exception:
                pass

    with _prewarm_lock:
        _prewarm_queue.extend(valid)
        if not _prewarm_running:
            _prewarm_running = True
            threading.Thread(target=_worker, daemon=True).start()


def _prewarm_missing_gallery_thumbs_async() -> None:
    """Gentle one-time startup prewarm for 480px/180px cached thumbs so first mobile load is 100% cache hit."""
    def _runner():
        time.sleep(2.0)
        try:
            if not GALLERY_DIR.is_dir():
                return
            gal_root = GALLERY_DIR.resolve()
            for cur_dir, dirnames, filenames in os.walk(gal_root):
                dirnames[:] = [d for d in sorted(dirnames) if not d.startswith(".")]
                cur_p = Path(cur_dir)
                for fname in filenames:
                    if fname.startswith("."):
                        continue
                    fp = cur_p / fname
                    if fp.suffix.lower() not in GALLERY_IMAGE_EXTS:
                        continue
                    try:
                        st = fp.stat()
                        for w_t in (480, 180):
                            key = hashlib.sha1(f"{fp}:{st.st_mtime_ns}:{st.st_size}:{w_t}".encode("utf-8")).hexdigest()
                            if not (GALLERY_CACHE_DIR / f"{key}.webp").is_file():
                                _build_gallery_thumb(fp, w_t)
                                time.sleep(0.02)
                    except Exception:
                        pass
        except Exception:
            pass

    threading.Thread(target=_runner, daemon=True).start()


def _scan_gallery() -> dict:
    GALLERY_DIR.mkdir(parents=True, exist_ok=True)
    gal_root = GALLERY_DIR.resolve()
    cache = _load_gallery_exif_cache()
    meta = _load_gallery_meta()
    meta_items = meta.get("items") or {}
    dirty = False
    photos = []
    albums_set = set()
    for cur_dir, dirnames, filenames in os.walk(gal_root):
        dirnames[:] = [d for d in sorted(dirnames) if not d.startswith(".")]
        cur_p = Path(cur_dir)
        rel_dir = cur_p.relative_to(gal_root).as_posix()
        album = "默认画廊" if rel_dir == "." else rel_dir.split("/")[0]
        for fname in filenames:
            if fname.startswith("."):
                continue
            ext = Path(fname).suffix.lower()
            if ext not in GALLERY_IMAGE_EXTS:
                continue
            fp = cur_p / fname
            try:
                st = fp.stat()
            except OSError:
                continue
            rel = fp.relative_to(gal_root).as_posix()
            albums_set.add(album)
            c = cache.get(rel)
            if not (isinstance(c, dict) and c.get("v") == 3 and c.get("mtime") == st.st_mtime_ns and c.get("size") == st.st_size):
                w, h, ex = _extract_gallery_meta(fp)
                c = {"v": 3, "mtime": st.st_mtime_ns, "size": st.st_size, "w": w, "h": h, "exif": ex}
                cache[rel] = c
                dirty = True
            ex = dict(c.get("exif") or {})
            um = meta_items.get(rel) if isinstance(meta_items.get(rel), dict) else {}
            cex = um.get("custom_exif") if isinstance(um.get("custom_exif"), dict) else {}
            for ck, cv in cex.items():
                if cv:
                    if ck == "taken_at":
                        ex[ck] = _normalize_exif_date(cv)
                    elif ck == "taken_time":
                        ex[ck] = _normalize_exif_time(cv)
                    else:
                        ex[ck] = cv
            if cex.get("focal"):
                fm = re.search(r"([\d.]+)", str(cex["focal"]))
                if fm:
                    try:
                        ex["focal_mm"] = round(float(fm.group(1)), 1)
                    except ValueError:
                        pass
            if cex.get("taken_at") and not cex.get("taken_full"):
                nd = _normalize_exif_date(cex["taken_at"])
                nt = _normalize_exif_time(cex.get("taken_time") or "") or "00:00"
                ex["taken_full"] = f"{nd} {nt}:00"
            sort_key = (ex.get("taken_full") or ex.get("taken_at") or "", int(st.st_mtime))
            photos.append({
                "rel": rel,
                "name": fname,
                "title": Path(fname).stem,
                "ext": ext,
                "is_raw": ext in RAW_IMAGE_EXTS,
                "album": album,
                "size": int(st.st_size),
                "mtime": int(st.st_mtime),
                "width": int(c.get("w") or 0),
                "height": int(c.get("h") or 0),
                "starred": bool(um.get("starred")),
                "caption": str(um.get("caption") or ""),
                "location": str(um.get("location") or ""),
                "custom_exif": cex,
                "exif": ex,
                "_sort": sort_key,
            })
    if dirty:
        _save_gallery_exif_cache(cache)
    photos.sort(key=lambda x: x["_sort"], reverse=True)
    for p in photos:
        p.pop("_sort", None)
    albums = sorted(albums_set, key=lambda a: (a == "默认画廊", a))
    cfg = load_cfg()
    return {
        "ok": True,
        "site_name": str(cfg.get("site_name") or "PC Mobile Drive"),
        "cover_rel": str(meta.get("cover_rel") or ""),
        "albums": albums,
        "photos": photos,
    }


def _scan_gallery_cached() -> dict:
    """Return cached gallery scan + pre-encoded raw/gzip bytes + ETag (4s TTL, instantly invalidated on mutations)."""
    global _gallery_scan_cache
    now = time.monotonic()
    with _gallery_scan_lock:
        entry = _gallery_scan_cache
        if entry is not None and (now - entry["ts"]) < _GALLERY_SCAN_TTL:
            return entry
    data = _scan_gallery()
    raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
    gz = gzip.compress(raw, compresslevel=5)
    etag = f'W/"{hashlib.sha1(raw).hexdigest()[:16]}"'
    entry = {"ts": time.monotonic(), "data": data, "raw": raw, "gz": gz, "etag": etag}
    with _gallery_scan_lock:
        _gallery_scan_cache = entry
    return entry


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

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".svg", ".heic", ".ico", ".avif"} | RAW_IMAGE_EXTS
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
CLIPBOARD_IMG_PATH = WEB_DIR / "cloud_clipboard.png"
MAX_CLIPBOARD_IMG_BYTES = 20 * 1024 * 1024
TRASH_DIR = ROOT / ".trash"
TRASH_INDEX_PATH = TRASH_DIR / "index.json"
TRASH_EXPIRE_SECONDS = 7 * 24 * 3600
_trash_lock = threading.RLock()
_last_trash_purge_ts = 0.0


def _validate_trash_id(tid: str) -> str:
    s = (tid or "").strip().lower()
    if not re.fullmatch(r"[0-9]{9,14}_[0-9a-f]{8}", s):
        raise ValueError("无效的回收站项目 ID")
    return s


def _calc_path_size_fast(p: Path) -> int:
    try:
        if p.is_file() or p.is_symlink():
            return int(p.stat().st_size)
        tot = 0
        cnt = 0
        for root_s, _, files in os.walk(p):
            for fn in files:
                cnt += 1
                if cnt > 2000:
                    return tot
                try:
                    tot += int((Path(root_s) / fn).stat().st_size)
                except OSError:
                    pass
        return tot
    except OSError:
        return 0


def _load_trash_index() -> list[dict]:
    if not TRASH_INDEX_PATH.is_file():
        return []
    try:
        d = json.loads(TRASH_INDEX_PATH.read_text(encoding="utf-8"))
        items = d.get("items") if isinstance(d, dict) else d
        return [x for x in items if isinstance(x, dict) and x.get("id")] if isinstance(items, list) else []
    except Exception:
        return []


def _save_trash_index(items: list[dict]) -> None:
    TRASH_DIR.mkdir(parents=True, exist_ok=True)
    tmp = TRASH_DIR / "index.json.tmp"
    tmp.write_text(json.dumps({"items": items}, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(TRASH_INDEX_PATH))


def _remove_fs_entry(p: Path) -> None:
    if not p.exists() and not p.is_symlink():
        return
    if p.is_dir() and not p.is_symlink():
        shutil.rmtree(p, ignore_errors=True)
    else:
        try:
            p.unlink()
        except OSError:
            pass


def _purge_expired_trash(force: bool = False) -> int:
    global _last_trash_purge_ts
    now = time.time()
    if not force and (now - _last_trash_purge_ts) < 600:
        return 0
    with _trash_lock:
        _last_trash_purge_ts = now
        items = _load_trash_index()
        kept: list[dict] = []
        purged = 0
        changed = False
        for it in items:
            tid = str(it.get("id") or "")
            try:
                _validate_trash_id(tid)
            except ValueError:
                changed = True
                continue
            payload = TRASH_DIR / tid
            del_at = float(it.get("deleted_at") or 0)
            if not payload.exists() and not payload.is_symlink():
                changed = True
                continue
            if del_at > 0 and (now - del_at) > TRASH_EXPIRE_SECONDS:
                _remove_fs_entry(payload)
                purged += 1
                changed = True
                continue
            kept.append(it)
        if changed:
            _save_trash_index(kept)
        return purged


def _move_to_cloud_trash(
    src: Path,
    orig_rel: str,
    gallery_rel: str = "",
    gallery_meta_item: dict | None = None,
    was_cover: bool = False,
) -> dict:
    with _trash_lock:
        TRASH_DIR.mkdir(parents=True, exist_ok=True)
        now_i = int(time.time())
        tid = f"{now_i}_{secrets.token_hex(4)}"
        dest = TRASH_DIR / tid
        is_dir = src.is_dir()
        sz = _calc_path_size_fast(src)
        shutil.move(str(src), str(dest))
        rec = {
            "id": tid,
            "name": src.name,
            "orig_rel": orig_rel.strip("/"),
            "is_dir": is_dir,
            "is_gallery": bool(gallery_rel or orig_rel.startswith("摄影画廊/")),
            "gallery_rel": gallery_rel,
            "gallery_meta": gallery_meta_item if isinstance(gallery_meta_item, dict) and gallery_meta_item else None,
            "was_cover": bool(was_cover),
            "size": sz,
            "deleted_at": now_i,
        }
        items = _load_trash_index()
        items.insert(0, rec)
        _save_trash_index(items)
        return rec


def _list_cloud_trash() -> dict:
    _purge_expired_trash(force=True)
    now = int(time.time())
    with _trash_lock:
        items = _load_trash_index()
    out: list[dict] = []
    tot_bytes = 0
    for it in items:
        del_at = int(it.get("deleted_at") or now)
        exp_at = del_at + TRASH_EXPIRE_SECONDS
        rem_sec = max(0, exp_at - now)
        days_left = max(1, int((rem_sec + 86399) // 86400)) if rem_sec > 0 else 0
        sz = int(it.get("size") or 0)
        tot_bytes += sz
        out.append({
            "id": it["id"],
            "name": it.get("name") or it["id"],
            "orig_rel": it.get("orig_rel") or "",
            "is_dir": bool(it.get("is_dir")),
            "is_gallery": bool(it.get("is_gallery")),
            "has_gallery_meta": bool(it.get("gallery_meta")),
            "size": sz,
            "deleted_at": del_at,
            "expires_at": exp_at,
            "days_left": days_left,
        })
    return {
        "ok": True,
        "items": out,
        "total_count": len(out),
        "total_bytes": tot_bytes,
        "retention_days": 7,
    }


def _restore_cloud_trash(ids: list[str]) -> dict:
    restored: list[dict] = []
    failed: list[str] = []
    gal_touched = False
    id_set = set()
    for raw_id in (ids or [])[:200]:
        try:
            id_set.add(_validate_trash_id(str(raw_id)))
        except ValueError:
            failed.append(f"{raw_id}（无效 ID）")
    if not id_set:
        return {"ok": True, "restored": [], "failed": failed}

    with _trash_lock:
        items = _load_trash_index()
        remaining: list[dict] = []
        for it in items:
            tid = str(it.get("id") or "")
            if tid not in id_set:
                remaining.append(it)
                continue
            payload = TRASH_DIR / tid
            if not payload.exists() and not payload.is_symlink():
                failed.append(f"{it.get('name') or tid}（文件已不存在）")
                continue
            orig_rel = str(it.get("orig_rel") or it.get("name") or tid).strip("/")
            try:
                target, clean_rel = resolve_path(orig_rel)
                if not clean_rel or target.resolve() == ROOT:
                    raise ValueError("无效还原路径")
                target.parent.mkdir(parents=True, exist_ok=True)
                final_target = target
                final_rel = clean_rel
                if final_target.exists():
                    stem = target.stem if not it.get("is_dir") else target.name
                    suf = target.suffix if not it.get("is_dir") else ""
                    idx = 1
                    while final_target.exists():
                        cand_name = f"{stem} (已还原 {idx}){suf}"
                        final_target = target.parent / cand_name
                        idx += 1
                    final_rel = str(final_target.relative_to(ROOT)).replace("\\", "/")
                shutil.move(str(payload), str(final_target))
                if it.get("is_gallery") or final_rel.startswith("摄影画廊/"):
                    gal_touched = True
                    g_rel = final_rel[len("摄影画廊/"):] if final_rel.startswith("摄影画廊/") else str(it.get("gallery_rel") or "")
                    g_meta = it.get("gallery_meta")
                    if g_rel and (isinstance(g_meta, dict) or it.get("was_cover")):
                        with _gallery_lock:
                            meta = _load_gallery_meta()
                            if isinstance(g_meta, dict) and g_meta:
                                meta.setdefault("items", {})[g_rel] = g_meta
                            if it.get("was_cover") and not meta.get("cover_rel"):
                                meta["cover_rel"] = g_rel
                            _save_gallery_meta(meta)
                restored.append({"id": tid, "name": final_target.name, "rel": final_rel, "is_gallery": bool(it.get("is_gallery"))})
            except Exception as e:
                failed.append(f"{it.get('name') or tid}（{e}）")
                remaining.append(it)
        _save_trash_index(remaining)
    if gal_touched:
        _invalidate_gallery_cache()
    if restored:
        _record_activity("manage", f"云端回收站还原 {len(restored)} 项", "cloud://", path="cloud://")
    return {"ok": True, "restored": restored, "failed": failed}


def _purge_cloud_trash(ids: list[str], empty_all: bool = False) -> dict:
    purged = 0
    with _trash_lock:
        items = _load_trash_index()
        if empty_all:
            for it in items:
                tid = str(it.get("id") or "")
                try:
                    _validate_trash_id(tid)
                    _remove_fs_entry(TRASH_DIR / tid)
                    purged += 1
                except ValueError:
                    pass
            # Also sweep any orphaned files inside .trash
            if TRASH_DIR.is_dir():
                for child in TRASH_DIR.iterdir():
                    if child.name in ("index.json", "index.json.tmp"):
                        continue
                    _remove_fs_entry(child)
            _save_trash_index([])
        else:
            id_set = set()
            for raw_id in (ids or [])[:200]:
                try:
                    id_set.add(_validate_trash_id(str(raw_id)))
                except ValueError:
                    pass
            remaining: list[dict] = []
            for it in items:
                tid = str(it.get("id") or "")
                if tid in id_set:
                    _remove_fs_entry(TRASH_DIR / tid)
                    purged += 1
                else:
                    remaining.append(it)
            _save_trash_index(remaining)
    if purged:
        _record_activity("manage", f"彻底清空云端回收站 {purged} 项", "cloud://", path="cloud://")
    return {"ok": True, "purged": purged}


def _read_cloud_clipboard_state() -> dict:
    data = {}
    if CLIPBOARD_PATH.is_file():
        try:
            d = json.loads(CLIPBOARD_PATH.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                data = d
        except Exception:
            data = {}
    txt = str(data.get("text") or "")
    has_img = CLIPBOARD_IMG_PATH.is_file() and CLIPBOARD_IMG_PATH.stat().st_size > 0
    img_seq = int(CLIPBOARD_IMG_PATH.stat().st_mtime_ns // 1_000_000) if has_img else 0
    img_size = int(CLIPBOARD_IMG_PATH.stat().st_size) if has_img else 0
    return {
        "ok": True,
        "text": txt,
        "length": len(txt),
        "has_image": has_img,
        "image_seq": img_seq,
        "image_w": int(data.get("img_w") or 0) if has_img else 0,
        "image_h": int(data.get("img_h") or 0) if has_img else 0,
        "image_size": img_size,
        "source": "cloud",
    }


def _save_cloud_clipboard_image(raw_bytes: bytes) -> dict:
    from PIL import Image, ImageOps

    if not raw_bytes or len(raw_bytes) > MAX_CLIPBOARD_IMG_BYTES:
        raise ValueError("图片为空或超过 20MB 限制")
    with Image.open(io.BytesIO(raw_bytes)) as im:
        im = ImageOps.exif_transpose(im)
        if max(im.size) > 3200:
            im.thumbnail((3200, 3200), Image.Resampling.LANCZOS)
        w, h = im.size
        if im.mode not in ("RGB", "RGBA"):
            im = im.convert("RGBA" if "A" in im.getbands() else "RGB")
        buf = io.BytesIO()
        im.save(buf, format="PNG", optimize=True)
        out_bytes = buf.getvalue()
    CLIPBOARD_IMG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_p = CLIPBOARD_IMG_PATH.with_suffix(".png.tmp")
    tmp_p.write_bytes(out_bytes)
    os.replace(str(tmp_p), str(CLIPBOARD_IMG_PATH))
    ts_i = int(time.time())
    CLIPBOARD_PATH.write_text(
        json.dumps({"text": "", "ts": ts_i, "img_w": w, "img_h": h, "img_size": len(out_bytes)}, ensure_ascii=False),
        encoding="utf-8",
    )
    seq = int(CLIPBOARD_IMG_PATH.stat().st_mtime_ns // 1_000_000)
    return {"ok": True, "width": w, "height": h, "size": len(out_bytes), "image_seq": seq, "source": "cloud"}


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


def _safe_filename(raw_name: str) -> str:
    orig = Path(raw_name or "upload.bin").name
    safe = "".join("_" if c in '\\/:*?"<>|' else c for c in orig).strip()
    if not safe or safe in (".", ".."):
        safe = "upload.bin"
    return safe


def _unique_dest(parent: Path, raw_name: str) -> Path:
    safe = _safe_filename(raw_name)
    stem, suf = Path(safe).stem, Path(safe).suffix
    dest = parent / safe
    c = 1
    while dest.exists():
        dest = parent / f"{stem} ({c}){suf}"
        c += 1
    return dest


def _prepare_gallery_dest(dest_dir: Path, raw_name: str, overwrite: bool, replace_rel: str = "") -> tuple[Path, bool, list[str]]:
    """Return (dest_path, was_overwritten, stale_rels_to_purge) for gallery uploads."""
    safe = _safe_filename(raw_name)
    if not overwrite:
        return _unique_dest(dest_dir, safe), False, []
    gal_root = GALLERY_DIR.resolve()
    dest_dir_res = dest_dir.resolve()
    stale_rels: list[str] = []
    overwritten = False

    # If caller specified an exact existing photo rel in the same album directory, remove it cleanly
    if replace_rel:
        try:
            old_p, old_rel = _resolve_gallery_photo(replace_rel)
            if old_p.is_file() and old_p.parent.resolve() == dest_dir_res:
                stale_rels.append(old_rel)
                overwritten = True
                if old_p.name != safe:
                    old_p.unlink(missing_ok=True)
        except Exception:
            pass

    # Also remove any case-insensitive collision inside dest_dir (Linux is case-sensitive)
    low = safe.lower()
    try:
        for existing in dest_dir.iterdir():
            if existing.is_file() and existing.name.lower() == low:
                try:
                    stale_rels.append(existing.resolve().relative_to(gal_root).as_posix())
                except Exception:
                    pass
                overwritten = True
                if existing.name != safe:
                    existing.unlink(missing_ok=True)
    except OSError:
        pass

    dest = dest_dir / safe
    if dest.exists() and dest.is_file():
        overwritten = True
        try:
            stale_rels.append(dest.resolve().relative_to(gal_root).as_posix())
        except Exception:
            pass
    return dest, overwritten, stale_rels


def _purge_gallery_exif_rels(rels: list[str]) -> None:
    if not rels:
        return
    with _gallery_lock:
        cache = _load_gallery_exif_cache()
        dirty = False
        for r in rels:
            if r in cache:
                cache.pop(r, None)
                dirty = True
        if dirty:
            _save_gallery_exif_cache(cache)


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


def _parse_multipart_stream(rfile, content_length: int, boundary: bytes, tmp_dir: Path | None = None):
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
            mk_dir = str(tmp_dir) if tmp_dir is not None else None
            fd, tmp_path_s = tempfile.mkstemp(prefix=".cfs_up_", dir=mk_dir)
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
    disable_nagle_algorithm = True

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
        use_gzip = False
        ct_low = (content_type or "").lower()
        if (
            len(body) >= 1024
            and (ct_low.startswith("text/") or "json" in ct_low)
            and "gzip" in (self.headers.get("Accept-Encoding") or "").lower()
        ):
            body = gzip.compress(body, compresslevel=5)
            use_gzip = True
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if use_gzip:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "same-origin")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _send_precompressed(
        self,
        raw: bytes,
        gz: bytes,
        content_type: str,
        etag: str,
        cache_control: str = "no-cache",
    ) -> None:
        inm = (self.headers.get("If-None-Match") or "").strip()
        if etag and inm == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", cache_control)
            self.send_header("Vary", "Accept-Encoding")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        use_gzip = "gzip" in (self.headers.get("Accept-Encoding") or "").lower()
        body = gz if use_gzip else raw
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if use_gzip:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Vary", "Accept-Encoding")
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "same-origin")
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
            etag, raw, gz = _get_cached_static_html(idx)
            self._send_precompressed(raw, gz, "text/html; charset=utf-8", etag, "no-cache")
            return

        if path_only in ("/gallery", "/gallery/"):
            gal = WEB_DIR / "gallery.html"
            if not gal.is_file():
                self._send_json(404, {"detail": "暗房画廊页面尚未同步"})
                return
            etag, raw, gz = _get_cached_static_html(gal)
            self._send_precompressed(raw, gz, "text/html; charset=utf-8", etag, "no-cache")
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

        if path_only == "/sw.js":
            self._send_bytes(
                200,
                SW_JS_BYTES,
                "application/javascript; charset=utf-8",
                {"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
            )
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
            if path_only in ("/api/pc-gallery-sync/config", "/api/pc-gallery-sync/find-original", "/api/pc-gallery-sync/sd-scan", "/api/pc-gallery-sync/sd-status"):
                self._send_json(200, {"ok": True, "pc_online": False, "matches": [], "sources": [], "running": False})
                return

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
                w = int(qget("w", "640") or "640")
                cc = "private, max-age=604800, immutable" if qget("v") else "private, max-age=86400"
                if ext != ".svg" and (ext in RAW_IMAGE_EXTS or target.stat().st_size > 60 * 1024):
                    data, ctype = _build_gallery_thumb(target, w)
                    self._send_bytes(200, data, ctype, {"Cache-Control": cc})
                    return
                ctype = mimetypes.guess_type(str(target))[0] or "image/jpeg"
                hdrs = {"Cache-Control": cc}
                is_danger, _ = _is_dangerous_inline(target.name, ctype)
                if is_danger:
                    hdrs["Content-Security-Policy"] = "sandbox; default-src 'none'; style-src 'unsafe-inline'"
                self._send_bytes(200, target.read_bytes(), ctype, hdrs)
                return

            if path_only == "/api/gallery/list":
                entry = _scan_gallery_cached()
                self._send_precompressed(entry["raw"], entry["gz"], "application/json; charset=utf-8", entry["etag"], "no-cache")
                return

            if path_only == "/api/gallery/similar":
                _, rel = _resolve_gallery_photo(qget("path"))
                lim = int(qget("limit", "6") or "6")
                matches = _find_similar_exif_matches(rel, lim)
                self._send_json(200, {"ok": True, "path": rel, "matches": matches})
                return

            if path_only == "/api/gallery/thumb":
                target, _ = _resolve_gallery_photo(qget("path"))
                if not target.is_file():
                    self._send_json(404, {"detail": "照片不存在"})
                    return
                w = int(qget("w", "640") or "640")
                data, ctype = _build_gallery_thumb(target, w)
                self._send_bytes(200, data, ctype, {"Cache-Control": "private, max-age=604800, immutable"})
                return

            if path_only == "/api/gallery/raw":
                target, _ = _resolve_gallery_photo(qget("path"))
                if not target.is_file():
                    self._send_json(404, {"detail": "照片不存在"})
                    return
                ctype = mimetypes.guess_type(str(target))[0] or "image/jpeg"
                download = qget("download", "1") == "1"
                is_danger, force_attach = _is_dangerous_inline(target.name, ctype)
                size = target.stat().st_size
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Disposition", _content_disposition(target.name, download or force_attach))
                self.send_header("Cache-Control", "private, max-age=3600")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "same-origin")
                if is_danger:
                    self.send_header("Content-Security-Policy", "sandbox; default-src 'none'; style-src 'unsafe-inline'")
                self.send_header("Content-Length", str(size))
                self.end_headers()
                if size > 0:
                    with target.open("rb") as f:
                        while True:
                            chunk = f.read(256 * 1024)
                            if not chunk:
                                break
                            self.wfile.write(chunk)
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

            if path_only.startswith("/api/download-zip/") or path_only.startswith("/api/gallery/zip/"):
                _cleanup_expired_zips()
                tok = (
                    path_only.split("/api/gallery/zip/", 1)[1]
                    if path_only.startswith("/api/gallery/zip/")
                    else path_only.split("/api/download-zip/", 1)[1]
                ).strip()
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
                self._send_json(200, _read_cloud_clipboard_state())
                return

            if path_only == "/api/clipboard/image":
                if not CLIPBOARD_IMG_PATH.is_file():
                    self._send_json(404, {"detail": "云端剪贴板当前没有图片"})
                    return
                raw = CLIPBOARD_IMG_PATH.read_bytes()
                self._send_bytes(200, raw, "image/png", {"Cache-Control": "no-store"})
                return

            if path_only == "/api/cloud/trash":
                self._send_json(200, _list_cloud_trash())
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

            if path_only == "/api/gallery/upload":
                ctype = self.headers.get("Content-Type") or ""
                clen = int(self.headers.get("Content-Length") or "0")
                if not ctype.lower().startswith("multipart/form-data"):
                    self._send_json(400, {"detail": "请使用 multipart/form-data 上传照片"})
                    return
                m = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', ctype)
                if not m:
                    self._send_json(400, {"detail": "无效的上传请求"})
                    return
                boundary = (m.group(1) or m.group(2)).encode("latin1")
                album = ""
                overwrite_flag = False
                replace_rel = ""
                GALLERY_DIR.mkdir(parents=True, exist_ok=True)
                tmp_files: list[tuple[str, Path]] = []
                try:
                    for field_name, fname, val in _parse_multipart_stream(self.rfile, clen, boundary, tmp_dir=GALLERY_DIR):
                        if fname is None:
                            if field_name == "album":
                                album = val.strip()
                            elif field_name == "overwrite":
                                overwrite_flag = val.strip().lower() in ("1", "true", "yes")
                            elif field_name == "replace_rel":
                                replace_rel = val.strip()
                        else:
                            tmp_files.append((fname, val))
                    clean_album = "".join("_" if c in '\\/:*?"<>|' else c for c in album).strip().strip(".")
                    dest_dir = (GALLERY_DIR / clean_album) if clean_album else GALLERY_DIR
                    dest_dir.mkdir(parents=True, exist_ok=True)
                    saved = []
                    overwritten_names = []
                    saved_paths = []
                    stale_rels: list[str] = []
                    gal_root = GALLERY_DIR.resolve()
                    with _gallery_lock:
                        for idx_f, (fname, tp) in enumerate(tmp_files):
                            ext = Path(fname).suffix.lower()
                            if ext not in GALLERY_IMAGE_EXTS:
                                continue
                            cur_replace = replace_rel if (overwrite_flag and len(tmp_files) == 1) else ""
                            dest, was_ov, stales = _prepare_gallery_dest(dest_dir, fname, overwrite_flag, cur_replace)
                            os.replace(str(tp), str(dest))
                            try:
                                os.utime(dest, None)
                            except OSError:
                                pass
                            saved.append(dest.name)
                            if was_ov:
                                overwritten_names.append(dest.name)
                            saved_paths.append(dest)
                            stale_rels.extend(stales)
                            try:
                                stale_rels.append(dest.resolve().relative_to(gal_root).as_posix())
                            except Exception:
                                pass
                finally:
                    for _, tp in tmp_files:
                        if tp.exists():
                            tp.unlink(missing_ok=True)
                if stale_rels:
                    _purge_gallery_exif_rels(stale_rels)
                _invalidate_gallery_cache()
                if saved_paths:
                    _prewarm_gallery_files(saved_paths)
                self._send_json(200, {
                    "ok": True,
                    "count": len(saved),
                    "saved": saved,
                    "overwritten": len(overwritten_names),
                    "overwritten_names": overwritten_names,
                    "album": clean_album or "默认画廊",
                })
                return

            if path_only == "/api/gallery/delete":
                data = self._read_json_body()
                raw_list = data.get("paths")
                if not isinstance(raw_list, list):
                    p1 = (data.get("path") or "").strip()
                    raw_list = [p1] if p1 else []
                if not raw_list:
                    self._send_json(400, {"detail": "未选择要删除的照片"})
                    return
                permanent = bool(data.get("permanent"))
                deleted = 0
                trash_ids: list[str] = []
                gal_root = GALLERY_DIR.resolve()
                with _gallery_lock:
                    cache = _load_gallery_exif_cache()
                    meta = _load_gallery_meta()
                    meta_items = meta.setdefault("items", {})
                    cache_dirty = False
                    meta_dirty = False
                    for rp in raw_list[:200]:
                        try:
                            target, rel = _resolve_gallery_photo(str(rp))
                        except Exception:
                            continue
                        if target.is_file():
                            parent = target.parent
                            saved_meta = dict(meta_items[rel]) if isinstance(meta_items.get(rel), dict) else None
                            was_cov = (meta.get("cover_rel") == rel)
                            if permanent:
                                target.unlink()
                            else:
                                rec = _move_to_cloud_trash(
                                    target,
                                    f"摄影画廊/{rel}",
                                    gallery_rel=rel,
                                    gallery_meta_item=saved_meta,
                                    was_cover=was_cov,
                                )
                                trash_ids.append(rec["id"])
                            deleted += 1
                            if rel in cache:
                                cache.pop(rel, None)
                                cache_dirty = True
                            if rel in meta_items:
                                meta_items.pop(rel, None)
                                meta_dirty = True
                            if was_cov:
                                meta["cover_rel"] = ""
                                meta_dirty = True
                            # Remove empty album subfolder (never remove GALLERY_DIR itself)
                            if parent != gal_root:
                                try:
                                    if not any(parent.iterdir()):
                                        parent.rmdir()
                                except OSError:
                                    pass
                    if cache_dirty:
                        _save_gallery_exif_cache(cache)
                    if meta_dirty:
                        _save_gallery_meta(meta)
                _invalidate_gallery_cache()
                self._send_json(200, {"ok": True, "deleted": deleted, "recycle_bin": not permanent, "trash_ids": trash_ids})
                return

            if path_only == "/api/gallery/move":
                data = self._read_json_body()
                raw_list = data.get("paths") or []
                if not isinstance(raw_list, list) or not raw_list:
                    self._send_json(400, {"detail": "未选择要移动的照片"})
                    return
                raw_album = str(data.get("album") or "").strip()
                if raw_album in ("默认画廊", "未分类"):
                    raw_album = ""
                clean_album = "".join("_" if c in '\\/:*?"<>|' else c for c in raw_album).strip().strip(".")
                GALLERY_DIR.mkdir(parents=True, exist_ok=True)
                gal_root = GALLERY_DIR.resolve()
                dest_dir = (gal_root / clean_album) if clean_album else gal_root
                dest_dir.mkdir(parents=True, exist_ok=True)
                moved = 0
                with _gallery_lock:
                    cache = _load_gallery_exif_cache()
                    meta = _load_gallery_meta()
                    meta_items = meta.setdefault("items", {})
                    cache_dirty = False
                    meta_dirty = False
                    for rp in raw_list[:200]:
                        try:
                            target, old_rel = _resolve_gallery_photo(str(rp))
                        except Exception:
                            continue
                        if not target.is_file() or target.parent.resolve() == dest_dir.resolve():
                            continue
                        old_parent = target.parent
                        dest = _unique_dest(dest_dir, target.name)
                        shutil.move(str(target), str(dest))
                        moved += 1
                        new_rel = dest.relative_to(gal_root).as_posix()
                        if old_rel in cache:
                            cache[new_rel] = cache.pop(old_rel)
                            cache_dirty = True
                        if old_rel in meta_items:
                            meta_items[new_rel] = meta_items.pop(old_rel)
                            meta_dirty = True
                        if meta.get("cover_rel") == old_rel:
                            meta["cover_rel"] = new_rel
                            meta_dirty = True
                        if old_parent != gal_root:
                            try:
                                if not any(old_parent.iterdir()):
                                    old_parent.rmdir()
                            except OSError:
                                pass
                    if cache_dirty:
                        _save_gallery_exif_cache(cache)
                    if meta_dirty:
                        _save_gallery_meta(meta)
                _invalidate_gallery_cache()
                self._send_json(200, {"ok": True, "moved": moved, "album": clean_album or "默认画廊"})
                return

            if path_only == "/api/gallery/rename-album":
                data = self._read_json_body()
                raw_old = str(data.get("old_album") or "").strip()
                raw_new = str(data.get("new_album") or "").strip()
                if not raw_old or raw_old in ("默认画廊", "未分类", "ALL", "__STARRED__"):
                    self._send_json(400, {"detail": "默认/系统分组不支持重命名"})
                    return
                if "/" in raw_old or "\\" in raw_old or raw_old in (".", ".."):
                    self._send_json(400, {"detail": "无效的原影集名称"})
                    return
                clean_new = "".join("_" if c in '\\/:*?"<>|' else c for c in raw_new).strip().strip(".")
                if not clean_new or clean_new in ("默认画廊", "未分类", "ALL", "__STARRED__", ".", ".."):
                    self._send_json(400, {"detail": "请输入有效的新影集名称"})
                    return
                if clean_new == raw_old:
                    self._send_json(200, {"ok": True, "old_album": raw_old, "new_album": clean_new, "moved": 0})
                    return
                gal_root = GALLERY_DIR.resolve()
                src_dir = (gal_root / raw_old).resolve()
                dest_dir = (gal_root / clean_new).resolve()
                if src_dir.parent != gal_root or dest_dir.parent != gal_root or not src_dir.is_dir():
                    self._send_json(404, {"detail": f"找不到影集：{raw_old}"})
                    return
                moved = 0
                with _gallery_lock:
                    cache = _load_gallery_exif_cache()
                    meta = _load_gallery_meta()
                    meta_items = meta.setdefault("items", {})
                    cache_dirty = False
                    meta_dirty = False
                    if not dest_dir.exists():
                        shutil.move(str(src_dir), str(dest_dir))
                        old_prefix = f"{raw_old}/"
                        new_prefix = f"{clean_new}/"
                        for k in list(cache.keys()):
                            if k.startswith(old_prefix):
                                cache[new_prefix + k[len(old_prefix):]] = cache.pop(k)
                                cache_dirty = True
                        for k in list(meta_items.keys()):
                            if k.startswith(old_prefix):
                                meta_items[new_prefix + k[len(old_prefix):]] = meta_items.pop(k)
                                meta_dirty = True
                        if str(meta.get("cover_rel") or "").startswith(old_prefix):
                            meta["cover_rel"] = new_prefix + str(meta["cover_rel"])[len(old_prefix):]
                            meta_dirty = True
                        moved = sum(1 for p in dest_dir.rglob("*") if p.is_file())
                    else:
                        # Safely merge into existing album without overwriting same-name photos
                        for f in sorted(list(src_dir.rglob("*"))):
                            if not f.is_file():
                                continue
                            old_rel = f.relative_to(gal_root).as_posix()
                            rel_sub = f.relative_to(src_dir).parent
                            target_sub = dest_dir / rel_sub
                            target_sub.mkdir(parents=True, exist_ok=True)
                            dest_f = _unique_dest(target_sub, f.name)
                            shutil.move(str(f), str(dest_f))
                            new_rel = dest_f.relative_to(gal_root).as_posix()
                            moved += 1
                            if old_rel in cache:
                                cache[new_rel] = cache.pop(old_rel)
                                cache_dirty = True
                            if old_rel in meta_items:
                                meta_items[new_rel] = meta_items.pop(old_rel)
                                meta_dirty = True
                            if meta.get("cover_rel") == old_rel:
                                meta["cover_rel"] = new_rel
                                meta_dirty = True
                        shutil.rmtree(src_dir, ignore_errors=True)
                    if cache_dirty:
                        _save_gallery_exif_cache(cache)
                    if meta_dirty:
                        _save_gallery_meta(meta)
                _invalidate_gallery_cache()
                _record_activity("manage", f"影集重命名：{raw_old} → {clean_new}", "cloud://摄影画廊", path="cloud://摄影画廊")
                self._send_json(200, {"ok": True, "old_album": raw_old, "new_album": clean_new, "moved": moved})
                return

            if path_only == "/api/gallery/meta":
                data = self._read_json_body()
                with _gallery_lock:
                    meta = _load_gallery_meta()
                    meta_items = meta.setdefault("items", {})
                    if "cover_rel" in data:
                        raw_cov = str(data.get("cover_rel") or "").strip()
                        if not raw_cov:
                            meta["cover_rel"] = ""
                        else:
                            t_cov, rel_cov = _resolve_gallery_photo(raw_cov)
                            if not t_cov.is_file():
                                self._send_json(404, {"detail": "封面照片不存在"})
                                return
                            meta["cover_rel"] = rel_cov
                    raw_path = str(data.get("path") or "").strip()
                    item_out = None
                    if raw_path:
                        target, rel = _resolve_gallery_photo(raw_path)
                        if not target.is_file():
                            self._send_json(404, {"detail": "照片不存在"})
                            return
                        cur = dict(meta_items.get(rel) or {})
                        if "starred" in data:
                            cur["starred"] = bool(data.get("starred"))
                        if "caption" in data:
                            cur["caption"] = str(data.get("caption") or "").strip()[:120]
                        if "location" in data:
                            cur["location"] = str(data.get("location") or "").strip()[:60]
                        if isinstance(data.get("custom_exif"), dict):
                            allowed = ("make", "model", "lens", "focal", "fnumber", "exposure", "iso", "taken_at", "taken_time")
                            cleaned = {}
                            for k in allowed:
                                v = _clean_exif_str(data["custom_exif"].get(k))[:80]
                                if k == "taken_at" and v:
                                    v = _normalize_exif_date(v)
                                elif k == "taken_time" and v:
                                    v = _normalize_exif_time(v)
                                if v:
                                    cleaned[k] = v
                            if cleaned:
                                cur["custom_exif"] = cleaned
                            else:
                                cur.pop("custom_exif", None)
                        if cur.get("starred") or cur.get("caption") or cur.get("location") or cur.get("custom_exif"):
                            meta_items[rel] = cur
                        else:
                            meta_items.pop(rel, None)
                        item_out = cur
                    _save_gallery_meta(meta)
                self._send_json(200, {"ok": True, "cover_rel": meta.get("cover_rel") or "", "item": item_out})
                return

            if path_only == "/api/gallery/auto-match-exif":
                data = self._read_json_body()
                pairs = data.get("pairs")
                scan = _scan_gallery()
                photos = scan.get("photos") or []
                by_rel = {p["rel"]: p for p in photos}
                allowed = ("make", "model", "lens", "focal", "fnumber", "exposure", "iso", "taken_at", "taken_time")
                if isinstance(pairs, list):
                    applied = 0
                    with _gallery_lock:
                        meta = _load_gallery_meta()
                        meta_items = meta.setdefault("items", {})
                        for pair in pairs[:200]:
                            if not isinstance(pair, dict):
                                continue
                            try:
                                _, t_rel = _resolve_gallery_photo(str(pair.get("target") or ""))
                                _, s_rel = _resolve_gallery_photo(str(pair.get("source") or ""))
                            except Exception:
                                continue
                            src_p = by_rel.get(s_rel)
                            if t_rel not in by_rel or not src_p:
                                continue
                            src_ex = src_p.get("exif") or {}
                            copied = {k: _clean_exif_str(src_ex[k])[:80] for k in allowed if src_ex.get(k)}
                            if not copied:
                                continue
                            cur = dict(meta_items.get(t_rel) or {})
                            prev_ce = cur.get("custom_exif") if isinstance(cur.get("custom_exif"), dict) else {}
                            if not copied.get("taken_at") and prev_ce.get("taken_at"):
                                copied["taken_at"] = prev_ce["taken_at"]
                                if prev_ce.get("taken_time"):
                                    copied["taken_time"] = prev_ce["taken_time"]
                            cur["custom_exif"] = copied
                            meta_items[t_rel] = cur
                            applied += 1
                        if applied:
                            _save_gallery_meta(meta)
                    self._send_json(200, {"ok": True, "applied": applied})
                    return

                # Dry-run preview: find best EXIF source for every photo lacking EXIF
                min_score = max(50, min(98, int(data.get("min_score") or 64)))
                missing = [p for p in photos if not _has_real_exif(p.get("exif"))]
                sources = [p for p in photos if _has_real_exif(p.get("exif"))]
                if not missing or not sources:
                    self._send_json(200, {"ok": True, "missing_count": len(missing), "candidates": []})
                    return
                need_rels = {p["rel"] for p in missing} | {p["rel"] for p in sources}
                vfps = _ensure_gallery_vfps(photos, need_rels)
                candidates = []
                for tp in missing:
                    tv = vfps.get(tp["rel"])
                    if not tv:
                        continue
                    best_sc = -1
                    best_src = None
                    for sp in sources:
                        sc = _vfp_similarity(
                            tv, vfps.get(sp["rel"]),
                            tp["name"], sp["name"],
                            tp.get("width", 0), tp.get("height", 0),
                            sp.get("width", 0), sp.get("height", 0),
                        )
                        if sc > best_sc:
                            best_sc = sc
                            best_src = sp
                    if best_src and best_sc >= min_score:
                        candidates.append({
                            "target": {"rel": tp["rel"], "name": tp["name"], "album": tp["album"], "mtime": tp["mtime"], "size": tp["size"]},
                            "source": {"rel": best_src["rel"], "name": best_src["name"], "album": best_src["album"], "mtime": best_src["mtime"], "size": best_src["size"], "exif": best_src.get("exif") or {}},
                            "score": best_sc,
                            "tag": "🎯 几乎同图" if best_sc >= 86 else "✨ 高度相似",
                        })
                candidates.sort(key=lambda x: x["score"], reverse=True)
                self._send_json(200, {"ok": True, "missing_count": len(missing), "candidates": candidates})
                return

            if path_only in ("/api/pc-gallery-sync/scan", "/api/pc-gallery-sync/run", "/api/pc-gallery-sync/match-exif", "/api/pc-gallery-sync/sd-copy", "/api/pc-gallery-sync/sd-abort"):
                self._send_json(503, {"detail": "电脑当前未开机，开机连网后即可使用电脑原片同步、归档与扫描功能"})
                return

            if path_only in ("/api/upload-chunk/init", "/api/gallery/upload-chunk/init"):
                _cleanup_expired_chunks()
                data = self._read_json_body()
                raw_name = Path(str(data.get("filename") or "upload.bin")).name
                safe_name = "".join("_" if c in '\\/:*?"<>|' else c for c in raw_name).strip()
                if not safe_name or safe_name in (".", ".."):
                    safe_name = "upload.bin"
                total_size = int(data.get("total_size") or 0)
                chunk_size = max(256 * 1024, min(int(data.get("chunk_size") or (4 * 1024 * 1024)), MAX_CHUNK_SIZE))
                total_chunks = int(data.get("total_chunks") or ((total_size + chunk_size - 1) // chunk_size if total_size > 0 else 1))
                if total_size < 0 or total_chunks < 1 or total_chunks > MAX_TOTAL_CHUNKS:
                    self._send_json(400, {"detail": "文件大小或分片数量超出限制"})
                    return
                is_gallery = bool(data.get("is_gallery"))
                raw_album = str(data.get("album") or "").strip()
                if raw_album in ("默认画廊", "未分类"):
                    raw_album = ""
                clean_album = "".join("_" if c in '\\/:*?"<>|' else c for c in raw_album).strip().strip(".")
                if is_gallery:
                    if Path(safe_name).suffix.lower() not in GALLERY_IMAGE_EXTS:
                        self._send_json(400, {"detail": "不支持的图片格式"})
                        return
                    target_rel = f"摄影画廊/{clean_album}" if clean_album else "摄影画廊"
                else:
                    _, target_rel = resolve_path(str(data.get("target_dir") or ""))
                overwrite_flag = bool(data.get("overwrite"))
                replace_rel = str(data.get("replace_rel") or "").strip()
                file_mtime = str(data.get("file_mtime") or "0")
                uid = hashlib.sha1(
                    f"cloud|{int(is_gallery)}|{target_rel}|{safe_name}|{total_size}|{file_mtime}".encode("utf-8")
                ).hexdigest()[:24]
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
                    "target_rel": target_rel,
                    "filename": safe_name,
                    "total_size": total_size,
                    "chunk_size": chunk_size,
                    "total_chunks": total_chunks,
                    "is_gallery": is_gallery,
                    "album": clean_album,
                    "overwrite": overwrite_flag,
                    "replace_rel": replace_rel,
                    "updated_at": time.time(),
                }
                meta_f.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
                self._send_json(200, {
                    "ok": True,
                    "upload_id": uid,
                    "chunk_size": chunk_size,
                    "total_chunks": total_chunks,
                    "uploaded_chunks": uploaded,
                    "resumed": resumed,
                })
                return

            if path_only in ("/api/upload-chunk/part", "/api/gallery/upload-chunk/part"):
                uid = _valid_chunk_uid(qget("upload_id"))
                idx = int(qget("index", "-1"))
                sess_dir = CHUNK_UPLOAD_DIR / uid
                meta_f = sess_dir / "meta.json"
                if not meta_f.is_file():
                    self._send_json(404, {"detail": "上传会话不存在或已过期，请重新上传"})
                    return
                meta = json.loads(meta_f.read_text(encoding="utf-8"))
                total_chunks = int(meta["total_chunks"])
                total_size = int(meta["total_size"])
                chunk_size = int(meta["chunk_size"])
                exp_len = _expected_chunk_len(total_size, chunk_size, total_chunks, idx)
                if exp_len < 0:
                    self._send_json(400, {"detail": "无效的分片序号"})
                    return
                clen = int(self.headers.get("Content-Length") or "0")
                if clen < 0 or clen > MAX_CHUNK_SIZE + 65536:
                    self._send_json(413, {"detail": "分片体积异常"})
                    return
                tmp_part = sess_dir / f"part_{idx:06d}_{secrets.token_hex(3)}.tmp"
                final_part = sess_dir / f"part_{idx:06d}"
                rem = clen
                got = 0
                try:
                    with tmp_part.open("wb") as f:
                        while rem > 0:
                            buf = self.rfile.read(min(256 * 1024, rem))
                            if not buf:
                                break
                            f.write(buf)
                            got += len(buf)
                            rem -= len(buf)
                    if exp_len > 0 and got != exp_len:
                        tmp_part.unlink(missing_ok=True)
                        self._send_json(400, {"detail": f"分片 #{idx} 长度不完整 ({got}/{exp_len})"})
                        return
                    os.replace(str(tmp_part), str(final_part))
                    try:
                        os.utime(sess_dir, None)
                    except OSError:
                        pass
                finally:
                    if tmp_part.exists():
                        tmp_part.unlink(missing_ok=True)
                self._send_json(200, {"ok": True, "index": idx, "size": got})
                return

            if path_only in ("/api/upload-chunk/finish", "/api/gallery/upload-chunk/finish"):
                data = self._read_json_body()
                uid = _valid_chunk_uid(str(data.get("upload_id") or ""))
                sess_dir = CHUNK_UPLOAD_DIR / uid
                meta_f = sess_dir / "meta.json"
                if not meta_f.is_file():
                    self._send_json(404, {"detail": "上传会话不存在或已过期"})
                    return
                meta = json.loads(meta_f.read_text(encoding="utf-8"))
                total_chunks = int(meta["total_chunks"])
                total_size = int(meta["total_size"])
                chunk_size = int(meta["chunk_size"])
                for i in range(total_chunks):
                    pf = sess_dir / f"part_{i:06d}"
                    exp_len = _expected_chunk_len(total_size, chunk_size, total_chunks, i)
                    if not pf.is_file() or (exp_len > 0 and pf.stat().st_size != exp_len):
                        self._send_json(400, {"detail": f"缺少分片 #{i}，请重试续传"})
                        return
                is_gallery = bool(meta.get("is_gallery"))
                safe_name = str(meta["filename"])
                target_rel = str(meta.get("target_rel") or "")
                dest_dir, _ = resolve_path(target_rel)
                dest_dir.mkdir(parents=True, exist_ok=True)
                merged_tmp = dest_dir / f".merge_{secrets.token_hex(6)}.tmp"
                was_ov = False
                stales: list[str] = []
                try:
                    with merged_tmp.open("wb") as out_f:
                        for i in range(total_chunks):
                            pf = sess_dir / f"part_{i:06d}"
                            with pf.open("rb") as in_f:
                                shutil.copyfileobj(in_f, out_f, 512 * 1024)
                    in_gal = is_gallery or target_rel == "摄影画廊" or target_rel.startswith("摄影画廊/")
                    if in_gal:
                        with _gallery_lock:
                            dest, was_ov, stales = _prepare_gallery_dest(
                                dest_dir,
                                safe_name,
                                bool(meta.get("overwrite")),
                                str(meta.get("replace_rel") or ""),
                            )
                            os.replace(str(merged_tmp), str(dest))
                            try:
                                os.utime(dest, None)
                            except OSError:
                                pass
                            try:
                                stales.append(dest.resolve().relative_to(GALLERY_DIR.resolve()).as_posix())
                            except Exception:
                                pass
                        if stales:
                            _purge_gallery_exif_rels(stales)
                        _invalidate_gallery_cache()
                        _prewarm_gallery_files([dest])
                    else:
                        dest = _unique_dest(dest_dir, safe_name)
                        os.replace(str(merged_tmp), str(dest))
                finally:
                    if merged_tmp.exists():
                        merged_tmp.unlink(missing_ok=True)
                    shutil.rmtree(sess_dir, ignore_errors=True)
                final_rel = dest.relative_to(ROOT).as_posix()
                self._send_json(200, {
                    "ok": True,
                    "count": 1,
                    "name": dest.name,
                    "saved": [dest.name],
                    "size": dest.stat().st_size,
                    "path": cloud_uri(final_rel),
                    "overwritten": 1 if was_ov else 0,
                    "album": str(meta.get("album") or "默认画廊"),
                })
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
                fname_raw = urllib.parse.unquote(qget("filename", "upload.bin"))
                overwrite_flag = qget("overwrite", "0").strip().lower() in ("1", "true", "yes")
                replace_rel = urllib.parse.unquote(qget("replace_rel", "")).strip()
                is_gal_dir = prel == "摄影画廊" or prel.startswith("摄影画廊/")
                rem = clen
                total = 0
                fd, tmp_s = tempfile.mkstemp(prefix=".up_", dir=str(parent))
                tmp_p = Path(tmp_s)
                was_ov = False
                stale_rels: list[str] = []
                try:
                    with os.fdopen(fd, "wb") as out:
                        while rem > 0:
                            chunk = self.rfile.read(min(262144, rem))
                            if not chunk:
                                break
                            out.write(chunk)
                            total += len(chunk)
                            rem -= len(chunk)
                    with _gallery_lock:
                        if is_gal_dir and overwrite_flag:
                            dest, was_ov, stale_rels = _prepare_gallery_dest(parent, fname_raw, True, replace_rel)
                        elif overwrite_flag:
                            dest = parent / _safe_filename(fname_raw)
                            was_ov = dest.is_file()
                        else:
                            dest = _unique_dest(parent, fname_raw)
                        os.replace(str(tmp_p), str(dest))
                    try:
                        os.utime(dest, None)
                    except OSError:
                        pass
                except Exception:
                    tmp_p.unlink(missing_ok=True)
                    raise
                frel = f"{prel}/{dest.name}" if prel else dest.name
                if is_gal_dir:
                    try:
                        stale_rels.append(dest.resolve().relative_to(GALLERY_DIR.resolve()).as_posix())
                    except Exception:
                        pass
                    if stale_rels:
                        _purge_gallery_exif_rels(stale_rels)
                    _prewarm_gallery_files([dest])
                self._send_json(200, {
                    "ok": True,
                    "name": dest.name,
                    "path": cloud_uri(frel),
                    "size": total,
                    "overwritten": 1 if was_ov else 0,
                })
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
                permanent_req = bool(data.get("permanent"))
                deleted, failed, trash_ids = [], [], []
                gal_touched = False
                for raw_p in paths[:50]:
                    try:
                        src, srel = resolve_path(raw_p)
                        if not srel or src.resolve() == ROOT:
                            failed.append("禁止删除云端根目录")
                            continue
                        if srel == ".trash" or srel.startswith(".trash/"):
                            failed.append("请在回收站内管理已删项目")
                            continue
                        if not src.exists():
                            continue
                        # Internal staging dir bypasses trash so deployment staging never clutters trash
                        bypass_trash = permanent_req or srel == "系统备份/standby_sync" or srel.startswith("系统备份/standby_sync/")
                        if bypass_trash:
                            if src.is_dir():
                                shutil.rmtree(src)
                            else:
                                src.unlink()
                            deleted.append(src.name)
                        else:
                            g_rel = ""
                            g_meta_item = None
                            was_cov = False
                            if srel.startswith("摄影画廊/"):
                                gal_touched = True
                                if src.is_file():
                                    g_rel = srel[len("摄影画廊/"):]
                                    with _gallery_lock:
                                        meta = _load_gallery_meta()
                                        mi = meta.setdefault("items", {})
                                        if isinstance(mi.get(g_rel), dict):
                                            g_meta_item = dict(mi.pop(g_rel))
                                        if meta.get("cover_rel") == g_rel:
                                            was_cov = True
                                            meta["cover_rel"] = ""
                                        _save_gallery_meta(meta)
                            rec = _move_to_cloud_trash(src, srel, gallery_rel=g_rel, gallery_meta_item=g_meta_item, was_cover=was_cov)
                            trash_ids.append(rec["id"])
                            deleted.append(rec["name"])
                    except Exception as e:
                        failed.append(f"{raw_p}（{e}）")
                if gal_touched:
                    _invalidate_gallery_cache()
                if deleted:
                    act_lbl = "云端永久删除" if permanent_req else "移入云端回收站"
                    _record_activity("manage", f"{act_lbl}：{', '.join(deleted[:2])}{' 等' if len(deleted) > 2 else ''}", "cloud://", path="cloud://")
                self._send_json(200, {"ok": True, "deleted": deleted, "failed": failed, "recycle_bin": not permanent_req, "trash_ids": trash_ids})
                return

            if path_only == "/api/cloud/trash/restore":
                data = self._read_json_body()
                ids = data.get("ids") or []
                if not isinstance(ids, list) or not ids:
                    self._send_json(400, {"detail": "未选择要还原的项目"})
                    return
                self._send_json(200, _restore_cloud_trash(ids))
                return

            if path_only == "/api/cloud/trash/purge":
                data = self._read_json_body()
                empty_all = bool(data.get("all"))
                ids = data.get("ids") or []
                if not empty_all and (not isinstance(ids, list) or not ids):
                    self._send_json(400, {"detail": "未选择要彻底清除的项目"})
                    return
                self._send_json(200, _purge_cloud_trash(ids if isinstance(ids, list) else [], empty_all=empty_all))
                return

            if path_only == "/api/clipboard":
                data = self._read_json_body()
                txt = str(data.get("text") or "")
                if len(txt) > 65536:
                    self._send_json(400, {"detail": "内容超过 64KB 上限"})
                    return
                CLIPBOARD_PATH.parent.mkdir(parents=True, exist_ok=True)
                try:
                    CLIPBOARD_IMG_PATH.unlink(missing_ok=True)
                except OSError:
                    pass
                CLIPBOARD_PATH.write_text(json.dumps({"text": txt, "ts": int(time.time())}, ensure_ascii=False), encoding="utf-8")
                self._send_json(200, {"ok": True, "length": len(txt), "source": "cloud"})
                return

            if path_only == "/api/clipboard/image":
                clen = int(self.headers.get("Content-Length") or "0")
                if clen <= 0 or clen > MAX_CLIPBOARD_IMG_BYTES:
                    self._send_json(400, {"detail": "图片为空或超过 20MB 限制"})
                    return
                raw_body = self.rfile.read(clen)
                try:
                    res = _save_cloud_clipboard_image(raw_body)
                except Exception as e:
                    self._send_json(400, {"detail": f"图片格式无效或处理失败：{e}"})
                    return
                self._send_json(200, res)
                return

            if path_only == "/api/gallery/zip":
                _cleanup_expired_zips()
                data = self._read_json_body()
                paths = data.get("paths") or []
                if not paths:
                    self._send_json(400, {"detail": "请先勾选要打包的照片"})
                    return
                if len(paths) > MAX_ZIP_FILES:
                    self._send_json(400, {"detail": f"单次最多打包 {MAX_ZIP_FILES} 张照片"})
                    return
                valid = []
                tot = 0
                albums_seen = set()
                for raw_p in paths:
                    try:
                        target, rel = _resolve_gallery_photo(str(raw_p or ""))
                    except Exception:
                        continue
                    if rel and target.is_file():
                        sz = target.stat().st_size
                        tot += sz
                        if tot > MAX_ZIP_TOTAL_BYTES:
                            self._send_json(400, {"detail": "选中原图总大小超过 1.5GB 打包上限"})
                            return
                        alb = rel.split("/", 1)[0] if "/" in rel else ""
                        albums_seen.add(alb)
                        valid.append((target, rel, alb, sz))
                if not valid:
                    self._send_json(400, {"detail": "没有可打包的画廊原片"})
                    return
                ZIP_TMP.mkdir(parents=True, exist_ok=True)
                tok = secrets.token_urlsafe(16)
                ts = datetime.now().strftime("%m%d_%H%M%S")
                fname = f"暗房画廊_{len(valid)}张_{ts}.zip"
                out_zip = ZIP_TMP / f"{tok}.zip"
                keep_subdirs = len(albums_seen) > 1
                with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_STORED) as zf:
                    used = set()
                    for fp, rel, alb, _ in valid:
                        arc = f"{alb}/{fp.name}" if (keep_subdirs and alb) else fp.name
                        c = 1
                        while arc in used:
                            base_dir = f"{alb}/" if (keep_subdirs and alb) else ""
                            arc = f"{base_dir}{fp.stem} ({c}){fp.suffix}"
                            c += 1
                        used.add(arc)
                        zf.write(fp, arcname=arc)
                zsize = out_zip.stat().st_size
                with _lock:
                    _zip_tokens[tok] = {"path": str(out_zip), "filename": fname, "expires": time.time() + 900}
                self._send_json(200, {
                    "ok": True,
                    "token": tok,
                    "url": f"/api/gallery/zip/{tok}",
                    "filename": fname,
                    "size": zsize,
                    "count": len(valid),
                })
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
    _prewarm_missing_gallery_thumbs_async()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), CloudFSHandler)
    srv.daemon_threads = True
    print(f"[cloud_fs_standby] listening on 0.0.0.0:{PORT}, root={ROOT}, web={WEB_DIR}", flush=True)
    srv.serve_forever()
