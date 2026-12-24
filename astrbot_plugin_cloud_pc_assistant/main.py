import asyncio
import base64
import csv
import hashlib
import html as html_lib
import ipaddress
import json
import math
import os
import random
import re
import secrets
import shutil
import socket
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import aiohttp
import astrbot.api.message_components as Comp
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.provider import ProviderRequest
from astrbot.api.star import Context, Star, register
from astrbot.core.star.filter.command import GreedyStr

CLOUD_ROOT = Path("/shared/cloud_workspace")
BRIDGE_TMP = Path("/shared/pc_bridge_tmp")
VOICE_PREF_PATH = Path("/shared/.voice_mode.json")
CARE_STATE_PATH = Path("/shared/.assistant_care.json")
STUDY_JSON_PATH = Path("/shared/.assistant_study.json")
PROFILE_JSON_PATH = Path("/shared/.assistant_profile.json")
GROWTH_DIR = CLOUD_ROOT / "助手的成长"
LEARN_NOTE_PATH = GROWTH_DIR / "学习笔记.md"
READ_LATER_PATH = GROWTH_DIR / "稍后阅读.md"
STUDY_MD_PATH = GROWTH_DIR / "错题与复习本.md"
LEDGER_CSV_PATH = GROWTH_DIR / "日常账本.csv"
IDEAS_PATH = GROWTH_DIR / "灵感碎片.md"
PROFILE_MAX_ITEMS = 15
PROFILE_MAX_CHARS = 240
MEME_DIR = CLOUD_ROOT / "表情包"
CN_TZ = timezone(timedelta(hours=8))

TRIVIA_TOPICS = (
    "墨菲定律", "峰终定律", "费曼学习法", "帕金森定律", "锚定效应",
    "心流", "蔡格尼克效应", "破窗效应", "聚光灯效应", "邓宁-克鲁格效应",
    "确认偏误", "沉没成本", "罗森塔尔效应", "番茄工作法", "巴纳姆效应",
    "首因效应", "奥卡姆剃刀", "二八定律", "羊群效应", "晕轮效应",
)
SOLAR_HOLIDAYS = {
    "01-01": ("元旦快乐", "新年第一天，祝你今年万事顺意、平安喜乐！"),
    "02-14": ("情人节快乐", "愿你被爱包围，今天也要开开心心呀～"),
    "05-01": ("劳动节快乐", "小长假好好放松充电，别惦记忙不完的事啦！"),
    "06-01": ("儿童节快乐", "不管几岁，保持一点孩子气和好奇心最棒啦～"),
    "10-01": ("国庆节快乐", "长假愉快！祝你吃好喝好玩好，彻底放松～"),
    "12-24": ("平安夜快乐", "今晚记得吃个苹果，愿你岁岁平安、顺遂无忧🍎"),
    "12-25": ("圣诞快乐", "Merry Christmas! 祝你今天收获好心情和小惊喜🎄"),
    "12-31": ("跨年夜快乐", "这一年辛苦啦！今晚好好告别旧年，一起迎接更好的新年✨"),
}
LUNAR_HOLIDAYS = {
    "2026-02-16": ("除夕快乐", "辞旧迎新啦！今晚团圆吃顿好的，把烦恼都留在今年～"),
    "2026-02-17": ("春节快乐", "新年大吉！祝你新的一年身体健康、万事胜意🧧"),
    "2026-03-03": ("元宵节快乐", "记得吃汤圆呀，祝你团团圆圆、顺顺利利🏮"),
    "2026-06-19": ("端午安康", "祝你端午安康，咸甜粽子都吃得开心！"),
    "2026-08-19": ("七夕快乐", "愿你星河长明、温柔顺遂，天天都有好心情✨"),
    "2026-09-25": ("中秋快乐", "月亮圆圆，记得吃月饼、抬头看看今晚的月亮🌕"),
    "2026-10-18": ("重阳安康", "秋高气爽，照顾好自己和家人呀～"),
    "2027-02-05": ("除夕快乐", "辞旧迎新啦！今晚好好团圆放松～"),
    "2027-02-06": ("春节快乐", "新年大吉！祝你新的一年平安顺遂、所愿皆成🧧"),
    "2027-02-20": ("元宵节快乐", "记得吃汤圆呀，祝你团圆顺心🏮"),
    "2027-06-09": ("端午安康", "祝你端午安康，假期愉快！"),
    "2027-08-08": ("七夕快乐", "祝你七夕快乐，天天开心✨"),
    "2027-09-15": ("中秋快乐", "中秋团圆夜，记得赏月吃月饼🌕"),
    "2027-10-08": ("重阳安康", "秋风起啦，记得添衣保暖～"),
    "2028-01-25": ("除夕快乐", "辞旧迎新啦！今晚团圆开心～"),
    "2028-01-26": ("春节快乐", "新年大吉！万事如意🧧"),
    "2028-02-09": ("元宵节快乐", "元宵节快乐，记得吃汤圆🏮"),
    "2028-05-28": ("端午安康", "端午安康，轻松过节！"),
    "2028-08-26": ("七夕快乐", "七夕快乐，愿你好运常伴✨"),
    "2028-10-03": ("中秋快乐", "中秋快乐，人月两团圆🌕"),
    "2028-10-26": ("重阳安康", "重阳安康，注意秋凉添衣～"),
}
GOODNIGHT_LINES = (
    "🌙 已经 {t} 啦，今天辛苦了～放下手机早点睡，明天精神满满！",
    "🌙 {t} 提醒：熬夜最伤身啦，差不多洗漱准备休息吧，晚安～",
    "🌙 到 {t} 咯，把今天没忙完的交给明天，先好好睡一觉最重要，晚安✨",
    "🌙 温柔提醒：{t} 啦，眼睛也该休息了，盖好被子早点睡，好梦～",
)
WMO_WEATHER_ZH = {
    0: "晴朗", 1: "大部晴朗", 2: "多云", 3: "阴天",
    45: "有雾", 48: "冻雾",
    51: "毛毛雨", 53: "小雨", 55: "中毛毛雨", 56: "冻毛毛雨", 57: "较强冻毛毛雨",
    61: "小雨", 63: "中雨", 65: "大雨", 66: "冻雨", 67: "强冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "米雪",
    80: "阵雨", 81: "中阵雨", 82: "强阵雨", 85: "阵雪", 86: "强阵雪",
    95: "雷阵雨", 96: "雷阵雨伴冰雹", 99: "强雷阵雨伴冰雹",
}
AUTO_MEME_DIR = MEME_DIR / "自动搜图"
AUTO_MEME_MAX_FILES = 200
STARTER_MEME_CATS = ("开心", "无语", "摸鱼", "晚安", "点赞")
DEFAULT_WEB_MOODS = ("猫猫 表情包", "熊猫头 表情包", "摸鱼 表情包", "开心 表情包", "无语 表情包", "点赞 表情包")
VOICE_ASK_CUES = (
    "用语音", "语音回", "语音说", "语音讲", "发语音", "发条语音", "来条语音",
    "给我念", "念给我", "读给我", "读一下", "念一下", "说给我听", "听你声音", "听听声音", "用声音",
)
VOICE_DENY_CUES = (
    "别发语音", "不要语音", "不用语音", "别用语音", "文字回", "打字回", "发文字", "只发文字", "文字就行",
)
WEB_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
}
PAGE_SIZE = 20

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
TEXT_EXTS = {
    ".txt", ".md", ".markdown", ".py", ".json", ".yaml", ".yml",
    ".csv", ".tsv", ".log", ".ini", ".cfg", ".toml", ".xml",
    ".html", ".htm", ".js", ".ts", ".css", ".sql", ".sh", ".bat", ".ps1",
}
WRITABLE_EXTS = {".txt", ".md", ".csv", ".json", ".py"}


@dataclass
class Entry:
    source: str  # "cloud" | "pc"
    path: str
    is_dir: bool
    label: str
    size: int = 0
    parent: str = ""


@dataclass
class BrowserState:
    source: str = "root"  # "root" | "cloud" | "pc"
    current_path: str = ""
    page: int = 1
    last_items: list[Entry] = field(default_factory=list)
    last_image_path: str = ""


def _detect_image_ext(data: bytes) -> str:
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data.startswith(b"BM"):
        return ".bmp"
    return ""


def _fmt_size(num: int) -> str:
    n = float(num or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024.0 or unit == "TB":
            return f"{n:.1f}{unit}" if unit != "B" else f"{int(n)}B"
        n /= 1024.0
    return f"{num}B"


def _is_within(target: Path, root: Path) -> bool:
    try:
        t = os.path.realpath(str(target))
        r = os.path.realpath(str(root))
        return os.path.commonpath([t, r]) == r
    except Exception:
        return False


def _extract_docx(path: Path, max_chars: int) -> str:
    parts: list[str] = []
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
            if total >= max_chars + 200:
                break
    return "\n".join(parts)


@register(
    "astrbot_plugin_cloud_pc_assistant",
    "Personal Assistant Setup",
    "24小时全能云端与笔记本助手：文件收发/远控截屏剪贴板锁屏关机/联网冲浪与链接总结/错题抽查/记账灵感/懂你档案/表情包/按需语音与语音祝福",
    "1.5.1",
    "",
)
class CloudPCAssistant(Star):
    def __init__(self, context: Context, config: AstrBotConfig) -> None:
        super().__init__(context)
        self.config = config
        self._states: dict[str, BrowserState] = {}
        self._pc_cookie: str = ""
        self._voice_cfg: dict[str, Any] = self._load_voice_cfg()
        self._care_cfg: dict[str, Any] = self._load_care_cfg()
        self._study_cards: list[dict[str, Any]] = self._load_study_cards()
        self._profile_items: list[str] = self._load_profile_items()
        self._active_quiz: dict[str, dict[str, Any]] = {}
        self._care_task: asyncio.Task[Any] | None = None
        CLOUD_ROOT.mkdir(parents=True, exist_ok=True)
        (CLOUD_ROOT / "QQ接收文件").mkdir(parents=True, exist_ok=True)
        GROWTH_DIR.mkdir(parents=True, exist_ok=True)
        MEME_DIR.mkdir(parents=True, exist_ok=True)
        AUTO_MEME_DIR.mkdir(parents=True, exist_ok=True)
        for cat in STARTER_MEME_CATS:
            (MEME_DIR / cat).mkdir(parents=True, exist_ok=True)
        BRIDGE_TMP.mkdir(parents=True, exist_ok=True)
        self._ensure_care_task()

    async def terminate(self) -> None:
        if self._care_task is not None and not self._care_task.done():
            self._care_task.cancel()
            try:
                await self._care_task
            except (asyncio.CancelledError, Exception):
                pass
            self._care_task = None

    def _ensure_care_task(self) -> None:
        if self._care_task is not None and not self._care_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
            self._care_task = loop.create_task(self._care_loop())
        except RuntimeError:
            pass

    def _load_care_cfg(self) -> dict[str, Any]:
        default: dict[str, Any] = {
            "owner_umo": "",
            "care_enabled": True,
            "weather_enabled": True,
            "weather_city": "",
            "weather_lat": None,
            "weather_lon": None,
            "night_enabled": True,
            "night_time": "23:00",
            "holiday_enabled": True,
            "memos": [],
            "sent_keys": {},
        }
        try:
            if CARE_STATE_PATH.is_file():
                data = json.loads(CARE_STATE_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    default.update(data)
                    if not isinstance(default["memos"], list):
                        default["memos"] = []
                    if not isinstance(default["sent_keys"], dict):
                        default["sent_keys"] = {}
        except Exception as e:
            logger.debug(f"读取关心配置失败，使用默认值: {e}")
        return default

    def _save_care_cfg(self) -> None:
        try:
            # 清理 14 天前的去重标记，防止文件膨胀
            cutoff = (datetime.now(CN_TZ) - timedelta(days=14)).strftime("%Y-%m-%d")
            sk = self._care_cfg.get("sent_keys") or {}
            if isinstance(sk, dict) and len(sk) > 80:
                self._care_cfg["sent_keys"] = {k: v for k, v in sk.items() if str(v) >= cutoff}
            CARE_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
            CARE_STATE_PATH.write_text(
                json.dumps(self._care_cfg, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception as e:
            logger.debug(f"保存关心配置失败: {e}")

    def _remember_owner_umo(self, event: AstrMessageEvent) -> None:
        umo = str(getattr(event, "unified_msg_origin", "") or "").strip()
        if umo and self._care_cfg.get("owner_umo") != umo:
            self._care_cfg["owner_umo"] = umo
            self._save_care_cfg()
        self._ensure_care_task()

    def _load_voice_cfg(self) -> dict[str, Any]:
        default = {"mode": "auto", "dual": False}
        try:
            if VOICE_PREF_PATH.is_file():
                data = json.loads(VOICE_PREF_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    mode = str(data.get("mode") or "auto").lower()
                    if mode not in {"auto", "on", "off"}:
                        mode = "auto"
                    return {"mode": mode, "dual": bool(data.get("dual", False))}
        except Exception as e:
            logger.debug(f"读取语音偏好失败，使用默认值: {e}")
        return default

    def _save_voice_cfg(self) -> None:
        try:
            VOICE_PREF_PATH.parent.mkdir(parents=True, exist_ok=True)
            VOICE_PREF_PATH.write_text(
                json.dumps(self._voice_cfg, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception as e:
            logger.debug(f"保存语音偏好失败: {e}")

    def _ensure_builtin_tts_yielded(self, event: AstrMessageEvent) -> None:
        """关闭 AstrBot 原生 100% 强制全语音开关，改由本插件按需接管 TTS（不影响已启用的 TTS 模型提供商）。"""
        try:
            cfg = self.context.get_config(umo=event.unified_msg_origin)
            tts_cfg = cfg.get("provider_tts_settings") if isinstance(cfg, dict) else None
            if isinstance(tts_cfg, dict) and tts_cfg.get("enable") is True:
                tts_cfg["enable"] = False
                if hasattr(cfg, "save_config"):
                    cfg.save_config()
        except Exception as e:
            logger.debug(f"同步原生 TTS 开关跳过: {e}")

    async def _get_tts_provider(self, event: AstrMessageEvent):
        try:
            prov = await self.context.get_using_tts_provider_async(event.unified_msg_origin)
            if prov is not None:
                return prov
        except Exception:
            pass
        try:
            cfg = self.context.get_config(umo=event.unified_msg_origin)
            pid = str((cfg.get("provider_tts_settings") or {}).get("provider_id") or "").strip() if isinstance(cfg, dict) else ""
            all_tts = self.context.get_all_tts_providers() or []
            if pid:
                for p in all_tts:
                    try:
                        if p.meta().id == pid:
                            return p
                    except Exception:
                        continue
            if all_tts:
                return all_tts[0]
        except Exception as e:
            logger.debug(f"获取 TTS 提供商失败: {e}")
        return None

    def _should_speak(self, user_text: str) -> tuple[bool, bool]:
        """返回 (是否转语音, 是否为用户显式要求语音)。"""
        txt = (user_text or "").strip()
        if any(c in txt for c in VOICE_DENY_CUES):
            return False, False
        explicit_ask = any(c in txt for c in VOICE_ASK_CUES)
        mode = self._voice_cfg.get("mode", "auto")
        if mode == "on":
            return True, explicit_ask
        if mode == "off":
            return False, False
        return explicit_ask, explicit_ask

    @staticmethod
    def _clean_tts_text(raw: str) -> str:
        s = re.sub(r"```[\s\S]*?```", " ", raw)
        s = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", s)
        s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)
        s = re.sub(r"https?://\S+", "", s)
        s = re.sub(r"[`*_~#>]+", "", s)
        s = re.sub(r"\s+", " ", s).strip()
        return s

    def _voice_status_text(self, prov_name: str = "") -> str:
        mode_map = {
            "auto": "🎯 按需语音（默认文字，说「用语音回/念给我听」才发语音）",
            "on": "🔊 全语音（每条聊天自动发语音，说「文字回」可单次静音）",
            "off": "🔇 纯文字（不自动转语音，仅 /说 内容 可手动发语音）",
        }
        mode = self._voice_cfg.get("mode", "auto")
        dual = "开启 ✅（语音+文字同发）" if self._voice_cfg.get("dual") else "关闭（仅发语音条）"
        pinfo = f"\n🎙️ 当前语音引擎：{prov_name}" if prov_name else ""
        return (
            f"当前语音模式：{mode_map.get(mode, mode)}\n"
            f"📝 双发文字：{dual}{pinfo}\n\n"
            "👉 快捷指令（0 Token）：\n"
            "• /语音按需 — 平时文字，你说「用语音说…」才发语音\n"
            "• /语音开 — 全部自动语音回复\n"
            "• /语音关 — 纯文字模式\n"
            "• /语音双发 — 切换发语音时是否同时发文字\n"
            "• /说 你好呀 — 直接用你的音色念出指定句子"
        )

    @filter.on_decorating_result(priority=50)
    async def on_voice_decorate(self, event: AstrMessageEvent):
        if self._check_auth(event) is not None:
            return
        result = event.get_result()
        if result is None or not result.chain or not result.is_llm_result():
            return
        if any(isinstance(c, Comp.Record) for c in result.chain):
            return

        # 接管语音决策，防止后台自带的 100% 强制 TTS 冲突或重复合成
        self._ensure_builtin_tts_yielded(event)

        want_voice, explicit_ask = self._should_speak(event.message_str or "")
        if not want_voice:
            return

        plain_parts = [c.text for c in result.chain if isinstance(c, Comp.Plain) and c.text and c.text.strip()]
        if not plain_parts:
            return
        raw_text = "\n".join(plain_parts).strip()
        if not explicit_ask and ("```" in raw_text or len(raw_text) > 550):
            return
        tts_text = self._clean_tts_text(raw_text)
        if len(tts_text) < 2:
            return
        if len(tts_text) > 500:
            tts_text = tts_text[:500]

        prov = await self._get_tts_provider(event)
        if prov is None:
            return
        try:
            audio_path = await prov.get_audio(tts_text)
            if not audio_path:
                return
            non_plain = [c for c in result.chain if not isinstance(c, Comp.Plain)]
            new_chain: list[Any] = list(non_plain)
            new_chain.append(Comp.Record(file=audio_path, url=audio_path, text=tts_text))
            if self._voice_cfg.get("dual"):
                new_chain.append(Comp.Plain(raw_text))
            result.chain = new_chain
        except Exception as e:
            logger.warning(f"按需语音合成失败，自动回退文字回复: {e}")

    @filter.on_llm_request()
    async def on_inject_profile(self, event: AstrMessageEvent, req: ProviderRequest) -> None:
        """超轻量懂你档案注入（严格 ≤ 240 字，约 60~80 Token，不膨胀上下文）。"""
        if self._check_auth(event) is not None or not self._profile_items:
            return
        compact = "；".join(self._profile_items)[:PROFILE_MAX_CHARS]
        if not compact:
            return
        block = f"\n[主人核心档案（仅作参考，勿编造未提及信息）] {compact}\n"
        if block not in (req.system_prompt or ""):
            req.system_prompt = (req.system_prompt or "") + block

    def _state(self, event: AstrMessageEvent) -> BrowserState:
        k = str(event.get_sender_id() or event.unified_msg_origin or "default")
        if k not in self._states:
            self._states[k] = BrowserState()
        return self._states[k]

    def _pc_url(self) -> str:
        return str(self.config.get("pc_web_url") or "http://127.0.0.1:8090").rstrip("/")

    def _pc_pwd(self) -> str:
        return str(self.config.get("pc_web_password") or "").strip()

    def _max_bytes(self) -> int:
        try:
            mb = int(self.config.get("max_file_size_mb") or 100)
        except Exception:
            mb = 100
        return max(1, min(mb, 500)) * 1024 * 1024

    def _check_auth(self, event: AstrMessageEvent) -> str | None:
        if event.get_group_id():
            return "安全限制：文件与电脑助手工具仅允许在私聊中使用。"
        sid = str(event.get_sender_id() or "").strip()
        owners = {
            str(x).strip()
            for x in (self.config.get("owner_qq_list") or [])
            if str(x).strip()
        }
        if getattr(event, "role", "") == "admin" or (sid and sid in owners):
            return None
        return f"安全拦截：账号 {sid} 不在主人白名单中。"

    # ==================== 笔记本 PCFileWeb HTTP 桥接 ====================

    async def _pc_request(
        self,
        sess: aiohttp.ClientSession,
        method: str,
        api_path: str,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        timeout: int = 12,
    ) -> aiohttp.ClientResponse:
        base = self._pc_url()
        pwd = self._pc_pwd()
        if not pwd:
            raise RuntimeError(
                "尚未填写笔记本手机网盘密码：请打开 AstrBot WebUI → 插件管理 → "
                "astrbot_plugin_cloud_pc_assistant → 配置，填入「笔记本手机网盘的登录密码」即可。"
            )
        headers = {"Cookie": f"pcfileweb_session={self._pc_cookie}"} if self._pc_cookie else {}
        t = aiohttp.ClientTimeout(total=timeout)
        resp = await sess.request(
            method, f"{base}{api_path}", params=params, json=json_body, headers=headers, timeout=t
        )
        if resp.status == 401:
            resp.release()
            async with sess.post(
                f"{base}/api/login",
                json={"password": pwd},
                timeout=aiohttp.ClientTimeout(total=8),
            ) as lr:
                if lr.status != 200:
                    raise RuntimeError("笔记本手机网盘登录密码不正确，请在 AstrBot 插件配置里核对密码。")
                ck = lr.cookies.get("pcfileweb_session")
                token = ck.value if ck is not None else ""
                if not token:
                    for raw_sc in lr.headers.getall("Set-Cookie", []):
                        sc = SimpleCookie()
                        sc.load(raw_sc)
                        if "pcfileweb_session" in sc:
                            token = sc["pcfileweb_session"].value
                            break
                if not token:
                    raise RuntimeError("登录笔记本网盘后未获取到会话 Cookie。")
                self._pc_cookie = token
            headers = {"Cookie": f"pcfileweb_session={self._pc_cookie}"}
            resp = await sess.request(
                method, f"{base}{api_path}", params=params, json=json_body, headers=headers, timeout=t
            )
        return resp

    async def _pc_json(self, api_path: str, params: dict[str, Any] | None = None, timeout: int = 15) -> dict[str, Any]:
        try:
            async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as sess:
                resp = await self._pc_request(sess, "GET", api_path, params=params, timeout=timeout)
                async with resp:
                    data = await resp.json(content_type=None)
                    if resp.status >= 400:
                        raise RuntimeError(data.get("detail") or f"笔记本接口报错 ({resp.status})")
                    return data
        except (aiohttp.ClientConnectorError, asyncio.TimeoutError):
            raise RuntimeError("💻 笔记本当前离线或未开机（连接超时），你仍可发 /cloud 使用 24 小时云端空间！")

    async def _pc_post_json(
        self,
        api_path: str,
        payload: dict[str, Any] | None = None,
        timeout: int = 12,
    ) -> dict[str, Any]:
        try:
            async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as sess:
                resp = await self._pc_request(sess, "POST", api_path, json_body=payload or {}, timeout=timeout)
                async with resp:
                    data = await resp.json(content_type=None)
                    if resp.status >= 400:
                        raise RuntimeError(data.get("detail") or f"笔记本接口报错 ({resp.status})")
                    return data
        except (aiohttp.ClientConnectorError, asyncio.TimeoutError):
            raise RuntimeError("💻 笔记本当前离线或未开机（连接超时）。")

    async def _pc_get_bytes(self, api_path: str, timeout: int = 20) -> bytes:
        try:
            async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as sess:
                resp = await self._pc_request(sess, "GET", api_path, timeout=timeout)
                async with resp:
                    raw = await resp.read()
                    if resp.status >= 400:
                        try:
                            detail = json.loads(raw.decode("utf-8", errors="ignore")).get("detail")
                        except Exception:
                            detail = ""
                        raise RuntimeError(detail or f"笔记本接口报错 ({resp.status})")
                    return raw
        except (aiohttp.ClientConnectorError, asyncio.TimeoutError):
            raise RuntimeError("💻 笔记本当前离线或未开机（连接超时）。")

    async def _pc_download_to_shared(self, pc_file_path: str) -> tuple[Path, str]:
        """从笔记本通过 Tailscale 流式下载文件到 /shared/pc_bridge_tmp/ 供云端 LLBot 发送"""
        max_b = self._max_bytes()
        tmp_name = f"pc_{secrets.token_hex(6)}_{Path(pc_file_path.replace(chr(92), '/')).name}"
        safe = "".join("_" if c in '/:*?"<>|' else c for c in tmp_name)
        dest = BRIDGE_TMP / safe
        orig_name = Path(pc_file_path.replace("\\", "/")).name or "file"
        try:
            async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as sess:
                resp = await self._pc_request(
                    sess, "GET", "/api/raw", params={"path": pc_file_path, "download": "1"}, timeout=120
                )
                async with resp:
                    if resp.status >= 400:
                        txt = await resp.text()
                        raise RuntimeError(f"拉取笔记本文件失败 ({resp.status}): {txt[:200]}")
                    cl = resp.headers.get("Content-Length")
                    if cl and int(cl) > max_b:
                        raise RuntimeError(f"文件过大（{_fmt_size(int(cl))}），超过上限 {max_b // (1024*1024)}MB。")
                    total = 0
                    with dest.open("wb") as f:
                        async for chunk in resp.content.iter_chunked(512 * 1024):
                            total += len(chunk)
                            if total > max_b:
                                raise RuntimeError(f"文件超过上限 {max_b // (1024*1024)}MB。")
                            f.write(chunk)
            if dest.stat().st_size == 0:
                dest.unlink(missing_ok=True)
                raise RuntimeError("文件为空（0B），QQ 不支持发送空文件。")
            return dest, orig_name
        except (aiohttp.ClientConnectorError, asyncio.TimeoutError):
            dest.unlink(missing_ok=True)
            raise RuntimeError("💻 笔记本当前离线或网络中断，无法拉取电脑文件。")
        except Exception:
            dest.unlink(missing_ok=True)
            raise

    # ==================== 渲染界面 ====================

    def _render_root(self, st: BrowserState) -> str:
        st.source = "root"
        st.current_path = ""
        st.page = 1
        st.last_items = [
            Entry("cloud", str(CLOUD_ROOT), True, "☁️ 云端文件空间 (24h在线)"),
            Entry("pc", "__PC_HOME__", True, "💻 我的笔记本电脑 (开机可用)"),
        ]
        return (
            "📂 个人双模文件中心\n\n"
            "[1] ☁️ 云端文件空间（上海服务器 24h 随时存取）\n"
            "[2] 💻 我的笔记本电脑（Tailscale 远程逛 C/D 盘，开机可用）\n\n"
            "👉 发 /cd 1 或 /cloud 进入云端\n"
            "👉 发 /cd 2 或 /pc 进入笔记本硬盘"
        )

    def _render_cloud_dir(self, st: BrowserState, dir_path: Path, page: int = 1) -> str:
        real = Path(os.path.realpath(str(dir_path)))
        if not _is_within(real, CLOUD_ROOT):
            real = CLOUD_ROOT
        if not real.exists() or not real.is_dir():
            return f"云端目录不存在：{real}"

        folders: list[Entry] = []
        files: list[Entry] = []
        for entry in os.scandir(real):
            if entry.name.startswith("."):
                continue
            if entry.is_dir(follow_symlinks=False):
                folders.append(Entry("cloud", entry.path, True, entry.name))
            else:
                size = entry.stat(follow_symlinks=False).st_size
                files.append(Entry("cloud", entry.path, False, entry.name, size=size))
        folders.sort(key=lambda x: x.label.lower())
        files.sort(key=lambda x: x.label.lower())
        all_items = folders + files

        total = len(all_items)
        pages = max(1, math.ceil(total / PAGE_SIZE))
        page = max(1, min(page, pages))
        chunk = all_items[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]

        st.source = "cloud"
        st.current_path = str(real)
        st.page = page
        st.last_items = chunk

        rel = os.path.relpath(str(real), str(CLOUD_ROOT))
        title = "云端根目录" if rel == "." else f"云端/{rel}"
        lines = [f"☁️ {title}（第 {page}/{pages} 页，共 {total} 项）", "[0] ⬅️ 返回上一级 | /ls 回双模首页"]
        if not chunk:
            lines.append("（目录为空，直接给机器人发文件即可自动存到云端！）")
        for i, it in enumerate(chunk, 1):
            lines.append(f"[{i}] 📁 {it.label}/" if it.is_dir else f"[{i}] 📄 {it.label} ({_fmt_size(it.size)})")
        lines.append("\n👉 /cd 编号 进目录 | /get 编号 发QQ | /pc 切笔记本")
        return "\n".join(lines)

    async def _render_pc_home(self, st: BrowserState) -> str:
        data = await self._pc_json("/api/home", timeout=10)
        items: list[Entry] = []
        lines = ["💻 笔记本电脑总览（在线 ✅）", "[0] ⬅️ 回双模首页 | /cloud 切云端", ""]
        for q in data.get("quick_dirs", []):
            items.append(Entry("pc", q["path"], True, q["name"]))
            lines.append(f"[{len(items)}] ⭐ {q['name']} ({q['path']})")
        if data.get("drives"):
            lines.append("")
            for d in data["drives"]:
                items.append(Entry("pc", d["path"], True, d["name"]))
                lines.append(f"[{len(items)}] 💾 {d['name']}（可用 {_fmt_size(d.get('free', 0))}）")
        st.source = "pc"
        st.current_path = "__PC_HOME__"
        st.page = 1
        st.last_items = items
        lines.append("\n👉 发 /cd 编号 进入文件夹 | /find 关键词 搜索")
        return "\n".join(lines)

    async def _render_pc_dir(self, st: BrowserState, pc_path: str, page: int = 1) -> str:
        data = await self._pc_json("/api/list", params={"path": pc_path, "sort": "name", "order": "asc"})
        raw_items = data.get("items") or []
        all_items = [
            Entry("pc", x["path"], bool(x["is_dir"]), x["name"], int(x.get("size", 0)))
            for x in raw_items
        ]
        total = len(all_items)
        pages = max(1, math.ceil(total / PAGE_SIZE))
        page = max(1, min(page, pages))
        chunk = all_items[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]

        st.source = "pc"
        st.current_path = data.get("path") or pc_path
        st.page = page
        st.last_items = chunk

        lines = [f"💻 {st.current_path}（第 {page}/{pages} 页，共 {total} 项）", "[0] ⬅️ 返回上一级 | /pc 回盘符 | /cloud 切云端"]
        if not chunk:
            lines.append("（此目录为空）")
        for i, it in enumerate(chunk, 1):
            lines.append(f"[{i}] 📁 {it.label}/" if it.is_dir else f"[{i}] 📄 {it.label} ({_fmt_size(it.size)})")
        tips = ["/cd 编号 进目录", "/get 编号 发QQ"]
        if pages > 1:
            tips.append("/next 下一页")
        tips.append("/find 关键词")
        lines.append("\n👉 " + " | ".join(tips))
        return "\n".join(lines)

    async def _send_shared_file(self, event: AstrMessageEvent, shared_path: Path, display_name: str) -> str:
        size = shared_path.stat().st_size
        if size == 0:
            return f"文件 {display_name} 是空文件（0B），无法发送。"
        if size > self._max_bytes():
            return f"文件 {display_name}（{_fmt_size(size)}）超过发送上限。"
        sid = str(event.get_sender_id() or "").strip()
        bot = getattr(event, "bot", None)
        if bot is not None and event.get_platform_name() == "aiocqhttp" and sid.isdigit():
            await bot.call_action(
                "upload_private_file",
                user_id=int(sid),
                file=str(shared_path),
                name=display_name,
            )
            return f"✅ 已发送到 QQ：{display_name}（{_fmt_size(size)}）"
        chain = MessageChain([Comp.File(name=display_name, file=str(shared_path))])
        await self.context.send_message(event.unified_msg_origin, chain)
        return f"✅ 已发送文件：{display_name}（{_fmt_size(size)}）"

    async def _send_entry(self, event: AstrMessageEvent, entry: Entry) -> str:
        if entry.is_dir:
            return f"「{entry.label}」是文件夹，发 /cd 编号 进入查看。"
        if entry.source == "cloud":
            p = Path(entry.path)
            if not _is_within(p, CLOUD_ROOT) or not p.is_file():
                return f"云端文件不存在：{entry.label}"
            return await self._send_shared_file(event, p, p.name)
        # pc source: pull via Tailscale -> /shared/pc_bridge_tmp -> QQ -> cleanup
        tmp_path, orig_name = await self._pc_download_to_shared(entry.path)
        try:
            return await self._send_shared_file(event, tmp_path, orig_name)
        finally:
            await asyncio.sleep(2)
            tmp_path.unlink(missing_ok=True)

    # ==================== 机器人表情包 / 头像 / 个性签名管理 ====================

    async def _apply_avatar_file(self, event: AstrMessageEvent, shared_img_path: Path) -> str:
        if not shared_img_path.is_file() or shared_img_path.stat().st_size == 0:
            return "头像图片文件不存在或为空。"
        bot = getattr(event, "bot", None)
        if bot is None or event.get_platform_name() != "aiocqhttp":
            return "当前平台不支持直接修改 QQ 头像。"
        await bot.call_action("set_qq_avatar", file=str(shared_img_path))
        return "✅ QQ 头像已更新！"

    async def _apply_profile(self, event: AstrMessageEvent, signature: str = "", nickname: str = "") -> str:
        sig = (signature or "").strip()
        nick = (nickname or "").strip()
        if not sig and not nick:
            return "请至少提供要修改的个性签名或昵称。"
        if len(sig) > 70:
            return f"个性签名最多 70 字（当前 {len(sig)} 字）。"
        if len(nick) > 36:
            return f"昵称最多 36 字（当前 {len(nick)} 字）。"
        bot = getattr(event, "bot", None)
        if bot is None or event.get_platform_name() != "aiocqhttp":
            return "当前平台不支持修改 QQ 资料。"
        params: dict[str, Any] = {}
        if sig:
            params["personal_note"] = sig
        if nick:
            params["nickname"] = nick
        await bot.call_action("set_qq_profile", **params)
        done: list[str] = []
        if nick:
            done.append(f"昵称 →「{nick}」")
        if sig:
            done.append(f"个性签名 →「{sig}」")
        return "✅ QQ 资料已更新：" + "，".join(done)

    async def _resolve_avatar_source(self, event: AstrMessageEvent, query: str) -> tuple[Path, bool]:
        st = self._state(event)
        q = (query or "").strip()
        if not q or q.lower() in {"last", "上一张", "刚才", "刚发的图"}:
            p = Path(st.last_image_path) if st.last_image_path else None
            if p and p.is_file() and (_is_within(p, BRIDGE_TMP) or _is_within(p, CLOUD_ROOT)):
                return p, False
            raise RuntimeError("没有找到最近发送的图片。请直接发图并附带「换头像」，或先发图再发 /setavatar。")
        if q.lstrip("#").isdigit():
            idx = int(q.lstrip("#"))
            if not (1 <= idx <= len(st.last_items)):
                raise RuntimeError(f"编号 {idx} 超出范围（共 {len(st.last_items)} 项）。")
            entry = st.last_items[idx - 1]
            if entry.is_dir:
                raise RuntimeError(f"「{entry.label}」是文件夹，不能作为头像。")
            if Path(entry.label).suffix.lower() not in IMAGE_EXTS:
                raise RuntimeError(f"「{entry.label}」不是支持的图片格式（{', '.join(sorted(IMAGE_EXTS))}）。")
            if entry.source == "cloud":
                p = Path(entry.path)
                if not _is_within(p, CLOUD_ROOT) or not p.is_file():
                    raise RuntimeError(f"云端图片不存在：{entry.label}")
                return p, False
            tmp_path, _ = await self._pc_download_to_shared(entry.path)
            return tmp_path, True
        if re.match(r"^[A-Za-z]:[\\/]", q):
            norm = q.replace("/", "\\")
            if Path(norm).suffix.lower() not in IMAGE_EXTS:
                raise RuntimeError("该路径不是支持的图片格式。")
            tmp_path, _ = await self._pc_download_to_shared(norm)
            return tmp_path, True
        cp = Path(q) if q.startswith("/") else (CLOUD_ROOT / q)
        if not _is_within(cp, CLOUD_ROOT) or not cp.is_file():
            raise RuntimeError(f"云端图片不存在：{q}")
        if cp.suffix.lower() not in IMAGE_EXTS:
            raise RuntimeError(f"「{cp.name}」不是支持的图片格式。")
        return cp, False

    def _pick_meme(self, mood: str = "", strict: bool = False) -> Path | None:
        if not MEME_DIR.exists():
            return None
        all_memes: list[Path] = []
        for cur, _, files in os.walk(MEME_DIR):
            for fname in files:
                fp = Path(cur) / fname
                if fp.suffix.lower() in IMAGE_EXTS and fp.is_file():
                    all_memes.append(fp)
        if not all_memes:
            return None
        kw = (mood or "").strip().lower()
        if kw:
            matched = [p for p in all_memes if kw in str(p.relative_to(MEME_DIR)).lower()]
            if matched:
                return random.choice(matched)
            if strict:
                return None
        return random.choice(all_memes)

    async def _search_web_meme_candidates(
        self,
        sess: aiohttp.ClientSession,
        query: str,
    ) -> list[tuple[str, str]]:
        candidates: list[tuple[str, str]] = []
        # 1) 百度图片 CDN 缓存（国内稳定、无死链）
        try:
            async with sess.get(
                "https://image.baidu.com/search/acjson",
                params={
                    "tn": "resultjson_com",
                    "ipn": "rj",
                    "word": query,
                    "pn": random.choice([0, 0, 10, 20]),
                    "rn": 20,
                },
                headers={**WEB_HEADERS, "Referer": "https://image.baidu.com/"},
                timeout=aiohttp.ClientTimeout(total=8),
            ) as r:
                if r.status == 200:
                    data = await r.json(content_type=None)
                    for item in data.get("data") or []:
                        if not isinstance(item, dict):
                            continue
                        u = str(item.get("middleURL") or item.get("thumbURL") or "").strip()
                        if u.startswith(("http://", "https://")):
                            candidates.append((u, "https://image.baidu.com/"))
        except Exception as e:
            logger.debug(f"百度表情包搜索跳过: {e}")

        # 2) 360 图片 CDN 备用
        if len(candidates) < 3:
            try:
                async with sess.get(
                    "https://image.so.com/j",
                    params={"q": query, "sn": random.choice([0, 0, 10]), "pn": 20},
                    headers=WEB_HEADERS,
                    timeout=aiohttp.ClientTimeout(total=8),
                ) as r:
                    if r.status == 200:
                        data = await r.json(content_type=None)
                        for item in data.get("list") or []:
                            if not isinstance(item, dict):
                                continue
                            u = str(item.get("thumb") or "").strip()
                            if u.startswith(("http://", "https://")):
                                candidates.append((u, "https://image.so.com/"))
            except Exception as e:
                logger.debug(f"360 表情包搜索跳过: {e}")

        return candidates

    def _prune_auto_meme_cache(self) -> None:
        try:
            files = [p for p in AUTO_MEME_DIR.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTS]
            if len(files) <= AUTO_MEME_MAX_FILES:
                return
            files.sort(key=lambda p: p.stat().st_mtime)
            for old in files[: len(files) - AUTO_MEME_MAX_FILES]:
                old.unlink(missing_ok=True)
        except Exception:
            pass

    async def _fetch_online_meme(self, mood: str = "") -> tuple[Path, str]:
        raw_mood = (mood or "").strip()
        if not raw_mood:
            query = random.choice(DEFAULT_WEB_MOODS)
            tag = query.split()[0]
        else:
            query = raw_mood if any(k in raw_mood.lower() for k in ("表情", "斗图", "meme", "头像")) else f"{raw_mood} 表情包"
            tag = raw_mood

        async with aiohttp.ClientSession(headers=WEB_HEADERS) as sess:
            candidates = await self._search_web_meme_candidates(sess, query)
            if not candidates:
                raise RuntimeError(f"网上暂未搜到「{query}」相关表情包，请换个关键词试试。")
            random.shuffle(candidates)
            for url, ref in candidates[:8]:
                try:
                    async with sess.get(
                        url,
                        headers={**WEB_HEADERS, "Referer": ref},
                        timeout=aiohttp.ClientTimeout(total=10),
                    ) as ir:
                        if ir.status != 200:
                            continue
                        raw = await ir.read()
                        if not (1500 <= len(raw) <= 6 * 1024 * 1024):
                            continue
                        ext = _detect_image_ext(raw)
                        if not ext:
                            continue
                        AUTO_MEME_DIR.mkdir(parents=True, exist_ok=True)
                        safe_tag = "".join("_" if c in '\\/:*?"<>| ' else c for c in tag)[:16].strip("_") or "meme"
                        digest = hashlib.sha256(raw).hexdigest()[:10]
                        dest = AUTO_MEME_DIR / f"{safe_tag}_{digest}{ext}"
                        if not dest.exists():
                            dest.write_bytes(raw)
                            self._prune_auto_meme_cache()
                        return dest, query
                except Exception:
                    continue
        raise RuntimeError(f"搜到的「{query}」图片暂时下载失败，请稍后重试。")

    async def _send_meme_image(
        self,
        event: AstrMessageEvent,
        mood: str = "",
        source: str = "auto",
    ) -> tuple[bool, str]:
        src = (source or "auto").strip().lower()
        from_web = False
        used_query = ""
        if src == "local":
            chosen = self._pick_meme(mood, strict=False)
            if chosen is None:
                return (
                    False,
                    "本地表情包库目前是空的～\n"
                    "👉 可以发 /搜表情 关键词 自动上网找，或在 QQ 发图附带「存表情 开心」。",
                )
        elif src == "web":
            chosen, used_query = await self._fetch_online_meme(mood)
            from_web = True
        else:
            kw = (mood or "").strip()
            chosen = self._pick_meme(kw, strict=bool(kw))
            if chosen is None:
                chosen, used_query = await self._fetch_online_meme(kw)
                from_web = True

        chain = MessageChain([Comp.Image.fromFileSystem(str(chosen))])
        await self.context.send_message(event.unified_msg_origin, chain)
        if from_web:
            return True, f"已联网搜索「{used_query}」并发送表情包（已自动收藏到 表情包/自动搜图）"
        return True, f"已发送云端表情包：{chosen.relative_to(MEME_DIR)}"

    # ==================== 联网冲浪 / 低Token学习笔记 / 主动关心 ====================

    @staticmethod
    def _strip_html(raw: str) -> str:
        s = re.sub(r"<[^>]+>", " ", raw or "")
        s = html_lib.unescape(s)
        return re.sub(r"\s+", " ", s).strip()

    async def _fetch_rss_items(self, sess: aiohttp.ClientSession, url: str, limit: int = 6) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        try:
            async with sess.get(url, timeout=aiohttp.ClientTimeout(total=8)) as r:
                if r.status != 200:
                    return out
                txt = await r.text(errors="ignore")
            root = ET.fromstring(txt.encode("utf-8", errors="ignore"))
            for item in root.findall(".//item")[:limit]:
                title = self._strip_html(item.findtext("title") or "")
                desc = self._strip_html(item.findtext("description") or "")[:90]
                if title:
                    out.append((title, desc))
        except Exception as e:
            logger.debug(f"RSS 抓取跳过 ({url}): {e}")
        return out

    async def _fetch_baidu_hot(self, sess: aiohttp.ClientSession, limit: int = 10) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        try:
            async with sess.get(
                "https://top.baidu.com/api/board?platform=wise&tab=realtime",
                timeout=aiohttp.ClientTimeout(total=8),
            ) as r:
                if r.status != 200:
                    return out
                data = await r.json(content_type=None)
            c0 = ((data.get("data") or {}).get("cards") or [{}])[0].get("content") or []
            inner = (
                c0[0].get("content")
                if (c0 and isinstance(c0[0], dict) and isinstance(c0[0].get("content"), list))
                else c0
            )
            for it in (inner or [])[:limit]:
                if not isinstance(it, dict):
                    continue
                word = str(it.get("word") or "").strip()
                desc = str(it.get("desc") or "").strip()[:80]
                if word:
                    out.append((word, desc))
        except Exception as e:
            logger.debug(f"百度热搜抓取跳过: {e}")
        return out

    async def _fetch_baike_card(self, sess: aiohttp.ClientSession, term: str) -> str:
        kw = (term or "").strip()
        if not kw:
            return ""
        try:
            async with sess.get(
                "https://baike.baidu.com/api/openapi/BaikeLemmaCardApi",
                params={"scope": 103, "format": "json", "appid": 379020, "bk_key": kw, "bk_length": 400},
                timeout=aiohttp.ClientTimeout(total=7),
            ) as r:
                if r.status != 200:
                    return ""
                data = await r.json(content_type=None)
            if not isinstance(data, dict) or not data.get("key"):
                return ""
            key = str(data.get("key") or kw)
            desc = str(data.get("desc") or "").strip()
            ab = str(data.get("abstract") or "").strip()[:320]
            if not ab and not desc:
                return ""
            head = f"📖 百科「{key}」" + (f"（{desc}）" if desc else "")
            return f"{head}\n{ab}" if ab else head
        except Exception as e:
            logger.debug(f"百度百科抓取跳过: {e}")
            return ""

    async def _fetch_bing_cn(self, sess: aiohttp.ClientSession, query: str, limit: int = 5) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        kw = (query or "").strip()
        if not kw:
            return out
        try:
            async with sess.get(
                "https://cn.bing.com/search",
                params={"q": kw, "ensearch": "0"},
                timeout=aiohttp.ClientTimeout(total=9),
            ) as r:
                if r.status != 200:
                    return out
                page = await r.text(errors="ignore")
            blocks = re.findall(r'<li class="b_algo"[^>]*>(.*?)</li>', page, re.S)
            for blk in blocks[:limit]:
                hm = re.search(r"<h2[^>]*>.*?<a[^>]*>(.*?)</a>", blk, re.S)
                title = self._strip_html(hm.group(1)) if hm else ""
                pm = re.search(r"<p[^>]*>(.*?)</p>", blk, re.S)
                snip = self._strip_html(pm.group(1))[:140] if pm else ""
                if title:
                    out.append((title, snip))
        except Exception as e:
            logger.debug(f"Bing 搜索跳过: {e}")
        return out

    def _append_learn_note(self, topic: str, body: str) -> None:
        GROWTH_DIR.mkdir(parents=True, exist_ok=True)
        now_s = datetime.now(CN_TZ).strftime("%Y-%m-%d %H:%M")
        entry = f"\n## [{now_s}] {topic.strip()}\n{body.strip()}\n"
        if not LEARN_NOTE_PATH.exists():
            LEARN_NOTE_PATH.write_text("# 助手的学习笔记\n" + entry, encoding="utf-8")
        else:
            with LEARN_NOTE_PATH.open("a", encoding="utf-8") as f:
                f.write(entry)

    async def _surf_content(self, topic: str = "", category: str = "") -> str:
        t = (topic or "").strip()
        cat = (category or t).strip().lower()
        async with aiohttp.ClientSession(headers=WEB_HEADERS) as sess:
            if not t or cat in {"综合", "首页", "all", "daily"}:
                ai_items, eff_items, hot_items = await asyncio.gather(
                    self._fetch_rss_items(sess, "https://www.qbitai.com/feed", 3),
                    self._fetch_rss_items(sess, "https://sspai.com/feed", 3),
                    self._fetch_baidu_hot(sess, 4),
                )
                lines = [f"🏄 冲浪速递（{datetime.now(CN_TZ).strftime('%m-%d %H:%M')}）"]
                if ai_items:
                    lines.append("\n🤖 科技 / AI：")
                    lines.extend(f"• {ti}" for ti, _ in ai_items)
                if eff_items:
                    lines.append("\n⚡ 效率 / 干货：")
                    lines.extend(f"• {ti}" for ti, _ in eff_items)
                if hot_items:
                    lines.append("\n🔥 实时热搜：")
                    lines.extend(f"• {w}" for w, _ in hot_items)
                lines.append("\n👉 可发：/冲浪 科技 | /冲浪 干货 | /冲浪 热搜 | /冲浪 冷知识 | /冲浪 关键词")
                return "\n".join(lines)[:950]

            if cat in {"科技", "ai", "数码", "tech"}:
                a, b = await asyncio.gather(
                    self._fetch_rss_items(sess, "https://www.qbitai.com/feed", 5),
                    self._fetch_rss_items(sess, "https://www.ifanr.com/feed", 4),
                )
                items = (a + b)[:8]
                if not items:
                    return "暂时没拉到科技资讯，请稍后再试。"
                lines = ["🤖 科技 / AI / 数码新鲜事："]
                for i, (ti, ds) in enumerate(items, 1):
                    lines.append(f"{i}. {ti}" + (f"\n   {ds}" if ds else ""))
                return "\n".join(lines)[:950]

            if cat in {"干货", "效率", "学习", "职场"}:
                items = await self._fetch_rss_items(sess, "https://sspai.com/feed", 7)
                if not items:
                    return "暂时没拉到效率干货，请稍后再试。"
                lines = ["⚡ 学习 / 效率 / 数码干货（少数派）："]
                for i, (ti, ds) in enumerate(items, 1):
                    lines.append(f"{i}. {ti}" + (f"\n   {ds}" if ds else ""))
                return "\n".join(lines)[:950]

            if cat in {"热搜", "热点", "吃瓜", "hot"}:
                items = await self._fetch_baidu_hot(sess, 10)
                if not items:
                    return "暂时没拉到实时热搜，请稍后再试。"
                lines = ["🔥 百度实时热搜 Top 10："]
                for i, (w, ds) in enumerate(items, 1):
                    lines.append(f"{i}. {w}" + (f" — {ds}" if ds else ""))
                return "\n".join(lines)[:950]

            if cat in {"冷知识", "心理", "心理学", "技巧", "科普"}:
                chosen = random.choice(TRIVIA_TOPICS)
                card = await self._fetch_baike_card(sess, chosen)
                if card:
                    return f"🧠 今日冷知识/心理学卡片：\n{card}\n\n👉 想收藏可发：/学一下 {chosen}"
                hits = await self._fetch_bing_cn(sess, f"{chosen} 心理学 科普", 3)
                if hits:
                    lines = [f"🧠 知识点：{chosen}"] + [f"• {ti}：{sn}" for ti, sn in hits]
                    return "\n".join(lines)[:900]
                return f"这次没刷到「{chosen}」的百科卡片，再发一次 /冲浪 冷知识 换一个吧～"

            # 任意关键词联网搜索（百科 + Bing 中国，严格控字数省 Token）
            baike, hits = await asyncio.gather(
                self._fetch_baike_card(sess, t),
                self._fetch_bing_cn(sess, t, 5),
            )
            parts: list[str] = [f"🔎 联网查询「{t}」："]
            if baike:
                parts.append(baike)
            if hits:
                parts.append("🌐 网页摘要：")
                for i, (ti, sn) in enumerate(hits, 1):
                    parts.append(f"[{i}] {ti}" + (f"：{sn}" if sn else ""))
            if len(parts) == 1:
                return f"网上暂未查到「{t}」的清晰摘要，换个关键词试试？"
            return "\n".join(parts)[:950]

    # ---------- 天气与主动关心后台引擎（纯 Python 0 Token） ----------

    async def _geocode_city(self, city: str) -> tuple[str, float, float]:
        name = (city or "").strip()
        if not name:
            raise RuntimeError("请提供城市名称，例如：/城市 上海")
        async with aiohttp.ClientSession(headers=WEB_HEADERS) as sess:
            async with sess.get(
                "https://geocoding-api.open-meteo.com/v1/search",
                params={"name": name, "count": 3, "language": "zh"},
                timeout=aiohttp.ClientTimeout(total=8),
            ) as r:
                if r.status != 200:
                    raise RuntimeError(f"城市查询失败（HTTP {r.status}）")
                data = await r.json(content_type=None)
        results = data.get("results") or []
        if not results:
            raise RuntimeError(f"未找到城市「{name}」，试试用更标准的地级市名（如 上海、杭州、深圳）。")
        best = next((x for x in results if str(x.get("country_code", "")).upper() == "CN"), results[0])
        return str(best.get("name") or name), float(best["latitude"]), float(best["longitude"])

    async def _fetch_daily_weather(self, lat: float, lon: float) -> dict[str, Any]:
        async with aiohttp.ClientSession(headers=WEB_HEADERS) as sess:
            async with sess.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": lat,
                    "longitude": lon,
                    "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,wind_speed_10m_max",
                    "timezone": "Asia/Shanghai",
                    "forecast_days": 2,
                },
                timeout=aiohttp.ClientTimeout(total=9),
            ) as r:
                if r.status != 200:
                    raise RuntimeError(f"天气接口返回 HTTP {r.status}")
                data = await r.json(content_type=None)
        daily = data.get("daily") or {}
        if not daily.get("time"):
            raise RuntimeError("未获取到天气数据")
        code = int((daily.get("weather_code") or [0])[0] or 0)
        tmax = float((daily.get("temperature_2m_max") or [0])[0] or 0)
        tmin = float((daily.get("temperature_2m_min") or [0])[0] or 0)
        pop = int((daily.get("precipitation_probability_max") or [0])[0] or 0)
        wind = float((daily.get("wind_speed_10m_max") or [0])[0] or 0)
        return {
            "date": str(daily["time"][0]),
            "code": code,
            "desc": WMO_WEATHER_ZH.get(code, "多云"),
            "tmax": tmax,
            "tmin": tmin,
            "pop": pop,
            "wind": wind,
        }

    @staticmethod
    def _build_abnormal_weather_alert(city: str, w: dict[str, Any]) -> str:
        reasons: list[str] = []
        tips: list[str] = []
        code = int(w["code"])
        pop = int(w["pop"])
        tmin = float(w["tmin"])
        tmax = float(w["tmax"])
        wind = float(w["wind"])
        if code in {71, 73, 75, 77, 85, 86}:
            reasons.append(f"有{w['desc']}")
            tips.append("路滑注意保暖防滑")
        elif code >= 51 or pop >= 60:
            reasons.append(f"预计{w['desc']}（降水概率 {pop}%）")
            tips.append("出门记得带伞")
        if wind >= 32:
            reasons.append(f"风力较大（约 {wind:.0f}km/h）")
            tips.append("注意防风")
        if tmin <= 5:
            reasons.append(f"最低温仅 {tmin:.1f}°C")
            tips.append("多穿点别着凉")
        elif tmax - tmin >= 12:
            reasons.append(f"昼夜温差大（{tmin:.1f}°C～{tmax:.1f}°C）")
            tips.append("早晚注意加外套")
        if tmax >= 34:
            reasons.append(f"高温 {tmax:.1f}°C")
            tips.append("注意防晒多喝水")
        if not reasons:
            return ""
        return (
            f"🌦️ 天气关心（{city}）：今天{'，'.join(reasons)}，"
            f"气温 {tmin:.1f}°C～{tmax:.1f}°C，{'、'.join(tips)}呀～"
        )

    def _parse_memo_date(self, raw_date: str, repeat: str = "once") -> str:
        s = (raw_date or "").strip().replace("/", "-").replace(".", "-")
        now = datetime.now(CN_TZ)
        if s in {"今天", "today"}:
            return now.strftime("%Y-%m-%d")
        if s in {"明天", "tomorrow"}:
            return (now + timedelta(days=1)).strftime("%Y-%m-%d")
        if s in {"后天"}:
            return (now + timedelta(days=2)).strftime("%Y-%m-%d")
        m_full = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})$", s)
        if m_full:
            y, mo, d = int(m_full.group(1)), int(m_full.group(2)), int(m_full.group(3))
            dt = datetime(y, mo, d)
            return dt.strftime("%m-%d") if repeat == "yearly" else dt.strftime("%Y-%m-%d")
        m_md = re.match(r"^(\d{1,2})-(\d{1,2})$", s)
        if m_md:
            mo, d = int(m_md.group(1)), int(m_md.group(2))
            if repeat == "yearly":
                datetime(2028, mo, d)  # 校验合法月日（含闰年 02-29）
                return f"{mo:02d}-{d:02d}"
            cand = datetime(now.year, mo, d, tzinfo=CN_TZ)
            if cand.date() < now.date():
                cand = datetime(now.year + 1, mo, d, tzinfo=CN_TZ)
            return cand.strftime("%Y-%m-%d")
        raise ValueError("日期格式请用 YYYY-MM-DD 或 MM-DD（如 12-30、2026-12-30 或 明天）")

    def _add_memo_item(
        self,
        title: str,
        date_str: str,
        time_str: str = "",
        repeat: str = "once",
        followup: bool = True,
    ) -> dict[str, Any]:
        clean_title = (title or "").strip()[:60]
        if not clean_title:
            raise ValueError("请填写事件内容。")
        rep = "yearly" if (repeat or "").strip().lower() in {"yearly", "每年", "年"} else "once"
        norm_date = self._parse_memo_date(date_str, rep)
        norm_time = ""
        if (time_str or "").strip():
            tm = re.match(r"^(\d{1,2})[:：](\d{2})$", time_str.strip())
            if not tm:
                raise ValueError("时间格式请用 HH:MM（如 09:00）")
            hh, mm = int(tm.group(1)), int(tm.group(2))
            if not (0 <= hh <= 23 and 0 <= mm <= 59):
                raise ValueError("时间超出范围（00:00~23:59）")
            norm_time = f"{hh:02d}:{mm:02d}"
        item = {
            "id": f"m_{secrets.token_hex(3)}",
            "title": clean_title,
            "date": norm_date,
            "time": norm_time,
            "repeat": rep,
            "followup": bool(followup and rep == "once"),
            "created_at": datetime.now(CN_TZ).strftime("%Y-%m-%d"),
        }
        self._care_cfg.setdefault("memos", []).append(item)
        self._save_care_cfg()
        return item

    def _format_memos_list(self) -> str:
        memos = self._care_cfg.get("memos") or []
        if not memos:
            return "目前还没有重要备忘/纪念日。\n👉 添加示例：/记事 12-30 09:00 期末高数考试  或  /纪念日 06-18 我的生日"
        lines = ["📌 重要备忘与纪念日："]
        for i, m in enumerate(memos, 1):
            rep = "🎂每年" if m.get("repeat") == "yearly" else "📅单次"
            t = f" {m['time']}" if m.get("time") else ""
            lines.append(f"[{i}] {rep} {m.get('date')}{t} — {m.get('title')}")
        lines.append("\n👉 删除示例：/记事 删 1")
        return "\n".join(lines)

    async def _push_care_message(self, dedup_key: str, text: str, voice_egg: bool = False) -> None:
        umo = str(self._care_cfg.get("owner_umo") or "").strip()
        if not umo or not text:
            return
        sk = self._care_cfg.setdefault("sent_keys", {})
        if dedup_key in sk:
            return
        try:
            chain_parts: list[Any] = []
            if voice_egg:
                try:
                    all_tts = self.context.get_all_tts_providers() or []
                    prov = all_tts[0] if all_tts else None
                    tts_txt = self._clean_tts_text(text)
                    if prov is not None and len(tts_txt) >= 2:
                        audio_path = await prov.get_audio(tts_txt[:300])
                        if audio_path:
                            chain_parts.append(Comp.Record(file=audio_path, url=audio_path, text=tts_txt))
                except Exception as ve:
                    logger.debug(f"语音祝福彩蛋回退为纯文字: {ve}")
            chain_parts.append(Comp.Plain(text))
            await self.context.send_message(umo, MessageChain(chain_parts))
            sk[dedup_key] = datetime.now(CN_TZ).strftime("%Y-%m-%d")
            self._save_care_cfg()
        except Exception as e:
            logger.warning(f"主动关心消息发送失败 ({dedup_key}): {e}")

    async def _care_tick(self) -> None:
        if not self._care_cfg.get("care_enabled", True):
            return
        if not self._care_cfg.get("owner_umo"):
            return
        now = datetime.now(CN_TZ)
        today_str = now.strftime("%Y-%m-%d")
        tomorrow_str = (now + timedelta(days=1)).strftime("%Y-%m-%d")
        md_str = now.strftime("%m-%d")
        hm_str = now.strftime("%H:%M")
        now_mins = now.hour * 60 + now.minute

        # 1) 异常天气关心（每天 07:50~08:15 窗口查一次，仅异常天气才打扰）
        if (
            self._care_cfg.get("weather_enabled", True)
            and self._care_cfg.get("weather_city")
            and self._care_cfg.get("weather_lat") is not None
            and (7 * 60 + 50) <= now_mins <= (8 * 60 + 15)
        ):
            wkey = f"weather:{today_str}"
            if wkey not in self._care_cfg.get("sent_keys", {}):
                try:
                    w = await self._fetch_daily_weather(
                        float(self._care_cfg["weather_lat"]),
                        float(self._care_cfg["weather_lon"]),
                    )
                    alert = self._build_abnormal_weather_alert(str(self._care_cfg["weather_city"]), w)
                    if alert:
                        await self._push_care_message(wkey, alert)
                    else:
                        # 好天气不打扰，但标记今日已查，避免重复请求接口
                        self._care_cfg.setdefault("sent_keys", {})[wkey] = today_str
                        self._save_care_cfg()
                except Exception as e:
                    logger.debug(f"天气检查跳过: {e}")

        # 2) 节日祝福（08:30~09:00，自动附带语音彩蛋）
        if self._care_cfg.get("holiday_enabled", True) and (8 * 60 + 30) <= now_mins <= (9 * 60):
            hol = LUNAR_HOLIDAYS.get(today_str) or SOLAR_HOLIDAYS.get(md_str)
            if hol:
                hkey = f"holiday:{today_str}:{hol[0]}"
                await self._push_care_message(hkey, f"🎉 {hol[0]}！{hol[1]}", voice_egg=True)

        # 3) 重要日程 / 考试 / 截止日 / 纪念日提醒 + 事后关心
        for m in list(self._care_cfg.get("memos") or []):
            mid = str(m.get("id") or m.get("title"))
            title = str(m.get("title") or "").strip()
            mdate = str(m.get("date") or "").strip()
            mtime = str(m.get("time") or "").strip()
            rep = str(m.get("repeat") or "once")
            if not title or not mdate:
                continue

            if rep == "yearly":
                if mdate == md_str and (8 * 60 + 30) <= now_mins <= (9 * 60):
                    await self._push_care_message(
                        f"memo_y:{mid}:{today_str}",
                        f"🎂 特别的提醒：今天是「{title}」！祝你今天闪闪发光、开心顺心～",
                        voice_egg=True,
                    )
                continue

            # 提前一天晚上 20:00~20:30 提醒（附带语音加油彩蛋）
            if mdate == tomorrow_str and (20 * 60) <= now_mins <= (20 * 60 + 30):
                t_hint = f"（{mtime}）" if mtime else ""
                await self._push_care_message(
                    f"memo_eve:{mid}:{today_str}",
                    f"💛 提前提醒：明天就是「{title}」{t_hint}啦！今晚早点休息别太紧张，加油～",
                    voice_egg=True,
                )

            # 当天提醒 + 事后关心
            if mdate == today_str:
                if mtime and re.match(r"^\d{2}:\d{2}$", mtime):
                    ev_mins = int(mtime[:2]) * 60 + int(mtime[3:5])
                    # 提前 45~60 分钟提醒
                    pre_start = max(7 * 60, ev_mins - 60)
                    pre_end = max(pre_start + 15, ev_mins - 10)
                    if pre_start <= now_mins <= pre_end:
                        await self._push_care_message(
                            f"memo_day:{mid}:{today_str}",
                            f"⏰ 快到时间啦：「{title}」（今天 {mtime}），深呼吸，祝你顺顺利利！",
                        )
                    # 事后关心（事件后 3 小时，最晚不超过 22:30）
                    if m.get("followup", True):
                        fu_mins = min(22 * 60 + 15, ev_mins + 180)
                        if fu_mins <= now_mins <= (fu_mins + 25):
                            await self._push_care_message(
                                f"memo_fu:{mid}:{today_str}",
                                f"💛 今天的「{title}」结束了吧？进展顺利吗，忙完辛苦啦，记得好好歇一会儿～",
                            )
                else:
                    if (8 * 60 + 30) <= now_mins <= (9 * 60):
                        await self._push_care_message(
                            f"memo_day:{mid}:{today_str}",
                            f"☀️ 早上好！今天有重要安排「{title}」，祝你一切顺利，加油！",
                        )
                    if m.get("followup", True) and (20 * 60 + 30) <= now_mins <= (21 * 60):
                        await self._push_care_message(
                            f"memo_fu:{mid}:{today_str}",
                            f"💛 今天的「{title}」忙完了吧？感觉怎么样呀，辛苦一天啦，晚上好好放松一下～",
                        )

        # 4) 晚间作息轻提醒
        if self._care_cfg.get("night_enabled", True):
            nt = str(self._care_cfg.get("night_time") or "23:00").strip()
            if re.match(r"^\d{2}:\d{2}$", nt):
                nt_mins = int(nt[:2]) * 60 + int(nt[3:5])
                if nt_mins <= now_mins <= (nt_mins + 10):
                    nkey = f"night:{today_str}"
                    line = GOODNIGHT_LINES[now.toordinal() % len(GOODNIGHT_LINES)].format(t=nt)
                    await self._push_care_message(nkey, line)

    async def _care_loop(self) -> None:
        await asyncio.sleep(15)
        while True:
            try:
                await self._care_tick()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.debug(f"主动关心循环异常（自动忽略继续）: {e}")
            await asyncio.sleep(60)

    # ==================== 链接真实抓取 / 复习错题 / 记账 / 灵感 / 懂你档案 ====================

    @staticmethod
    def _is_public_ip(ip_obj) -> bool:
        return not (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
            or (isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in ipaddress.ip_network("100.64.0.0/10"))
        )

    @classmethod
    def _is_safe_public_url(cls, url: str) -> bool:
        try:
            u = urlparse(url.strip())
            if u.scheme not in {"http", "https"} or not u.hostname:
                return False
            host = u.hostname.lower().strip("[]")
            if host in {"localhost"} or host.endswith((".local", ".internal", ".ts.net")):
                return False
            try:
                ip = ipaddress.ip_address(host)
                return cls._is_public_ip(ip)
            except ValueError:
                pass
            return True
        except Exception:
            return False

    @classmethod
    async def _is_safe_public_url_async(cls, url: str) -> bool:
        if not cls._is_safe_public_url(url):
            return False
        try:
            u = urlparse(url.strip())
            host = (u.hostname or "").strip("[]")
            port = u.port or (443 if u.scheme == "https" else 80)
            loop = asyncio.get_running_loop()
            infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            if not infos:
                return False
            for info in infos:
                ip_str = info[4][0].split("%", 1)[0]
                ip = ipaddress.ip_address(ip_str)
                if not cls._is_public_ip(ip):
                    return False
            return True
        except Exception:
            return False

    async def _fetch_url_article(self, url: str) -> tuple[str, str]:
        u = (url or "").strip()
        if not await self._is_safe_public_url_async(u):
            raise RuntimeError("仅支持抓取公开的 http/https 网页链接（已拦截内网或保留地址）。")
        async with aiohttp.ClientSession(headers=WEB_HEADERS) as sess:
            cur_url = u
            raw = b""
            for _ in range(4):
                async with sess.get(
                    cur_url, timeout=aiohttp.ClientTimeout(total=12), allow_redirects=False
                ) as r:
                    if r.status in {301, 302, 303, 307, 308}:
                        loc = (r.headers.get("Location") or "").strip()
                        if not loc:
                            raise RuntimeError("网页重定向缺少目标地址。")
                        next_url = urljoin(cur_url, loc)
                        if not await self._is_safe_public_url_async(next_url):
                            raise RuntimeError("重定向目标属于内网或非公开地址，已安全拦截。")
                        cur_url = next_url
                        continue
                    if r.status >= 400:
                        raise RuntimeError(f"网页返回 HTTP {r.status}，无法抓取正文（未编造内容）。")
                    ctype = (r.headers.get("Content-Type") or "").lower()
                    if "html" not in ctype and "text" not in ctype and "xml" not in ctype:
                        raise RuntimeError(f"该链接不是网页正文（Content-Type: {ctype or '未知'}）。")
                    raw = await r.read()
                    if len(raw) > 2 * 1024 * 1024:
                        raw = raw[: 2 * 1024 * 1024]
                    break
            else:
                raise RuntimeError("网页重定向次数过多，已停止抓取。")
            html_txt = raw.decode("utf-8", errors="ignore")
        tm = re.search(r"<title[^>]*>(.*?)</title>", html_txt, re.I | re.S)
        title = self._strip_html(tm.group(1))[:100] if tm else urlparse(u).netloc
        cleaned = re.sub(
            r"<(script|style|noscript|svg|iframe|nav|header|footer|aside)[^>]*>[\s\S]*?</\1>",
            " ",
            html_txt,
            flags=re.I,
        )
        main_m = re.search(r"<(article|main)[^>]*>([\s\S]*?)</\1>", cleaned, re.I)
        scope = main_m.group(2) if main_m else cleaned
        paras = [self._strip_html(p) for p in re.findall(r"<p[^>]*>([\s\S]*?)</p>", scope, re.I)]
        paras = [p for p in paras if len(p) >= 15]
        body = "\n".join(paras) if len("".join(paras)) >= 120 else self._strip_html(scope)
        body = re.sub(r"\s+", " ", body).strip()
        if len(body) < 80:
            raise RuntimeError("该网页正文内容过少（可能需要登录、动态渲染或反爬拦截），为避免编造错误信息已停止总结。")
        return title, body[:1800]

    async def _summarize_url_article(self, event: AstrMessageEvent, url: str, save_read_later: bool = True) -> str:
        title, body = await self._fetch_url_article(url)
        summary = body[:420] + ("…" if len(body) > 420 else "")
        try:
            prov = await self.context.get_using_provider_async(event.unified_msg_origin)
            if prov is not None:
                resp = await self.context.llm_generate(
                    chat_provider_id=prov.meta().id,
                    prompt=(
                        "严格依据下面真实网页正文，提炼 3 条核心事实要点（总计不超过 180 字，无废话；"
                        "严禁编造正文未提及的数据、时间或链接）：\n"
                        f"标题：{title}\n正文：{body[:1600]}"
                    ),
                )
                txt = str(getattr(resp, "completion_text", "") or "").strip()
                if txt:
                    summary = txt
        except Exception as e:
            logger.debug(f"网页总结回退为原文摘要: {e}")

        if save_read_later:
            GROWTH_DIR.mkdir(parents=True, exist_ok=True)
            now_s = datetime.now(CN_TZ).strftime("%Y-%m-%d %H:%M")
            entry = f"\n## [{now_s}] {title}\n- 原文：{url.strip()}\n{summary}\n"
            if not READ_LATER_PATH.exists():
                READ_LATER_PATH.write_text("# 稍后阅读与网页收藏\n" + entry, encoding="utf-8")
            else:
                with READ_LATER_PATH.open("a", encoding="utf-8") as f:
                    f.write(entry)
        saved_tip = "\n\n📌 已归档到云端「助手的成长/稍后阅读.md」" if save_read_later else ""
        return f"🔗 《{title}》\n{summary}{saved_tip}"

    def _load_study_cards(self) -> list[dict[str, Any]]:
        try:
            if STUDY_JSON_PATH.is_file():
                d = json.loads(STUDY_JSON_PATH.read_text(encoding="utf-8"))
                if isinstance(d, list):
                    return [x for x in d if isinstance(x, dict)]
        except Exception as e:
            logger.debug(f"读取复习卡失败: {e}")
        return []

    def _save_study_cards(self) -> None:
        try:
            STUDY_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
            STUDY_JSON_PATH.write_text(
                json.dumps(self._study_cards, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            GROWTH_DIR.mkdir(parents=True, exist_ok=True)
            lines = ["# 错题与复习卡片\n"]
            for i, c in enumerate(self._study_cards, 1):
                lines.append(
                    f"## [{i}] 【{c.get('tag', '综合')}】{c.get('q', '')}\n"
                    f"- 答案/解析：{c.get('a', '（未填）')}\n"
                    f"- 记录时间：{c.get('created_at', '')} | 已抽查 {c.get('hits', 0)} 次\n"
                )
            STUDY_MD_PATH.write_text("\n".join(lines), encoding="utf-8")
        except Exception as e:
            logger.debug(f"保存复习卡失败: {e}")

    def _add_study_card(self, tag: str, question: str, answer: str) -> dict[str, Any]:
        q = (question or "").strip()[:300]
        a = (answer or "").strip()[:600]
        tg = (tag or "综合").strip()[:24] or "综合"
        if not q:
            raise ValueError("请填写题目或考点内容。")
        card = {
            "id": f"c_{secrets.token_hex(3)}",
            "tag": tg,
            "q": q,
            "a": a or "（暂无解析，可自己口头复述后对照教材）",
            "hits": 0,
            "created_at": datetime.now(CN_TZ).strftime("%Y-%m-%d"),
        }
        self._study_cards.append(card)
        self._save_study_cards()
        return card

    def _load_profile_items(self) -> list[str]:
        try:
            if PROFILE_JSON_PATH.is_file():
                d = json.loads(PROFILE_JSON_PATH.read_text(encoding="utf-8"))
                if isinstance(d, list):
                    return [str(x).strip()[:40] for x in d if str(x).strip()][:PROFILE_MAX_ITEMS]
        except Exception as e:
            logger.debug(f"读取懂你档案失败: {e}")
        return []

    def _save_profile_items(self) -> None:
        try:
            PROFILE_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
            PROFILE_JSON_PATH.write_text(
                json.dumps(self._profile_items[:PROFILE_MAX_ITEMS], ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception as e:
            logger.debug(f"保存懂你档案失败: {e}")

    def _add_profile_fact(self, fact: str) -> str:
        f = re.sub(r"\s+", " ", (fact or "").strip())[:40]
        if not f:
            raise ValueError("档案内容不能为空。")
        if f in self._profile_items:
            return f"档案里已经有「{f}」啦。"
        if len(self._profile_items) >= PROFILE_MAX_ITEMS:
            raise ValueError(f"为控制低 Token，懂你档案最多存 {PROFILE_MAX_ITEMS} 条，请先 /档案 删 编号 清理旧条目。")
        self._profile_items.append(f)
        self._save_profile_items()
        return f"✅ 已写入懂你档案（{len(self._profile_items)}/{PROFILE_MAX_ITEMS}）：{f}"

    def _ensure_ledger_csv(self) -> None:
        GROWTH_DIR.mkdir(parents=True, exist_ok=True)
        if not LEDGER_CSV_PATH.exists():
            with LEDGER_CSV_PATH.open("w", encoding="utf-8-sig", newline="") as fp:
                csv.writer(fp).writerow(["日期", "时间", "分类", "金额", "备注"])

    def _read_ledger_rows(self) -> list[dict[str, str]]:
        if not LEDGER_CSV_PATH.is_file():
            return []
        with LEDGER_CSV_PATH.open("r", encoding="utf-8-sig", newline="") as fp:
            return list(csv.DictReader(fp))

    def _add_bill(self, category: str, amount_raw: str, note: str = "") -> str:
        cat = (category or "").strip()[:20]
        if not cat:
            raise ValueError("请提供消费分类，例如：/记账 午饭 24")
        try:
            amt = round(float(str(amount_raw).replace("元", "").replace("¥", "").strip()), 2)
        except Exception:
            raise ValueError("金额格式不对，例如：/记账 午饭 24.5")
        if amt <= 0 or amt > 1_000_000:
            raise ValueError("金额需大于 0 且不超过 1000000。")
        now = datetime.now(CN_TZ)
        self._ensure_ledger_csv()
        with LEDGER_CSV_PATH.open("a", encoding="utf-8-sig", newline="") as fp:
            csv.writer(fp).writerow([now.strftime("%Y-%m-%d"), now.strftime("%H:%M"), cat, f"{amt:.2f}", (note or "").strip()[:60]])
        ym = now.strftime("%Y-%m")
        rows = [r for r in self._read_ledger_rows() if str(r.get("日期") or "").startswith(ym)]
        month_total = round(sum(float(r.get("金额") or 0) for r in rows), 2)
        return f"✅ 已记账：{cat} ¥{amt:.2f}" + (f"（{note.strip()}）" if note.strip() else "") + f"\n📊 {ym} 累计支出：¥{month_total:.2f}（共 {len(rows)} 笔）"

    def _undo_last_bill(self) -> str:
        rows = self._read_ledger_rows()
        if not rows:
            return "账本目前是空的，没有可撤回的记录。"
        removed = rows.pop()
        self._ensure_ledger_csv()
        with LEDGER_CSV_PATH.open("w", encoding="utf-8-sig", newline="") as fp:
            w = csv.writer(fp)
            w.writerow(["日期", "时间", "分类", "金额", "备注"])
            for r in rows:
                w.writerow([r.get("日期", ""), r.get("时间", ""), r.get("分类", ""), r.get("金额", ""), r.get("备注", "")])
        return f"↩️ 已撤回上一笔：{removed.get('日期')} {removed.get('分类')} ¥{removed.get('金额')}"

    def _render_ledger(self, ym: str = "") -> str:
        target_ym = (ym or "").strip() or datetime.now(CN_TZ).strftime("%Y-%m")
        rows = [r for r in self._read_ledger_rows() if str(r.get("日期") or "").startswith(target_ym)]
        if not rows:
            return f"📒 {target_ym} 暂无记账记录。\n👉 记一笔：/记账 午饭 24  或  /记账 买书 58 教材"
        total = round(sum(float(r.get("金额") or 0) for r in rows), 2)
        by_cat: dict[str, float] = {}
        for r in rows:
            c = str(r.get("分类") or "其他")
            by_cat[c] = round(by_cat.get(c, 0.0) + float(r.get("金额") or 0), 2)
        ranked = sorted(by_cat.items(), key=lambda kv: kv[1], reverse=True)
        lines = [f"📊 {target_ym} 消费账单（共 {len(rows)} 笔，合计 ¥{total:.2f}）："]
        for c, v in ranked[:8]:
            pct = (v / total * 100) if total > 0 else 0
            lines.append(f"• {c}：¥{v:.2f}（{pct:.0f}%）")
        lines.append("\n🧾 最近 5 笔：")
        for r in rows[-5:]:
            note = f" · {r['备注']}" if r.get("备注") else ""
            lines.append(f"  {r.get('日期')[5:]} {r.get('分类')} ¥{r.get('金额')}{note}")
        lines.append("\n📁 完整表格在手机网盘：☁️ 云端空间/助手的成长/日常账本.csv")
        return "\n".join(lines)

    def _add_idea(self, content: str) -> str:
        txt = (content or "").strip()
        if not txt:
            raise ValueError("灵感内容不能为空。")
        GROWTH_DIR.mkdir(parents=True, exist_ok=True)
        now_s = datetime.now(CN_TZ).strftime("%Y-%m-%d %H:%M")
        line = f"- [{now_s}] {txt}\n"
        if not IDEAS_PATH.exists():
            IDEAS_PATH.write_text("# 碎片灵感箱\n\n" + line, encoding="utf-8")
        else:
            with IDEAS_PATH.open("a", encoding="utf-8") as f:
                f.write(line)
        return f"💡 已收入云端灵感箱（助手的成长/灵感碎片.md）：\n{txt}"

    def _list_ideas(self, limit: int = 8) -> str:
        if not IDEAS_PATH.is_file():
            return "灵感箱目前是空的～发 /灵感 你的想法 随时随手记录（0 Token）。"
        items = [ln.strip() for ln in IDEAS_PATH.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip().startswith("- [")]
        if not items:
            return "灵感箱目前是空的～"
        return f"💡 最近 {min(len(items), limit)} 条灵感（共 {len(items)} 条）：\n" + "\n".join(items[-limit:])

    # ==================== 自动接收 QQ 上传文件到 24h 云端 ====================

    def _unique_path(self, directory: Path, raw_name: str) -> Path:
        base = Path(raw_name.strip()).name if raw_name else "qq_file"
        safe = "".join("_" if c in '\\/:*?"<>|' else c for c in base).strip() or "qq_file"
        stem, suf = Path(safe).stem, Path(safe).suffix
        target = directory / safe
        c = 1
        while target.exists():
            target = directory / f"{stem} ({c}){suf}"
            c += 1
        return target

    @filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE, priority=10)
    async def on_qq_upload(self, event: AstrMessageEvent):
        if self._check_auth(event) is None:
            self._remember_owner_umo(event)
        msg_obj = getattr(event, "message_obj", None)
        segs = getattr(msg_obj, "message", None) or []
        raw_msg = getattr(msg_obj, "raw_message", None)
        raw_segs = raw_msg.get("message", []) if isinstance(raw_msg, dict) else []
        file_segs = [s for s in segs if isinstance(s, Comp.File)]
        raw_files = [s for s in raw_segs if isinstance(s, dict) and s.get("type") == "file"]
        img_segs = [s for s in segs if isinstance(s, Comp.Image)]
        text = (event.message_str or "").strip()

        save_meme = bool(img_segs) and (text.startswith("/savememe") or text.startswith("存表情"))
        if save_meme:
            err = self._check_auth(event)
            if err:
                yield event.plain_result(err)
                event.stop_event()
                return
            raw_cat = re.sub(r"^(/savememe|存表情包|存表情)\s*", "", text).strip()
            cat = "".join("_" if c in '\\/:*?"<>|' else c for c in raw_cat).strip(" .")
            target_dir = (MEME_DIR / cat) if cat else MEME_DIR
            if not _is_within(target_dir, MEME_DIR):
                yield event.plain_result("分类名不合法。")
                event.stop_event()
                return
            target_dir.mkdir(parents=True, exist_ok=True)
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            ok_names: list[str] = []
            meme_errs: list[str] = []
            for i, img in enumerate(img_segs, 1):
                try:
                    src = await img.convert_to_file_path()
                    ext = Path(src).suffix.lower()
                    if ext not in IMAGE_EXTS:
                        ext = ".jpg"
                    dest = self._unique_path(target_dir, f"meme_{ts}_{i}{ext}")
                    shutil.copy2(src, dest)
                    ok_names.append(dest.name)
                except Exception as e:
                    meme_errs.append(f"图片{i}: {e}")
            label = f"表情包/{cat}" if cat else "表情包"
            if ok_names:
                msg = f"✅ 已存入 {len(ok_names)} 张到「{label}」：{', '.join(ok_names[:5])}"
                if meme_errs:
                    msg += "\n⚠️ " + "；".join(meme_errs)
                yield event.plain_result(msg)
            else:
                yield event.plain_result("❌ 存入表情包失败：" + "；".join(meme_errs))
            event.stop_event()
            return

        set_avatar = bool(img_segs) and (
            text.startswith("/setavatar")
            or any(k in text for k in ("换头像", "改头像", "当头像", "设为头像"))
        )
        if set_avatar:
            err = self._check_auth(event)
            if err:
                yield event.plain_result(err)
                event.stop_event()
                return
            tmp_avatar: Path | None = None
            try:
                src = await img_segs[0].convert_to_file_path()
                ext = Path(src).suffix.lower()
                if ext not in IMAGE_EXTS:
                    ext = ".jpg"
                tmp_avatar = BRIDGE_TMP / f"avatar_{secrets.token_hex(6)}{ext}"
                shutil.copy2(src, tmp_avatar)
                yield event.plain_result(await self._apply_avatar_file(event, tmp_avatar))
            except Exception as e:
                yield event.plain_result(f"❌ 更换头像失败：{e}")
            finally:
                if tmp_avatar is not None:
                    await asyncio.sleep(1)
                    tmp_avatar.unlink(missing_ok=True)
            event.stop_event()
            return

        if img_segs and self._check_auth(event) is None:
            try:
                src = await img_segs[0].convert_to_file_path()
                ext = Path(src).suffix.lower()
                if ext not in IMAGE_EXTS:
                    ext = ".jpg"
                sid_safe = re.sub(r"[^0-9A-Za-z_-]", "_", str(event.get_sender_id() or "owner"))
                for old in BRIDGE_TMP.glob(f"last_img_{sid_safe}.*"):
                    old.unlink(missing_ok=True)
                cached = BRIDGE_TMP / f"last_img_{sid_safe}{ext}"
                shutil.copy2(src, cached)
                self._state(event).last_image_path = str(cached)
            except Exception as e:
                logger.debug(f"缓存最近图片失败（不影响正常对话）: {e}")

        save_imgs = bool(img_segs) and (text.startswith("/save") or text.startswith("保存") or text in {"存图", "上传"})
        if not file_segs and not raw_files and not save_imgs:
            return
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            event.stop_event()
            return

        save_dir = CLOUD_ROOT / "QQ接收文件"
        save_dir.mkdir(parents=True, exist_ok=True)
        saved: list[Entry] = []
        errs: list[str] = []

        for fseg in file_segs:
            try:
                src = await fseg.get_file()
                if not src or not os.path.exists(src):
                    raise RuntimeError("无法获取文件内容")
                dest = self._unique_path(save_dir, fseg.name or Path(src).name)
                shutil.copy2(src, dest)
                saved.append(Entry("cloud", str(dest), False, dest.name, dest.stat().st_size))
            except Exception as e:
                errs.append(f"{getattr(fseg, 'name', '文件')}: {e}")

        if not file_segs and raw_files:
            bot = getattr(event, "bot", None)
            for rf in raw_files:
                d = rf.get("data") or {}
                fid = d.get("file_id") or d.get("file") or ""
                fname = d.get("file_name") or d.get("name") or "qq_file"
                furl = d.get("url") or ""
                try:
                    ret = await bot.call_action("get_file", file_id=fid) if (bot and fid) else None
                    src = str(ret.get("file") or "") if isinstance(ret, dict) else ""
                    rurl = str(ret.get("url") or furl or "") if isinstance(ret, dict) else str(furl or "")
                    rb64 = str(ret.get("base64") or "") if isinstance(ret, dict) else ""
                    dest = self._unique_path(save_dir, fname)
                    if src and os.path.exists(src):
                        shutil.copy2(src, dest)
                    elif rurl.startswith(("http://", "https://")):
                        async with aiohttp.ClientSession() as sess:
                            async with sess.get(rurl, timeout=aiohttp.ClientTimeout(total=120)) as rr:
                                if rr.status >= 400:
                                    raise RuntimeError(f"下载失败 ({rr.status})")
                                with dest.open("wb") as f:
                                    async for ch in rr.content.iter_chunked(512 * 1024):
                                        f.write(ch)
                    elif rb64:
                        dest.write_bytes(base64.b64decode(rb64))
                    else:
                        raise RuntimeError("未获取到文件路径或下载链接")
                    saved.append(Entry("cloud", str(dest), False, dest.name, dest.stat().st_size))
                except Exception as e:
                    errs.append(f"{fname}: {e}")

        if save_imgs:
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            for i, img in enumerate(img_segs, 1):
                try:
                    src = await img.convert_to_file_path()
                    ext = Path(src).suffix.lower() or ".jpg"
                    dest = self._unique_path(save_dir, f"QQ图片_{ts}_{i}{ext}")
                    shutil.copy2(src, dest)
                    saved.append(Entry("cloud", str(dest), False, dest.name, dest.stat().st_size))
                except Exception as e:
                    errs.append(f"图片{i}: {e}")

        if saved:
            st = self._state(event)
            st.source = "cloud"
            st.current_path = str(save_dir)
            st.last_items = saved
            lines = ["✅ 已保存到 24 小时云端空间（/QQ接收文件）："]
            for i, it in enumerate(saved, 1):
                lines.append(f"[{i}] 📄 {it.label} ({_fmt_size(it.size)})")
            if errs:
                lines.extend(f"⚠️ {e}" for e in errs)
            yield event.plain_result("\n".join(lines))
        elif errs:
            yield event.plain_result("❌ 保存失败：\n" + "\n".join(errs))

        cleaned = re.sub(r"^(/save|保存图片|保存|存图|上传)\s*", "", text).strip()
        if not cleaned:
            event.stop_event()

    # ==================== 快捷指令 ====================

    @filter.command("myqq")
    async def cmd_myqq(self, event: AstrMessageEvent):
        yield event.plain_result(f"你的 QQ：{event.get_sender_id()}\n会话 ID：{event.unified_msg_origin}")

    @filter.command("ls", alias={"home", "首页"})
    async def cmd_ls(self, event: AstrMessageEvent, target: GreedyStr):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        st = self._state(event)
        arg = target.strip()
        if not arg:
            yield event.plain_result(self._render_root(st))
            return
        if arg.isdigit() and st.source != "root":
            try:
                if st.source == "cloud":
                    yield event.plain_result(self._render_cloud_dir(st, Path(st.current_path), int(arg)))
                elif st.source == "pc" and st.current_path != "__PC_HOME__":
                    yield event.plain_result(await self._render_pc_dir(st, st.current_path, int(arg)))
                else:
                    yield event.plain_result(self._render_root(st))
            except Exception as e:
                yield event.plain_result(str(e))
            return
        yield event.plain_result(self._render_root(st))

    @filter.command("cloud", alias={"云端"})
    async def cmd_cloud(self, event: AstrMessageEvent):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        yield event.plain_result(self._render_cloud_dir(self._state(event), CLOUD_ROOT, 1))

    @filter.command("pc", alias={"电脑", "盘符"})
    async def cmd_pc(self, event: AstrMessageEvent):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        try:
            yield event.plain_result(await self._render_pc_home(self._state(event)))
        except Exception as e:
            yield event.plain_result(str(e))

    async def _go_up(self, st: BrowserState) -> str:
        if st.source == "root":
            return self._render_root(st)
        if st.source == "cloud":
            cur = Path(st.current_path)
            if os.path.realpath(str(cur)) == os.path.realpath(str(CLOUD_ROOT)):
                return self._render_root(st)
            return self._render_cloud_dir(st, cur.parent, 1)
        if st.current_path == "__PC_HOME__":
            return self._render_root(st)
        # Windows drive root like D:\
        p = st.current_path.rstrip("\\")
        if re.fullmatch(r"[A-Za-z]:", p):
            return await self._render_pc_home(st)
        parent = p.rsplit("\\", 1)[0]
        if re.fullmatch(r"[A-Za-z]:", parent):
            parent += "\\"
        return await self._render_pc_dir(st, parent, 1)

    @filter.command("cd", alias={"进"})
    async def cmd_cd(self, event: AstrMessageEvent, target: GreedyStr):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        st = self._state(event)
        arg = target.strip().strip('"').strip("'")
        try:
            if not arg:
                yield event.plain_result(self._render_root(st))
                return
            if arg in {"0", "..", "返回"}:
                yield event.plain_result(await self._go_up(st))
                return
            if arg.isdigit():
                idx = int(arg)
                if 1 <= idx <= len(st.last_items):
                    it = st.last_items[idx - 1]
                    if not it.is_dir:
                        yield event.plain_result(f"「{it.label}」是文件，发 /get {idx} 直接发送到 QQ！")
                        return
                    if it.source == "cloud":
                        yield event.plain_result(self._render_cloud_dir(st, Path(it.path), 1))
                    elif it.path == "__PC_HOME__":
                        yield event.plain_result(await self._render_pc_home(st))
                    else:
                        yield event.plain_result(await self._render_pc_dir(st, it.path, 1))
                    return
                yield event.plain_result(f"编号 {idx} 超出范围（共 {len(st.last_items)} 项）。")
                return
            if re.match(r"^[A-Za-z]:", arg):
                norm = arg.replace("/", "\\")
                path_norm = norm if len(norm) > 2 else f"{norm[0].upper()}:\\"
                yield event.plain_result(await self._render_pc_dir(st, path_norm, 1))
                return
            yield event.plain_result("请发 /cd 编号 进入目录，或 /pc /cloud 切换空间。")
        except Exception as e:
            yield event.plain_result(str(e))

    @filter.command("up", alias={"back", "返回"})
    async def cmd_up(self, event: AstrMessageEvent):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        try:
            yield event.plain_result(await self._go_up(self._state(event)))
        except Exception as e:
            yield event.plain_result(str(e))

    @filter.command("next", alias={"下一页"})
    async def cmd_next(self, event: AstrMessageEvent):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        st = self._state(event)
        try:
            if st.source == "cloud":
                yield event.plain_result(self._render_cloud_dir(st, Path(st.current_path), st.page + 1))
            elif st.source == "pc" and st.current_path != "__PC_HOME__":
                yield event.plain_result(await self._render_pc_dir(st, st.current_path, st.page + 1))
            else:
                yield event.plain_result(self._render_root(st))
        except Exception as e:
            yield event.plain_result(str(e))

    @filter.command("prev", alias={"上一页"})
    async def cmd_prev(self, event: AstrMessageEvent):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        st = self._state(event)
        try:
            if st.source == "cloud":
                yield event.plain_result(self._render_cloud_dir(st, Path(st.current_path), max(1, st.page - 1)))
            elif st.source == "pc" and st.current_path != "__PC_HOME__":
                yield event.plain_result(await self._render_pc_dir(st, st.current_path, max(1, st.page - 1)))
            else:
                yield event.plain_result(self._render_root(st))
        except Exception as e:
            yield event.plain_result(str(e))

    @filter.command("find", alias={"搜", "search"})
    async def cmd_find(self, event: AstrMessageEvent, keyword: GreedyStr):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        kw = keyword.strip()
        if not kw:
            yield event.plain_result("请提供关键词，例如：/find 期末")
            return
        st = self._state(event)
        try:
            if st.source == "pc" and st.current_path == "__PC_HOME__":
                data = await self._pc_json("/api/global-search", params={"q": kw, "scope": "quick"}, timeout=25)
                hits = [
                    Entry("pc", x["path"], bool(x["is_dir"]), x["name"], int(x.get("size", 0)), x.get("parent", ""))
                    for x in (data.get("items") or [])[:25]
                ]
                scope = "💻 笔记本常用目录"
            elif st.source == "pc" and st.current_path:
                data = await self._pc_json("/api/search", params={"path": st.current_path, "q": kw}, timeout=25)
                hits = [
                    Entry("pc", x["path"], bool(x["is_dir"]), x["name"], int(x.get("size", 0)), x.get("parent", ""))
                    for x in (data.get("items") or [])[:25]
                ]
                scope = f"💻 {st.current_path}"
            else:
                hits = []
                low = kw.lower()
                for cur, dirs, files in os.walk(CLOUD_ROOT):
                    for f in files:
                        if low in f.lower():
                            fp = Path(cur) / f
                            hits.append(Entry("cloud", str(fp), False, f, fp.stat().st_size, cur))
                            if len(hits) >= 25:
                                break
                scope = "☁️ 云端空间"
            if not hits:
                yield event.plain_result(f"在「{scope}」中未找到包含「{kw}」的文件。")
                return
            st.last_items = hits
            lines = [f"🔍 搜索「{kw}」（{scope}，共 {len(hits)} 条）："]
            for i, it in enumerate(hits, 1):
                tag = "📁" if it.is_dir else f"📄 ({_fmt_size(it.size)})"
                lines.append(f"[{i}] {tag} {it.label}")
            lines.append("\n👉 发 /get 编号 拿文件 | /cd 编号 进文件夹")
            yield event.plain_result("\n".join(lines))
        except Exception as e:
            yield event.plain_result(str(e))

    @filter.command("get", alias={"拿", "pcget"})
    async def cmd_get(self, event: AstrMessageEvent, target: GreedyStr):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        raw = target.strip()
        if not raw:
            yield event.plain_result("请指定文件编号，例如：/get 3 或 /get 3 5")
            return
        st = self._state(event)
        tokens = raw.split()
        if all(t.lstrip("#").isdigit() for t in tokens):
            if len(tokens) > 5:
                yield event.plain_result("一次最多同时发 5 个文件。")
                return
            out: list[str] = []
            for t in tokens:
                idx = int(t.lstrip("#"))
                if not (1 <= idx <= len(st.last_items)):
                    out.append(f"[{idx}] 编号超出范围")
                    continue
                try:
                    out.append(await self._send_entry(event, st.last_items[idx - 1]))
                except Exception as e:
                    out.append(f"[{idx}] 失败：{e}")
            yield event.plain_result("\n".join(out))
            return
        yield event.plain_result("请先发 /cloud 或 /pc 浏览目录后，用 /get 编号 拿取文件。")

    @filter.command("meme", alias={"表情", "表情包"})
    async def cmd_meme(self, event: AstrMessageEvent, mood: GreedyStr):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        try:
            ok, msg = await self._send_meme_image(event, mood.strip(), source="auto")
            if not ok:
                yield event.plain_result(msg)
            else:
                event.stop_event()
        except Exception as e:
            yield event.plain_result(f"❌ 发表情包失败：{e}")

    @filter.command("webmeme", alias={"搜表情", "找表情", "网图"})
    async def cmd_webmeme(self, event: AstrMessageEvent, mood: GreedyStr):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        try:
            ok, msg = await self._send_meme_image(event, mood.strip(), source="web")
            if not ok:
                yield event.plain_result(msg)
            else:
                event.stop_event()
        except Exception as e:
            yield event.plain_result(f"❌ 联网搜表情包失败：{e}")

    @filter.command("setsign", alias={"改签名", "个性签名"})
    async def cmd_setsign(self, event: AstrMessageEvent, signature: GreedyStr):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        sig = signature.strip()
        if not sig:
            yield event.plain_result("请提供新签名，例如：/setsign 今天也在努力摸鱼")
            return
        try:
            yield event.plain_result(await self._apply_profile(event, signature=sig))
        except Exception as e:
            yield event.plain_result(f"❌ 修改签名失败：{e}")

    @filter.command("setnick", alias={"改昵称"})
    async def cmd_setnick(self, event: AstrMessageEvent, nickname: GreedyStr):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        nick = nickname.strip()
        if not nick:
            yield event.plain_result("请提供新昵称，例如：/setnick 小助手")
            return
        try:
            yield event.plain_result(await self._apply_profile(event, nickname=nick))
        except Exception as e:
            yield event.plain_result(f"❌ 修改昵称失败：{e}")

    @filter.command("setavatar", alias={"换头像"})
    async def cmd_setavatar(self, event: AstrMessageEvent, target: GreedyStr):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        tmp_path: Path | None = None
        should_cleanup = False
        try:
            img_path, should_cleanup = await self._resolve_avatar_source(event, target.strip())
            if should_cleanup:
                tmp_path = img_path
            yield event.plain_result(await self._apply_avatar_file(event, img_path))
        except Exception as e:
            yield event.plain_result(f"❌ 更换头像失败：{e}")
        finally:
            if should_cleanup and tmp_path is not None:
                await asyncio.sleep(1)
                tmp_path.unlink(missing_ok=True)

    @filter.command("voice", alias={"语音", "tts"})
    async def cmd_voice(self, event: AstrMessageEvent, action: GreedyStr):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        self._ensure_builtin_tts_yielded(event)
        act = action.strip().lower()
        prov = await self._get_tts_provider(event)
        prov_name = prov.meta().id if prov is not None else "未检测到（请在后台启用 TTS 提供商）"
        if not act or act in {"状态", "status", "help"}:
            yield event.plain_result(self._voice_status_text(prov_name))
            return
        if act in {"开", "on", "全开", "打开", "all"}:
            self._voice_cfg["mode"] = "on"
            self._save_voice_cfg()
            yield event.plain_result(f"🔊 已切换为【全语音模式】（引擎：{prov_name}）。\n发 /语音按需 可改回平时文字、按需语音。")
            return
        if act in {"关", "off", "关闭", "文字", "纯文字"}:
            self._voice_cfg["mode"] = "off"
            self._save_voice_cfg()
            yield event.plain_result("🔇 已切换为【纯文字模式】（平时全文字，仅 /说 内容 手动发语音）。")
            return
        if act in {"按需", "auto", "自动", "智能"}:
            self._voice_cfg["mode"] = "auto"
            self._save_voice_cfg()
            yield event.plain_result("🎯 已切换为【按需语音模式】：平时只回文字，你说「用语音说 / 念给我听 / 发条语音」时才发语音。")
            return
        if act in {"双发", "dual", "同步文字", "文字双发"}:
            self._voice_cfg["dual"] = not bool(self._voice_cfg.get("dual"))
            self._save_voice_cfg()
            st_txt = "已开启 ✅（发语音时同时附带文字）" if self._voice_cfg["dual"] else "已关闭（发语音时仅发语音条）"
            yield event.plain_result(f"📝 语音双发文字：{st_txt}")
            return
        yield event.plain_result(self._voice_status_text(prov_name))

    @filter.command("语音开", alias={"voiceon"})
    async def cmd_voice_on(self, event: AstrMessageEvent):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        self._ensure_builtin_tts_yielded(event)
        self._voice_cfg["mode"] = "on"
        self._save_voice_cfg()
        yield event.plain_result("🔊 已开启【全语音模式】，接下来每次聊天都会发语音（说「文字回」可单次静音，发 /语音按需 恢复按需模式）。")

    @filter.command("语音关", alias={"voiceoff"})
    async def cmd_voice_off(self, event: AstrMessageEvent):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        self._ensure_builtin_tts_yielded(event)
        self._voice_cfg["mode"] = "off"
        self._save_voice_cfg()
        yield event.plain_result("🔇 已切换为【纯文字模式】。")

    @filter.command("语音按需", alias={"语音自动", "voiceauto"})
    async def cmd_voice_auto(self, event: AstrMessageEvent):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        self._ensure_builtin_tts_yielded(event)
        self._voice_cfg["mode"] = "auto"
        self._save_voice_cfg()
        yield event.plain_result("🎯 已切换为【按需语音模式】：平时全文字，你说「用语音回 / 念给我听 / 发条语音」时才发语音。")

    @filter.command("语音双发", alias={"语音文字", "voicedual"})
    async def cmd_voice_dual(self, event: AstrMessageEvent):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        self._voice_cfg["dual"] = not bool(self._voice_cfg.get("dual"))
        self._save_voice_cfg()
        st_txt = "已开启 ✅（发语音时同时发文字）" if self._voice_cfg["dual"] else "已关闭（仅发语音条）"
        yield event.plain_result(f"📝 语音双发文字：{st_txt}")

    @filter.command("say", alias={"说", "念", "朗读"})
    async def cmd_say(self, event: AstrMessageEvent, text: GreedyStr):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        content = self._clean_tts_text(text.strip())
        if not content:
            yield event.plain_result("请告诉我你想让我念什么，例如：/说 晚安，今天辛苦啦")
            return
        if len(content) > 500:
            content = content[:500]
        prov = await self._get_tts_provider(event)
        if prov is None:
            yield event.plain_result("❌ 未检测到已启用的 TTS 语音引擎，请先在 AstrBot 后台启用文字转语音提供商。")
            return
        try:
            audio_path = await prov.get_audio(content)
            if not audio_path:
                yield event.plain_result("❌ 语音合成返回为空，请检查 TTS 引擎日志。")
                return
            chain = MessageChain([Comp.Record(file=audio_path, url=audio_path, text=content)])
            await self.context.send_message(event.unified_msg_origin, chain)
            event.stop_event()
        except Exception as e:
            yield event.plain_result(f"❌ 语音合成失败：{e}")

    @filter.command("surf", alias={"冲浪", "热点", "资讯"})
    async def cmd_surf(self, event: AstrMessageEvent, topic: GreedyStr):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        self._remember_owner_umo(event)
        try:
            yield event.plain_result(await self._surf_content(topic.strip()))
        except Exception as e:
            yield event.plain_result(f"❌ 冲浪获取失败：{e}")

    @filter.command("learn", alias={"学一下", "学习", "记笔记"})
    async def cmd_learn(self, event: AstrMessageEvent, topic: GreedyStr):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        self._remember_owner_umo(event)
        kw = topic.strip()
        if not kw:
            yield event.plain_result("请告诉我你想让我学什么，例如：/学一下 费曼学习法  或  /学一下 MCP协议")
            return
        try:
            raw_info = await self._surf_content(kw)
            summary = raw_info
            # 单次极简压缩总结（低 Token，若模型不可用则直接保存清洗后的摘要）
            try:
                prov = await self.context.get_using_provider_async(event.unified_msg_origin)
                if prov is not None:
                    resp = await self.context.llm_generate(
                        chat_provider_id=prov.meta().id,
                        prompt=(
                            f"请把下面关于「{kw}」的资料压缩成 3~4 条极简干货笔记（总计不超过 160 字，无废话）：\n"
                            f"{raw_info[:850]}"
                        ),
                    )
                    txt = str(getattr(resp, "completion_text", "") or "").strip()
                    if txt:
                        summary = txt
            except Exception as e:
                logger.debug(f"学习笔记精简总结跳过，保存原始摘要: {e}")
            self._append_learn_note(kw, summary)
            yield event.plain_result(f"📚 已学完「{kw}」并记进云端笔记（助手的成长/学习笔记.md）：\n\n{summary}")
        except Exception as e:
            yield event.plain_result(f"❌ 学习失败：{e}")

    @filter.command("notes", alias={"笔记", "学习笔记"})
    async def cmd_notes(self, event: AstrMessageEvent, keyword: GreedyStr):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        if not LEARN_NOTE_PATH.is_file():
            yield event.plain_result("学习笔记目前还是空的～发 /学一下 关键词 让我开始攒知识吧！")
            return
        text = LEARN_NOTE_PATH.read_text(encoding="utf-8", errors="ignore")
        blocks = [b.strip() for b in re.split(r"\n(?=## \[)", text) if b.strip().startswith("## [")]
        if not blocks:
            yield event.plain_result("学习笔记目前还是空的～")
            return
        kw = keyword.strip().lower()
        if kw:
            matched = [b for b in blocks if kw in b.lower()]
            if not matched:
                yield event.plain_result(f"学习笔记里还没找到包含「{keyword.strip()}」的内容。")
                return
            yield event.plain_result(f"🔎 笔记检索「{keyword.strip()}」（共 {len(matched)} 条）：\n\n" + "\n\n".join(matched[-3:])[:1200])
            return
        yield event.plain_result(f"📚 最近的学习笔记（共 {len(blocks)} 条，手机网盘可看全文）：\n\n" + "\n\n".join(blocks[-3:])[:1200])

    @filter.command("care", alias={"关心", "备忘", "提醒"})
    async def cmd_care(self, event: AstrMessageEvent):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        self._remember_owner_umo(event)
        c = self._care_cfg
        city = c.get("weather_city") or "未设置（发 /城市 上海 开启异常天气关心）"
        lines = [
            "💛 主动关心面板（纯后台 0 Token 运行）：",
            f"• 总开关：{'开启 ✅' if c.get('care_enabled', True) else '关闭 🔇'}",
            f"• 异常天气关心：{'开启 ✅' if c.get('weather_enabled', True) else '关闭'}（城市：{city}）",
            f"• 晚间作息轻提醒：{'开启 ✅' if c.get('night_enabled', True) else '关闭'}（{c.get('night_time', '23:00')}）",
            f"• 节日/纪念日祝福：{'开启 ✅' if c.get('holiday_enabled', True) else '关闭'}",
            f"• 当前备忘条数：{len(c.get('memos') or [])} 条",
            "",
            "👉 快捷指令：",
            "• /记事 12-30 09:00 期末考 — 添加日程（含考前提醒+事后关心）",
            "• /纪念日 06-18 我的生日 — 添加每年祝福",
            "• /记事 列表  |  /记事 删 1",
            "• /城市 上海  |  /天气",
            "• /晚安时间 23:30  |  /晚安关  |  /关心关",
        ]
        yield event.plain_result("\n".join(lines))

    @filter.command("关心开", alias={"careon"})
    async def cmd_care_on(self, event: AstrMessageEvent):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        self._remember_owner_umo(event)
        self._care_cfg["care_enabled"] = True
        self._save_care_cfg()
        yield event.plain_result("💛 已开启主动关心提醒。")

    @filter.command("关心关", alias={"careoff"})
    async def cmd_care_off(self, event: AstrMessageEvent):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        self._care_cfg["care_enabled"] = False
        self._save_care_cfg()
        yield event.plain_result("🔇 已静音全部主动关心提醒（发 /关心开 可恢复）。")

    @filter.command("晚安开", alias={"nighton"})
    async def cmd_night_on(self, event: AstrMessageEvent):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        self._remember_owner_umo(event)
        self._care_cfg["night_enabled"] = True
        self._save_care_cfg()
        yield event.plain_result(f"🌙 已开启晚间作息提醒（每晚 {self._care_cfg.get('night_time', '23:00')}）。")

    @filter.command("晚安关", alias={"nightoff"})
    async def cmd_night_off(self, event: AstrMessageEvent):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        self._care_cfg["night_enabled"] = False
        self._save_care_cfg()
        yield event.plain_result("🔇 已关闭晚间作息提醒。")

    @filter.command("晚安时间", alias={"nighttime"})
    async def cmd_night_time(self, event: AstrMessageEvent, tstr: GreedyStr):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        self._remember_owner_umo(event)
        raw = tstr.strip()
        m = re.match(r"^(\d{1,2})[:：](\d{2})$", raw)
        if not m or not (0 <= int(m.group(1)) <= 23 and 0 <= int(m.group(2)) <= 59):
            yield event.plain_result("请使用 24 小时制格式，例如：/晚安时间 23:30")
            return
        nt = f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"
        self._care_cfg["night_time"] = nt
        self._care_cfg["night_enabled"] = True
        self._save_care_cfg()
        yield event.plain_result(f"🌙 晚间作息轻提醒已设为每晚 {nt}。")

    @filter.command("天气关心开", alias={"weathercareon"})
    async def cmd_wcare_on(self, event: AstrMessageEvent):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        self._remember_owner_umo(event)
        self._care_cfg["weather_enabled"] = True
        self._save_care_cfg()
        city = self._care_cfg.get("weather_city")
        tip = f"（当前城市：{city}）" if city else "（请再发一次 /城市 你的城市名）"
        yield event.plain_result(f"🌦️ 已开启异常天气关心{tip}。")

    @filter.command("天气关心关", alias={"weathercareoff"})
    async def cmd_wcare_off(self, event: AstrMessageEvent):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        self._care_cfg["weather_enabled"] = False
        self._save_care_cfg()
        yield event.plain_result("🔇 已关闭异常天气关心。")

    @filter.command("city", alias={"城市", "天气城市"})
    async def cmd_city(self, event: AstrMessageEvent, city: GreedyStr):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        self._remember_owner_umo(event)
        c = city.strip()
        if not c:
            cur = self._care_cfg.get("weather_city") or "未设置"
            yield event.plain_result(f"当前天气关心城市：{cur}\n👉 设置示例：/城市 上海")
            return
        try:
            cname, lat, lon = await self._geocode_city(c)
            self._care_cfg["weather_city"] = cname
            self._care_cfg["weather_lat"] = lat
            self._care_cfg["weather_lon"] = lon
            self._care_cfg["weather_enabled"] = True
            self._save_care_cfg()
            w = await self._fetch_daily_weather(lat, lon)
            yield event.plain_result(
                f"✅ 天气关心城市已设为「{cname}」！\n"
                f"今日天气：{w['desc']}，{w['tmin']:.1f}°C～{w['tmax']:.1f}°C（降水概率 {w['pop']}%）\n"
                "以后每天早上仅在遇到下雨/降温/大风/高温等异常天气时才会主动提醒你～"
            )
        except Exception as e:
            yield event.plain_result(f"❌ 设置城市失败：{e}")

    @filter.command("weather", alias={"天气"})
    async def cmd_weather(self, event: AstrMessageEvent, city: GreedyStr):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        self._remember_owner_umo(event)
        c = city.strip()
        try:
            if c:
                cname, lat, lon = await self._geocode_city(c)
            elif self._care_cfg.get("weather_lat") is not None:
                cname = str(self._care_cfg.get("weather_city") or "当前城市")
                lat, lon = float(self._care_cfg["weather_lat"]), float(self._care_cfg["weather_lon"])
            else:
                yield event.plain_result("请先发 /城市 上海 设置常驻城市，或直接发 /天气 上海 查询。")
                return
            w = await self._fetch_daily_weather(lat, lon)
            alert = self._build_abnormal_weather_alert(cname, w)
            extra = f"\n{alert}" if alert else "\n✨ 今天天气不错，放心出门～"
            yield event.plain_result(
                f"🌤️ {cname}今日天气（{w['date']}）：{w['desc']}，{w['tmin']:.1f}°C～{w['tmax']:.1f}°C，"
                f"降水概率 {w['pop']}%，最大风速 {w['wind']:.0f}km/h{extra}"
            )
        except Exception as e:
            yield event.plain_result(f"❌ 查询天气失败：{e}")

    @filter.command("memo", alias={"记事", "日程", "纪念日"})
    async def cmd_memo(self, event: AstrMessageEvent, arg: GreedyStr):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        self._remember_owner_umo(event)
        raw = arg.strip()
        if not raw or raw in {"列表", "list", "查看"}:
            yield event.plain_result(self._format_memos_list())
            return
        if raw.startswith(("删", "删除", "del", "rm")):
            num_m = re.search(r"\d+", raw)
            if not num_m:
                yield event.plain_result("请指定要删除的编号，例如：/记事 删 1")
                return
            idx = int(num_m.group(0))
            memos = self._care_cfg.get("memos") or []
            if not (1 <= idx <= len(memos)):
                yield event.plain_result(f"编号 {idx} 超出范围（共 {len(memos)} 条）。")
                return
            removed = memos.pop(idx - 1)
            self._save_care_cfg()
            yield event.plain_result(f"🗑️ 已删除备忘：{removed.get('date')} {removed.get('title')}")
            return
        parts = raw.split()
        if len(parts) < 2:
            yield event.plain_result("用法：/记事 12-30 期末考  或  /记事 12-30 09:00 高数考试  或  /纪念日 06-18 生日")
            return
        is_yearly = (event.message_str or "").strip().startswith("/纪念日")
        date_tok = parts[0]
        time_tok = ""
        if len(parts) >= 3 and re.match(r"^\d{1,2}[:：]\d{2}$", parts[1]):
            time_tok = parts[1]
            title = " ".join(parts[2:])
        else:
            title = " ".join(parts[1:])
        try:
            item = self._add_memo_item(
                title=title,
                date_str=date_tok,
                time_str=time_tok,
                repeat="yearly" if is_yearly else "once",
                followup=not is_yearly,
            )
            tag = "每年纪念日" if item["repeat"] == "yearly" else "重要日程（含提前提醒+事后关心）"
            t_disp = f" {item['time']}" if item["time"] else ""
            yield event.plain_result(f"✅ 已记住{tag}：{item['date']}{t_disp} — {item['title']}")
        except Exception as e:
            yield event.plain_result(f"❌ 添加失败：{e}")

    # ---------- 笔记本远程轻控指令（0 Token，仅私聊主人） ----------

    @filter.command("screenshot", alias={"截屏", "看电脑", "屏幕"})
    async def cmd_screenshot(self, event: AstrMessageEvent):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        self._remember_owner_umo(event)
        tmp: Path | None = None
        try:
            raw = await self._pc_get_bytes("/api/pc/screenshot", timeout=20)
            if not raw.startswith(b"\xff\xd8\xff"):
                raise RuntimeError("返回数据不是有效图片")
            tmp = BRIDGE_TMP / f"pc_screen_{secrets.token_hex(5)}.jpg"
            tmp.write_bytes(raw)
            await self.context.send_message(event.unified_msg_origin, MessageChain([Comp.Image.fromFileSystem(str(tmp))]))
            event.stop_event()
        except Exception as e:
            yield event.plain_result(f"❌ 远程截屏失败：{e}")
        finally:
            if tmp is not None:
                await asyncio.sleep(2)
                tmp.unlink(missing_ok=True)

    @filter.command("clip", alias={"剪贴板", "粘贴板"})
    async def cmd_clip(self, event: AstrMessageEvent, text: GreedyStr):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        self._remember_owner_umo(event)
        val = text.strip()
        try:
            if not val:
                data = await self._pc_json("/api/pc/clipboard", timeout=10)
                clip = str(data.get("text") or "")
                if not clip:
                    yield event.plain_result("📋 笔记本剪贴板目前是空的（或内容不是纯文本）。")
                else:
                    suffix = "\n…（内容较长已截断）" if len(clip) > 1500 else ""
                    yield event.plain_result(f"📋 笔记本当前剪贴板：\n---\n{clip[:1500]}{suffix}")
                return
            res = await self._pc_post_json("/api/pc/clipboard", {"text": val}, timeout=10)
            yield event.plain_result(f"✅ 已写入笔记本剪贴板（{res.get('length', len(val))} 字），回电脑按 Ctrl+V 即可粘贴！")
        except Exception as e:
            yield event.plain_result(f"❌ 剪贴板操作失败：{e}")

    @filter.command("lockpc", alias={"锁屏", "锁定电脑"})
    async def cmd_lockpc(self, event: AstrMessageEvent):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        self._remember_owner_umo(event)
        try:
            res = await self._pc_post_json("/api/pc/lock", {}, timeout=10)
            yield event.plain_result(f"🔒 {res.get('message', '笔记本已锁屏')}")
        except Exception as e:
            yield event.plain_result(f"❌ 远程锁屏失败：{e}")

    @filter.command("shutdown", alias={"定时关机", "关机"})
    async def cmd_shutdown(self, event: AstrMessageEvent, arg: GreedyStr):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        self._remember_owner_umo(event)
        raw = arg.strip().lower()
        if raw in {"取消", "cancel", "stop", "关"}:
            try:
                res = await self._pc_post_json("/api/pc/shutdown", {"cancel": True}, timeout=10)
                yield event.plain_result(f"✅ {res.get('message', '已取消定时关机')}")
            except Exception as e:
                yield event.plain_result(f"❌ 取消失败：{e}")
            return
        if not raw.isdigit():
            yield event.plain_result("安全防误触：请明确指定分钟数，例如：/定时关机 30（30分钟后关机）或 /取消关机")
            return
        mins = int(raw)
        try:
            res = await self._pc_post_json("/api/pc/shutdown", {"minutes": mins, "cancel": False}, timeout=10)
            yield event.plain_result(f"⏱️ {res.get('message', f'已设置 {mins} 分钟后关机')}（发 /取消关机 可随时撤销）")
        except Exception as e:
            yield event.plain_result(f"❌ 设置定时关机失败：{e}")

    @filter.command("取消关机", alias={"cancelshutdown"})
    async def cmd_cancel_shutdown(self, event: AstrMessageEvent):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        self._remember_owner_umo(event)
        try:
            res = await self._pc_post_json("/api/pc/shutdown", {"cancel": True}, timeout=10)
            yield event.plain_result(f"✅ {res.get('message', '已取消定时关机')}")
        except Exception as e:
            yield event.plain_result(f"❌ 取消失败：{e}")

    # ---------- 链接总结 / 错题复习 / 记账 / 灵感 / 懂你档案 ----------

    @filter.command("readurl", alias={"总结链接", "看链接", "收藏链接"})
    async def cmd_readurl(self, event: AstrMessageEvent, url: GreedyStr):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        self._remember_owner_umo(event)
        u = url.strip()
        m = re.search(r"https?://\S+", u)
        if not m:
            yield event.plain_result("请附带一个网页链接，例如：/总结链接 https://example.com/article")
            return
        try:
            yield event.plain_result(await self._summarize_url_article(event, m.group(0), save_read_later=True))
        except Exception as e:
            yield event.plain_result(f"❌ {e}")

    @filter.command("readlater", alias={"稍后阅读", "收藏夹"})
    async def cmd_readlater(self, event: AstrMessageEvent, keyword: GreedyStr):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        if not READ_LATER_PATH.is_file():
            yield event.plain_result("稍后阅读还是空的～发 /总结链接 网址 即可自动总结收藏！")
            return
        text = READ_LATER_PATH.read_text(encoding="utf-8", errors="ignore")
        blocks = [b.strip() for b in re.split(r"\n(?=## \[)", text) if b.strip().startswith("## [")]
        if not blocks:
            yield event.plain_result("稍后阅读还是空的～")
            return
        kw = keyword.strip().lower()
        shown = [b for b in blocks if kw in b.lower()] if kw else blocks
        if not shown:
            yield event.plain_result(f"稍后阅读里未找到「{keyword.strip()}」。")
            return
        yield event.plain_result(f"📚 稍后阅读（共 {len(shown)} 篇，展示最近 3 篇）：\n\n" + "\n\n".join(shown[-3:])[:1200])

    @filter.command("card", alias={"存错题", "错题", "复习卡片", "记考点"})
    async def cmd_card(self, event: AstrMessageEvent, arg: GreedyStr):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        self._remember_owner_umo(event)
        raw = arg.strip()
        if not raw or raw in {"列表", "list"}:
            if not self._study_cards:
                yield event.plain_result(
                    "错题与复习本还是空的～\n"
                    "👉 添加格式（用 | 分隔）：\n"
                    "/存错题 平台架构 | API网关的核心作用？ | 统一入口、路由转发、鉴权限流与熔断降级"
                )
                return
            lines = [f"📖 错题与复习卡片（共 {len(self._study_cards)} 张）："]
            for i, c in enumerate(self._study_cards[-10:], max(1, len(self._study_cards) - 9)):
                lines.append(f"[{i}] 【{c.get('tag')}】{c.get('q')[:40]}")
            lines.append("\n👉 发 /抽查 开始考前自测 | /存错题 删 编号 删除")
            yield event.plain_result("\n".join(lines))
            return
        if raw.startswith(("删", "删除", "del")):
            m = re.search(r"\d+", raw)
            if not m:
                yield event.plain_result("请指定卡片编号，例如：/存错题 删 1")
                return
            idx = int(m.group(0))
            if not (1 <= idx <= len(self._study_cards)):
                yield event.plain_result(f"编号 {idx} 超出范围。")
                return
            rem = self._study_cards.pop(idx - 1)
            self._save_study_cards()
            yield event.plain_result(f"🗑️ 已删除复习卡片：【{rem.get('tag')}】{rem.get('q')[:30]}")
            return
        parts = [p.strip() for p in re.split(r"[|｜]", raw)]
        try:
            if len(parts) >= 3:
                card = self._add_study_card(parts[0], parts[1], " | ".join(parts[2:]))
            elif len(parts) == 2:
                card = self._add_study_card("综合", parts[0], parts[1])
            else:
                card = self._add_study_card("综合", parts[0], "")
            yield event.plain_result(
                f"✅ 已存入错题/复习本（共 {len(self._study_cards)} 张）：\n"
                f"【{card['tag']}】{card['q']}\n👉 随时发 /抽查 进行自测！"
            )
        except Exception as e:
            yield event.plain_result(f"❌ 保存失败：{e}")

    @filter.command("quiz", alias={"抽查", "考考我", "复习"})
    async def cmd_quiz(self, event: AstrMessageEvent, tag_kw: GreedyStr):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        if not self._study_cards:
            yield event.plain_result("复习本还是空的～先发 /存错题 科目 | 题目 | 答案 存几道考点吧！")
            return
        kw = tag_kw.strip().lower()
        pool = [c for c in self._study_cards if kw in (str(c.get("tag", "")) + str(c.get("q", ""))).lower()] if kw else list(self._study_cards)
        if not pool:
            yield event.plain_result(f"没找到包含「{tag_kw.strip()}」的复习卡片。")
            return
        min_hits = min(int(c.get("hits", 0)) for c in pool)
        least = [c for c in pool if int(c.get("hits", 0)) <= min_hits + 1]
        chosen = random.choice(least)
        chosen["hits"] = int(chosen.get("hits", 0)) + 1
        self._save_study_cards()
        sid = str(event.get_sender_id() or "owner")
        self._active_quiz[sid] = chosen
        yield event.plain_result(
            f"📝 考前抽查【{chosen.get('tag', '综合')}】：\n\n"
            f"{chosen.get('q')}\n\n"
            "👉 想好后发 /答案 对照标准解析（0 Token）"
        )

    @filter.command("ans", alias={"答案", "看答案"})
    async def cmd_ans(self, event: AstrMessageEvent):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        sid = str(event.get_sender_id() or "owner")
        card = self._active_quiz.get(sid)
        if not card:
            yield event.plain_result("当前还没有正在抽查的题目，先发 /抽查 抽一题吧！")
            return
        yield event.plain_result(f"✅ 参考答案/解析（【{card.get('tag')}】）：\n\n{card.get('a')}\n\n👉 发 /抽查 继续下一题")

    @filter.command("bill", alias={"记账", "花销"})
    async def cmd_bill(self, event: AstrMessageEvent, arg: GreedyStr):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        self._remember_owner_umo(event)
        raw = arg.strip()
        if not raw:
            yield event.plain_result("用法：/记账 午饭 24  或  /记账 买书 58.5 教材  |  /记账 撤回  |  /账单")
            return
        if raw in {"撤回", "撤销", "undo"}:
            yield event.plain_result(self._undo_last_bill())
            return
        parts = raw.split()
        if len(parts) < 2:
            yield event.plain_result("请同时提供分类和金额，例如：/记账 奶茶 18")
            return
        try:
            yield event.plain_result(self._add_bill(parts[0], parts[1], " ".join(parts[2:])))
        except Exception as e:
            yield event.plain_result(f"❌ 记账失败：{e}")

    @filter.command("ledger", alias={"账单", "消费", "月账单"})
    async def cmd_ledger(self, event: AstrMessageEvent, ym: GreedyStr):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        yield event.plain_result(self._render_ledger(ym.strip()))

    @filter.command("idea", alias={"灵感", "碎碎念", "闪念"})
    async def cmd_idea(self, event: AstrMessageEvent, content: GreedyStr):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        self._remember_owner_umo(event)
        txt = content.strip()
        if not txt:
            yield event.plain_result(self._list_ideas())
            return
        try:
            yield event.plain_result(self._add_idea(txt))
        except Exception as e:
            yield event.plain_result(f"❌ 记录失败：{e}")

    @filter.command("profile", alias={"档案", "关于我", "偏好"})
    async def cmd_profile(self, event: AstrMessageEvent, arg: GreedyStr):
        err = self._check_auth(event)
        if err:
            yield event.plain_result(err)
            return
        self._remember_owner_umo(event)
        raw = arg.strip()
        if not raw or raw in {"列表", "list", "查看"}:
            if not self._profile_items:
                yield event.plain_result(
                    "超轻量「懂你档案」目前为空（最多 15 条，极省 Token）。\n"
                    "👉 添加示例：/档案 加 正在备考平台架构\n"
                    "👉 删除示例：/档案 删 1"
                )
                return
            lines = [f"🧬 懂你档案（{len(self._profile_items)}/{PROFILE_MAX_ITEMS} 条，每次仅占 ~60 Token）："]
            for i, it in enumerate(self._profile_items, 1):
                lines.append(f"[{i}] {it}")
            lines.append("\n👉 /档案 加 内容  |  /档案 删 编号")
            yield event.plain_result("\n".join(lines))
            return
        if raw.startswith(("删", "删除", "del", "rm")):
            m = re.search(r"\d+", raw)
            if not m:
                yield event.plain_result("请指定编号，例如：/档案 删 1")
                return
            idx = int(m.group(0))
            if not (1 <= idx <= len(self._profile_items)):
                yield event.plain_result(f"编号 {idx} 超出范围。")
                return
            rem = self._profile_items.pop(idx - 1)
            self._save_profile_items()
            yield event.plain_result(f"🗑️ 已移出懂你档案：{rem}")
            return
        fact = re.sub(r"^(加|添加|add)\s*", "", raw, flags=re.I).strip()
        try:
            yield event.plain_result(self._add_profile_fact(fact))
        except Exception as e:
            yield event.plain_result(f"❌ {e}")

    # ==================== LLM 工具（自然语言调用） ====================

    @filter.llm_tool(name="browse_files")
    async def tool_browse(self, event: AstrMessageEvent, source: str = "root", path: str = "", page: int = 1) -> str:
        """浏览 24 小时云端文件空间或主人笔记本电脑的硬盘目录，返回带编号的列表。

        Args:
            source(string): "root"显示总览，"cloud"浏览云端空间，"pc"浏览笔记本电脑
            path(string): 可选的具体目录路径或当前列表编号，留空显示首页
            page(number): 页码，默认 1
        """
        err = self._check_auth(event)
        if err:
            return err
        st = self._state(event)
        src = (source or "root").strip().lower()
        p = (path or "").strip()
        pg = max(1, int(page or 1))
        try:
            if p.lstrip("#").isdigit():
                idx = int(p.lstrip("#"))
                if 1 <= idx <= len(st.last_items):
                    it = st.last_items[idx - 1]
                    if not it.is_dir:
                        return f"第 {idx} 项是文件「{it.label}」，请改调用 send_file_to_qq 或 read_document。"
                    if it.source == "cloud":
                        return self._render_cloud_dir(st, Path(it.path), pg)
                    return await self._render_pc_home(st) if it.path == "__PC_HOME__" else await self._render_pc_dir(st, it.path, pg)
            if src == "cloud":
                return self._render_cloud_dir(st, Path(p) if p else CLOUD_ROOT, pg)
            if src == "pc":
                return await self._render_pc_dir(st, p, pg) if p else await self._render_pc_home(st)
            return self._render_root(st)
        except Exception as e:
            return str(e)

    @filter.llm_tool(name="send_file_to_qq")
    async def tool_send(self, event: AstrMessageEvent, file_query: str, source: str = "auto") -> str:
        """把云端空间或笔记本电脑里的指定文件通过 QQ 私聊发给主人。支持当前列表编号（如 "3"）或完整路径。

        Args:
            file_query(string): 当前列表编号（如 3）或文件完整路径
            source(string): "auto"自动判断，"cloud"云端文件，"pc"笔记本电脑文件
        """
        err = self._check_auth(event)
        if err:
            return err
        st = self._state(event)
        q = file_query.strip().strip('"').strip("'")
        try:
            if q.lstrip("#").isdigit():
                idx = int(q.lstrip("#"))
                if 1 <= idx <= len(st.last_items):
                    return await self._send_entry(event, st.last_items[idx - 1])
                return f"编号 {idx} 超出当前列表范围。"
            if source == "pc" or (":" in q and "\\" in q):
                return await self._send_entry(event, Entry("pc", q, False, Path(q.replace("\\", "/")).name))
            cp = Path(q) if q.startswith("/") else (CLOUD_ROOT / q)
            return await self._send_entry(event, Entry("cloud", str(cp), False, cp.name))
        except Exception as e:
            return f"发送失败：{e}"

    @filter.llm_tool(name="read_document")
    async def tool_read(self, event: AstrMessageEvent, file_query: str, max_chars: int = 4000) -> str:
        """读取云端或笔记本电脑中的文本、Markdown、代码或 Word (.docx) 文档内容用于总结。支持当前列表编号。

        Args:
            file_query(string): 当前列表编号（如 2）或文件完整路径
            max_chars(number): 最大读取字符数，默认 4000
        """
        err = self._check_auth(event)
        if err:
            return err
        st = self._state(event)
        q = file_query.strip().strip('"').strip("'")
        limit = max(200, min(int(max_chars or 4000), 8000))
        entry: Entry | None = None
        if q.lstrip("#").isdigit():
            idx = int(q.lstrip("#"))
            if 1 <= idx <= len(st.last_items):
                entry = st.last_items[idx - 1]
        elif ":" in q and "\\" in q:
            entry = Entry("pc", q, False, Path(q.replace("\\", "/")).name)
        else:
            cp = Path(q) if q.startswith("/") else (CLOUD_ROOT / q)
            entry = Entry("cloud", str(cp), False, cp.name)
        if not entry or entry.is_dir:
            return "未找到对应文件，请先调用 browse_files 确认文件编号。"
        try:
            if entry.source == "pc":
                data = await self._pc_json("/api/preview-text", params={"path": entry.path}, timeout=15)
                txt = str(data.get("content") or "")
                return f"笔记本文件 {entry.label}：\n---\n{txt[:limit]}"
            p = Path(entry.path)
            if not _is_within(p, CLOUD_ROOT) or not p.is_file():
                return f"云端文件不存在：{entry.label}"
            if p.suffix.lower() == ".docx":
                txt = _extract_docx(p, limit)
                return f"云端 DOCX {p.name}：\n---\n{txt[:limit]}"
            if p.suffix.lower() not in TEXT_EXTS:
                return f"{p.name} 不是纯文本或 DOCX 格式，请改用 send_file_to_qq 发送原文件。"
            raw = p.read_bytes()[: limit * 4]
            try:
                txt = raw.decode("utf-8")
            except UnicodeDecodeError:
                txt = raw.decode("gbk", errors="replace")
            return f"云端文件 {p.name}：\n---\n{txt[:limit]}"
        except Exception as e:
            return f"读取失败：{e}"

    @filter.llm_tool(name="save_cloud_note")
    async def tool_save_note(self, event: AstrMessageEvent, filename: str, content: str) -> str:
        """在 24 小时云端空间保存文本笔记、总结或待办清单（笔记本关机也可保存）。

        Args:
            filename(string): 文件名，例如 笔记.md
            content(string): 要写入的文本内容
        """
        err = self._check_auth(event)
        if err:
            return err
        safe = "".join("_" if c in '\\/:*?"<>|' else c for c in Path(filename.strip()).name)
        if not safe or safe in {".", ".."}:
            return "文件名不合法。"
        ext = Path(safe).suffix.lower()
        if not ext:
            safe += ".md"
        elif ext not in WRITABLE_EXTS:
            return f"仅允许保存文本后缀：{', '.join(sorted(WRITABLE_EXTS))}"
        target = CLOUD_ROOT / safe
        if not _is_within(target, CLOUD_ROOT):
            return "安全拦截。"
        target.write_text(content, encoding="utf-8")
        return f"✅ 已保存到 24 小时云端空间：{safe}（{_fmt_size(target.stat().st_size)}）"

    @filter.llm_tool(name="search_files")
    async def tool_search(self, event: AstrMessageEvent, keyword: str, source: str = "pc", path: str = "") -> str:
        """按文件名关键词在云端空间或主人笔记本电脑中搜索文件，返回带编号的结果，随后可直接用编号发送或阅读。

        Args:
            keyword(string): 要搜索的文件名关键词
            source(string): "pc"搜笔记本电脑（默认），"cloud"搜云端空间
            path(string): 可选，限定搜索的笔记本目录路径，留空则搜笔记本常用目录（桌面/文档/下载等）
        """
        err = self._check_auth(event)
        if err:
            return err
        kw = (keyword or "").strip()
        if not kw:
            return "请提供搜索关键词。"
        st = self._state(event)
        src = (source or "pc").strip().lower()
        try:
            if src == "pc":
                p = (path or "").strip().replace("/", "\\")
                if p:
                    data = await self._pc_json("/api/search", params={"path": p, "q": kw}, timeout=25)
                    scope = f"💻 {p}"
                else:
                    data = await self._pc_json("/api/global-search", params={"q": kw, "scope": "quick"}, timeout=25)
                    scope = "💻 笔记本常用目录"
                hits = [
                    Entry("pc", x["path"], bool(x["is_dir"]), x["name"], int(x.get("size", 0)), x.get("parent", ""))
                    for x in (data.get("items") or [])[:20]
                ]
            else:
                hits = []
                low = kw.lower()
                for cur, dirs, files in os.walk(CLOUD_ROOT):
                    for f in files:
                        if low in f.lower():
                            fp = Path(cur) / f
                            hits.append(Entry("cloud", str(fp), False, f, fp.stat().st_size, cur))
                            if len(hits) >= 20:
                                break
                scope = "☁️ 云端空间"
            if not hits:
                return f"在「{scope}」中未找到包含「{kw}」的文件。"
            st.last_items = hits
            lines = [f"🔍 搜索「{kw}」（{scope}，共 {len(hits)} 条）："]
            for i, it in enumerate(hits, 1):
                tag = "📁" if it.is_dir else f"📄 ({_fmt_size(it.size)})"
                lines.append(f"[{i}] {tag} {it.label} | {it.path}")
            return "\n".join(lines)
        except Exception as e:
            return str(e)

    @filter.llm_tool(name="check_system_status")
    async def tool_status(self, event: AstrMessageEvent) -> str:
        """查看上海云端服务器状态，并检测主人的笔记本电脑当前是否开机在线。"""
        err = self._check_auth(event)
        if err:
            return err
        usage = shutil.disk_usage("/shared")
        pc_state = "离线（未开机或未连 Tailscale）"
        try:
            async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as sess:
                async with sess.get(f"{self._pc_url()}/api/me", timeout=aiohttp.ClientTimeout(total=4)) as r:
                    if r.status == 200:
                        pc_state = "在线 ✅（可随时远程逛 C/D 盘和拿文件）"
                        if self._pc_pwd():
                            try:
                                sr = await self._pc_request(sess, "GET", "/api/pc-status", timeout=5)
                                async with sr:
                                    if sr.status == 200:
                                        sd = await sr.json(content_type=None)
                                        parts = []
                                        if "cpu" in sd:
                                            parts.append(f"CPU {sd['cpu']}%")
                                        if "mem_percent" in sd:
                                            parts.append(f"内存 {sd['mem_percent']}%")
                                        if "battery_percent" in sd:
                                            plug = "⚡充电中" if sd.get("power_plugged") else "🔋电池"
                                            parts.append(f"{plug} {sd['battery_percent']}%")
                                        if parts:
                                            pc_state = f"在线 ✅（{' | '.join(parts)}）"
                            except Exception:
                                pass
        except Exception:
            pass
        return (
            f"当前时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"云端状态：上海 200M 服务器 24 小时在线 ✅\n"
            f"云端剩余空间：{_fmt_size(usage.free)} / {_fmt_size(usage.total)}\n"
            f"笔记本状态：{pc_state}"
        )

    @filter.llm_tool(name="send_meme")
    async def tool_send_meme(self, event: AstrMessageEvent, mood: str = "", source: str = "auto") -> str:
        """发一张表情包给用户。默认先查云端表情包库，没有匹配时自动联网搜图；若用户明确想找新图则 source 填 web。

        Args:
            mood(string): 情绪或画面关键词（如 无语/摸鱼/猫猫开心/熊猫头），留空随机
            source(string): "auto"优先本地无则联网（默认），"web"强制联网找新图，"local"仅用本地库
        """
        err = self._check_auth(event)
        if err:
            return err
        try:
            _, msg = await self._send_meme_image(event, mood, source=source)
            return msg
        except Exception as e:
            return f"发表情包失败：{e}"

    @filter.llm_tool(name="update_bot_profile")
    async def tool_update_bot_profile(
        self,
        event: AstrMessageEvent,
        signature: str = "",
        nickname: str = "",
        avatar_query: str = "",
    ) -> str:
        """修改机器人自己的 QQ 个性签名、昵称或头像（仅在主人明确要求修改时调用）。

        Args:
            signature(string): 新个性签名，不改留空
            nickname(string): 新 QQ 昵称，不改留空
            avatar_query(string): 新头像来源，填 last 用主人刚发的图，或填文件编号/路径，不改留空
        """
        err = self._check_auth(event)
        if err:
            return err
        sig = (signature or "").strip()
        nick = (nickname or "").strip()
        av = (avatar_query or "").strip()
        if not sig and not nick and not av:
            return "未指定要修改的签名、昵称或头像。"
        results: list[str] = []
        if sig or nick:
            try:
                results.append(await self._apply_profile(event, signature=sig, nickname=nick))
            except Exception as e:
                results.append(f"修改资料失败：{e}")
        if av:
            tmp_path: Path | None = None
            should_cleanup = False
            try:
                img_path, should_cleanup = await self._resolve_avatar_source(event, av)
                if should_cleanup:
                    tmp_path = img_path
                results.append(await self._apply_avatar_file(event, img_path))
            except Exception as e:
                results.append(f"更换头像失败：{e}")
            finally:
                if should_cleanup and tmp_path is not None:
                    await asyncio.sleep(1)
                    tmp_path.unlink(missing_ok=True)
        return "\n".join(results)

    @filter.llm_tool(name="web_surf")
    async def tool_web_surf(
        self,
        event: AstrMessageEvent,
        query: str = "",
        category: str = "",
        save_note: bool = False,
    ) -> str:
        """按需联网查资料、看最新热点或百科冷知识（服务端已精简字数以节省 Token），可选把查到的知识存入云端学习笔记。

        Args:
            query(string): 要搜索的关键词或知识点，查看分类热点时可留空
            category(string): 可选热点分类：科技/干货/热搜/冷知识，留空则按 query 联网搜索
            save_note(boolean): 是否顺手将本次查到的要点记入云端学习笔记，默认 false
        """
        err = self._check_auth(event)
        if err:
            return err
        self._remember_owner_umo(event)
        try:
            res = await self._surf_content(query, category)
            if save_note and (query or category).strip():
                self._append_learn_note((query or category).strip(), res[:500])
                res += "\n（已同步保存到云端学习笔记）"
            return res
        except Exception as e:
            return f"联网查询失败：{e}"

    @filter.llm_tool(name="manage_care_memo")
    async def tool_manage_care_memo(
        self,
        event: AstrMessageEvent,
        action: str,
        title: str = "",
        date_str: str = "",
        time_str: str = "",
        repeat: str = "once",
    ) -> str:
        """帮主人记录、查看或删除重要日程/考试/截止日/纪念日，到期前自动提醒并在事后主动关心。

        Args:
            action(string): 操作类型："add"新增，"list"查看列表，"delete"按序号或关键词删除
            title(string): 事件名称或要删除的编号/关键词
            date_str(string): 日期，支持 YYYY-MM-DD、MM-DD、今天/明天/后天
            time_str(string): 可选具体时间 HH:MM（如 09:00），不指定留空
            repeat(string): "once"单次日程（默认），"yearly"每年纪念日/生日
        """
        err = self._check_auth(event)
        if err:
            return err
        self._remember_owner_umo(event)
        act = (action or "list").strip().lower()
        if act == "list":
            return self._format_memos_list()
        if act == "delete":
            memos = self._care_cfg.get("memos") or []
            q = (title or "").strip()
            if q.isdigit() and 1 <= int(q) <= len(memos):
                rem = memos.pop(int(q) - 1)
                self._save_care_cfg()
                return f"已删除备忘：{rem.get('date')} {rem.get('title')}"
            for i, m in enumerate(memos):
                if q and q.lower() in str(m.get("title") or "").lower():
                    rem = memos.pop(i)
                    self._save_care_cfg()
                    return f"已删除备忘：{rem.get('date')} {rem.get('title')}"
            return "未找到要删除的备忘。"
        if act == "add":
            try:
                item = self._add_memo_item(
                    title=title,
                    date_str=date_str,
                    time_str=time_str,
                    repeat=repeat,
                    followup=(repeat != "yearly"),
                )
                return f"已记住：{item['date']}{' ' + item['time'] if item['time'] else ''} {item['title']}（到期会自动提前提醒并事后关心）"
            except Exception as e:
                return f"记录失败：{e}"
        return "不支持的 action，请使用 add / list / delete。"

    @filter.llm_tool(name="summarize_web_url")
    async def tool_summarize_web_url(
        self,
        event: AstrMessageEvent,
        url: str,
        save_read_later: bool = True,
    ) -> str:
        """抓取并如实总结指定公开网页链接的正文要点（严禁编造），默认归档到云端稍后阅读。

        Args:
            url(string): 要抓取总结的 http/https 完整链接
            save_read_later(boolean): 是否顺手保存到稍后阅读，默认 true
        """
        err = self._check_auth(event)
        if err:
            return err
        self._remember_owner_umo(event)
        try:
            return await self._summarize_url_article(event, url, save_read_later=save_read_later)
        except Exception as e:
            return str(e)

    @filter.llm_tool(name="manage_personal_data")
    async def tool_manage_personal_data(
        self,
        event: AstrMessageEvent,
        kind: str,
        action: str,
        content: str = "",
        extra: str = "",
    ) -> str:
        """低消耗管理主人的日常账本、灵感箱、超轻量懂你档案或复习错题卡片（仅记录主人真实提供的信息）。

        Args:
            kind(string): 数据类型："bill"(记账/账单)、"idea"(灵感)、"profile"(懂你档案)、"study"(复习/错题卡)
            action(string): 操作："add"新增，"list"查看，"undo"撤回上一笔账单
            content(string): 主内容（bill填分类名，idea填灵感，profile填简短偏好，study填题目或"科目|题目"）
            extra(string): 附加信息（bill填"金额 备注"，study填标准答案/解析，bill+list时可填YYYY-MM）
        """
        err = self._check_auth(event)
        if err:
            return err
        self._remember_owner_umo(event)
        k = (kind or "").strip().lower()
        act = (action or "list").strip().lower()
        try:
            if k == "bill":
                if act == "list":
                    return self._render_ledger(extra or content)
                if act == "undo":
                    return self._undo_last_bill()
                if act == "add":
                    ex_parts = (extra or "").strip().split()
                    if not ex_parts:
                        return "记账需要提供金额（extra 参数）。"
                    return self._add_bill(content, ex_parts[0], " ".join(ex_parts[1:]))
            elif k == "idea":
                return self._list_ideas() if act == "list" else self._add_idea(content)
            elif k == "profile":
                if act == "list":
                    return "；".join(self._profile_items) or "懂你档案目前为空。"
                return self._add_profile_fact(content)
            elif k == "study":
                if act == "list":
                    return f"共有 {len(self._study_cards)} 张复习卡片，可发 /抽查 自测。"
                if "|" in content or "｜" in content:
                    p = [x.strip() for x in re.split(r"[|｜]", content, maxsplit=1)]
                    card = self._add_study_card(p[0], p[1], extra)
                else:
                    card = self._add_study_card("综合", content, extra)
                return f"已存入复习卡：【{card['tag']}】{card['q']}"
            return "不支持的 kind 或 action。"
        except Exception as e:
            return f"操作失败：{e}"
