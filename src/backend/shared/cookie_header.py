"""Helpers for normalizing a browser Cookie request header."""

from __future__ import annotations


def normalize_cookie_header(raw_cookie: str) -> str:
    """Return a single-line Cookie header from pasted browser request text."""
    text = raw_cookie.replace("\r\n", "\n").replace("\r", "\n").strip()
    lines = text.split("\n")
    cookie_lines: list[str] = []
    collecting_cookie = False
    for line in lines:
        stripped = line.strip()
        if stripped.lower().startswith("cookie:"):
            collecting_cookie = True
            cookie_lines.append(stripped[7:].strip())
            continue
        if collecting_cookie:
            if not stripped:
                continue
            colon_index = stripped.find(":")
            equals_index = stripped.find("=")
            if colon_index != -1 and (equals_index == -1 or colon_index < equals_index):
                break
            cookie_lines.append(stripped)
    if cookie_lines:
        text = "; ".join(cookie_lines)
    elif text.lower().startswith("cookie:"):
        text = text[7:].strip()
    if text.startswith("# Netscape") or ("\t" in text and "\n" in text):
        raise ValueError("请粘贴浏览器请求头中的 Cookie，而不是 cookies.txt 文件。")

    pairs: list[str] = []
    seen_names: set[str] = set()
    for line in text.split("\n"):
        candidate = line.strip()
        for part in candidate.split(";"):
            item = part.strip()
            if not item or "=" not in item:
                continue
            name, value = item.split("=", 1)
            normalized_name = name.strip()
            normalized_value = value.strip()
            if not normalized_name or not normalized_value or normalized_name in seen_names:
                continue
            pairs.append(f"{normalized_name}={normalized_value}")
            seen_names.add(normalized_name)
    if not pairs:
        raise ValueError("无法识别 Cookie，请复制完整的 Cookie 请求头。")
    return "; ".join(pairs)
