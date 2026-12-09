"""Locate a locally installed Chromium-compatible browser for login flows."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Callable


BROWSER_EXECUTABLE_ENV = "VSUMMARY_BROWSER_PATH"
BROWSER_LOGIN_UNAVAILABLE_MESSAGE = (
    "当前服务器未找到 Chrome/Chromium，无法启动“本机浏览器登录”。"
    "请改用 Cookie 粘贴登录，或设置 VSUMMARY_BROWSER_PATH 指向浏览器可执行文件。"
)


def find_browser_executable(
    *,
    exists: Callable[[Path], bool] | None = None,
    which: Callable[[str], str | None] | None = None,
) -> str | None:
    """Return a Chromium-compatible executable path discovered on this host."""
    path_exists = exists or Path.is_file
    configured = os.environ.get(BROWSER_EXECUTABLE_ENV, "").strip()
    if configured:
        configured_path = Path(configured).expanduser()
        if path_exists(configured_path):
            return str(configured_path)

    resolve_command = which or shutil.which
    for command in (
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
        "chrome",
        "microsoft-edge",
        "microsoft-edge-stable",
        "msedge",
    ):
        resolved = resolve_command(command)
        if resolved:
            return resolved

    for candidate in _default_browser_paths():
        if path_exists(candidate):
            return str(candidate)
    return None


def _default_browser_paths() -> tuple[Path, ...]:
    candidates: list[Path] = []
    for base_dir in (
        os.environ.get("PROGRAMFILES"),
        os.environ.get("PROGRAMFILES(X86)"),
        os.environ.get("PROGRAMW6432"),
        os.environ.get("LOCALAPPDATA"),
    ):
        if not base_dir:
            continue
        root = Path(base_dir)
        candidates.extend(
            (
                root / "Google" / "Chrome" / "Application" / "chrome.exe",
                root / "Microsoft" / "Edge" / "Application" / "msedge.exe",
                root / "Chromium" / "Application" / "chrome.exe",
            )
        )
    candidates.extend(
        (
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
            Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
            Path("/usr/bin/google-chrome"),
            Path("/usr/bin/google-chrome-stable"),
            Path("/usr/bin/chromium"),
            Path("/usr/bin/chromium-browser"),
            Path("/snap/bin/chromium"),
            Path("/opt/google/chrome/chrome"),
            Path("/usr/bin/microsoft-edge"),
            Path("/usr/bin/microsoft-edge-stable"),
        )
    )
    return tuple(candidates)
