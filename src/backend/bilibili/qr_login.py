"""Bilibili QR-code login that works without a desktop browser."""

from __future__ import annotations

import base64
import io
import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import httpx

from backend.shared.bilibili_ytdlp import save_bilibili_cookie

_GENERATE_URL = "https://passport.bilibili.com/x/passport-login/web/qrcode/generate"
_POLL_URL = "https://passport.bilibili.com/x/passport-login/web/qrcode/poll"
_SOURCE = "main-fe-site-header"
_COOKIE_NAMES = ("SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5", "sid")
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.bilibili.com/",
    "Origin": "https://www.bilibili.com",
}


class BilibiliQrLoginError(RuntimeError):
    """Bilibili QR login failed."""


class BilibiliQrLoginService:
    def __init__(self, *, root_dir: Path, timeout_seconds: float = 20.0) -> None:
        self._root_dir = root_dir
        self._timeout_seconds = timeout_seconds

    def start(self) -> dict[str, object]:
        response, payload = self._request(
            _GENERATE_URL,
            {"source": _SOURCE},
            action="生成登录二维码",
        )
        data = payload.get("data")
        if not isinstance(data, dict):
            raise BilibiliQrLoginError("Bilibili 未返回二维码信息。")
        qrcode_key = str(data.get("qrcode_key") or "").strip()
        login_url = str(data.get("url") or "").strip()
        if not qrcode_key or not login_url:
            raise BilibiliQrLoginError("Bilibili 返回的二维码信息不完整。")
        return {
            "qrcode_key": qrcode_key,
            "image_data_url": _render_qr_data_url(login_url, self._root_dir / "vendor"),
            "expires_in": 180,
            "message": "请使用 Bilibili App 扫码登录；登录成功前 Cookie 不会写入。",
        }

    def poll(self, qrcode_key: str) -> dict[str, object]:
        key = qrcode_key.strip()
        if not key:
            raise BilibiliQrLoginError("二维码标识为空，请刷新二维码。")
        response, payload = self._request(
            _POLL_URL,
            {"qrcode_key": key, "source": _SOURCE},
            action="检查扫码状态",
        )
        data = payload.get("data")
        if not isinstance(data, dict):
            raise BilibiliQrLoginError("Bilibili 未返回扫码状态。")
        status_code = int(data.get("code") or 0)
        if status_code == 86101:
            return {"status": "waiting_scan", "message": "尚未扫码，Cookie 未写入服务器。", "configured": False}
        if status_code == 86090:
            return {"status": "waiting_confirm", "message": "已扫码，等待手机确认；Cookie 尚未写入服务器。", "configured": False}
        if status_code == 86038:
            return {"status": "expired", "message": "二维码已过期，Cookie 未写入服务器，请刷新。", "configured": False}
        if status_code != 0:
            raise BilibiliQrLoginError(str(data.get("message") or "Bilibili 登录失败。"))

        cookie = _extract_cookie_header(response, data)
        try:
            save_bilibili_cookie(self._root_dir, cookie)
        except (OSError, ValueError) as error:
            raise BilibiliQrLoginError(f"保存 Bilibili Cookie 失败：{error}") from error
        return {"status": "succeeded", "message": "Cookie 已写入服务器。", "configured": True}

    def _request(
        self,
        url: str,
        params: dict[str, str],
        *,
        action: str,
    ) -> tuple[httpx.Response, dict[str, object]]:
        try:
            response = httpx.get(
                url,
                params=params,
                headers=_HEADERS,
                timeout=self._timeout_seconds,
                follow_redirects=True,
            )
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise BilibiliQrLoginError(f"{action}失败：{error}") from error
        if not isinstance(payload, dict):
            raise BilibiliQrLoginError(f"{action}失败：Bilibili 返回格式异常。")
        if int(payload.get("code") or 0) != 0:
            detail = payload.get("message") or payload.get("msg") or "未知错误"
            raise BilibiliQrLoginError(f"{action}失败：{detail}")
        return response, payload


def _render_qr_data_url(value: str, vendor_dir: Path | None = None) -> str:
    if vendor_dir is not None and vendor_dir.is_dir():
        vendor_path = str(vendor_dir)
        if vendor_path not in sys.path:
            sys.path.append(vendor_path)
    try:
        import qrcode
    except ImportError as error:
        raise BilibiliQrLoginError("服务器缺少 qrcode 依赖，无法生成登录二维码。") from error

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=2,
    )
    qr.add_data(value)
    qr.make(fit=True)
    image = qr.make_image(fill_color="black", back_color="white")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def _extract_cookie_header(response: httpx.Response, data: dict[str, object]) -> str:
    values: dict[str, str] = {}
    for name, value in response.cookies.items():
        if name in _COOKIE_NAMES and value:
            values[name] = value

    login_url = str(data.get("url") or "")
    if login_url:
        query = dict(parse_qsl(urlsplit(login_url).query, keep_blank_values=True))
        for name in _COOKIE_NAMES:
            value = query.get(name)
            if value:
                values.setdefault(name, value)

    if not values.get("SESSDATA"):
        raise BilibiliQrLoginError("Bilibili 登录成功，但没有取得 SESSDATA。")
    return "; ".join(f"{name}={values[name]}" for name in _COOKIE_NAMES if values.get(name))
