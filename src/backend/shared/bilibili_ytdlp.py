"""Bilibili yt-dlp 访问所需的共享认证与代理工具。"""

from __future__ import annotations

import os
from pathlib import Path

from backend.shared.filesystem import atomic_write_text
from backend.shared.ytdlp import parse_cookie_pairs, write_cookies_file

BILIBILI_USER_AGENT = "Mozilla/5.0"
BILIBILI_COOKIE_ENV = "BILIBILI_COOKIE"
BILIBILI_SESSDATA_ENV = "BILIBILI_SESSDATA"
BILIBILI_YTDLP_PROXY_ENV = "BILIBILI_YTDLP_PROXY"


def load_bilibili_headers(bvid: str) -> dict[str, str]:
    """构造访问 Bilibili 视频页/API 时使用的基础请求头。"""
    cookie = load_bilibili_cookie_header()
    headers = {
        "User-Agent": BILIBILI_USER_AGENT,
        "Referer": f"https://www.bilibili.com/video/{bvid}/",
    }
    if cookie:
        headers["Cookie"] = cookie
    return headers


def build_yt_dlp_add_header_flags(headers: dict[str, str]) -> list[str]:
    """把 yt-dlp Python/CLI 共用的 headers 转成 CLI 参数。"""
    flags: list[str] = []
    for key, value in headers.items():
        if not value:
            continue
        flags.extend(["--add-header", f"{key}:{value}"])
    return flags


def build_yt_dlp_proxy_flags() -> list[str]:
    """把 Bilibili yt-dlp 代理配置转成 CLI 参数。"""
    proxy = resolve_yt_dlp_proxy()
    return [] if proxy is None else ["--proxy", proxy]


def load_bilibili_cookie_header(root_dir: Path | None = None) -> str:
    """Read a Bilibili cookie from the process environment or runtime .env."""
    cookie = os.environ.get(BILIBILI_COOKIE_ENV, "").strip()
    if cookie:
        return cookie
    sessdata = os.environ.get(BILIBILI_SESSDATA_ENV, "").strip()
    if sessdata:
        return f"SESSDATA={sessdata}"
    if root_dir is None:
        return ""

    values = _read_dotenv_values(root_dir / ".env")
    cookie = values.get(BILIBILI_COOKIE_ENV, "").strip()
    if cookie:
        return cookie
    sessdata = values.get(BILIBILI_SESSDATA_ENV, "").strip()
    return f"SESSDATA={sessdata}" if sessdata else ""


def has_bilibili_cookie(root_dir: Path | None = None) -> bool:
    """Return whether a non-empty SESSDATA cookie is available."""
    cookie = load_bilibili_cookie_header(root_dir)
    return "SESSDATA" in {name for name, value in parse_cookie_pairs(cookie) if value}


def resolve_yt_dlp_proxy() -> str | None:
    """读取 Bilibili yt-dlp 代理配置；direct/none/off 表示显式直连。"""
    raw_proxy = os.environ.get(BILIBILI_YTDLP_PROXY_ENV)
    if raw_proxy is None or not raw_proxy.strip():
        return None
    proxy = raw_proxy.strip()
    return "" if proxy.lower() in {"direct", "none", "off"} else proxy


def write_bilibili_cookies_file(cookie: str) -> Path | None:
    """把 Cookie header 写成 yt-dlp 支持的 Netscape cookie 文件。"""
    return write_cookies_file(cookie, "bilibili.com")


def save_bilibili_cookie(root_dir: Path, cookie: str) -> str:
    """把 Bilibili 登录 Cookie 写入运行时 .env 和当前进程环境。"""
    header = cookie.strip()
    names = {name for name, _ in parse_cookie_pairs(header)}
    if "SESSDATA" not in names:
        raise ValueError("Bilibili Cookie 缺少 SESSDATA。")
    _write_dotenv_value(root_dir / ".env", BILIBILI_COOKIE_ENV, header)
    os.environ[BILIBILI_COOKIE_ENV] = header
    return header


def _write_dotenv_value(dotenv_path: Path, key: str, value: str) -> None:
    lines = dotenv_path.read_text(encoding="utf-8").splitlines() if dotenv_path.exists() else []
    next_lines: list[str] = []
    replaced = False
    for raw_line in lines:
        if not raw_line.strip() or raw_line.lstrip().startswith("#") or "=" not in raw_line:
            next_lines.append(raw_line)
            continue
        raw_key, _ = raw_line.split("=", 1)
        if raw_key.strip() == key:
            next_lines.append(f"{key}={value}")
            replaced = True
        else:
            next_lines.append(raw_line)
    if not replaced:
        next_lines.append(f"{key}={value}")
    atomic_write_text(dotenv_path, "\n".join(next_lines).rstrip() + "\n")


def _read_dotenv_values(dotenv_path: Path) -> dict[str, str]:
    if not dotenv_path.is_file():
        return {}
    values: dict[str, str] = {}
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        normalized_key = key.strip()
        if normalized_key:
            values[normalized_key] = value.strip().strip('"').strip("'")
    return values
