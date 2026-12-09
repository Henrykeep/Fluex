"""Desktop browser cookie initialization routes for Local only."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from backend.api.di.container import ApiContainerDep
from backend.api.dependencies import WorkspaceServicesDep
from backend.bilibili.qr_login import BilibiliQrLoginError, BilibiliQrLoginService
from backend.bilibili.ytdlp_bilibili import BilibiliCookieInitError
from backend.external.ytdlp import (
    DOUYIN_PLATFORM,
    YOUTUBE_PLATFORM,
    ExternalCookieInitError,
    YtDlpPlatform,
    has_platform_cookie,
    save_platform_cookie,
)
from backend.shared.browser_runtime import (
    BROWSER_LOGIN_UNAVAILABLE_MESSAGE,
    find_browser_executable,
)
from backend.shared.bilibili_ytdlp import has_bilibili_cookie


router = APIRouter()


class CookieStatusResponse(BaseModel):
    configured: bool


class BilibiliQrStartResponse(BaseModel):
    qrcode_key: str
    image_data_url: str
    expires_in: int
    message: str


class BilibiliQrStatusResponse(BaseModel):
    status: str
    message: str
    configured: bool


class BilibiliCookieStatusResponse(BaseModel):
    configured: bool
    message: str


class ExternalCookieStatusResponse(BaseModel):
    configured: bool
    message: str


class SaveExternalCookieRequest(BaseModel):
    cookie: str


class BrowserLoginStatusResponse(BaseModel):
    available: bool
    message: str


_EXTERNAL_COOKIE_PLATFORMS = {
    YOUTUBE_PLATFORM.provider: YOUTUBE_PLATFORM,
    DOUYIN_PLATFORM.provider: DOUYIN_PLATFORM,
}


@router.get("/api/linked/browser/status", response_model=BrowserLoginStatusResponse)
async def get_browser_login_status() -> BrowserLoginStatusResponse:
    available = await asyncio.to_thread(lambda: find_browser_executable() is not None)
    return BrowserLoginStatusResponse(
        available=available,
        message="当前服务器可以启动浏览器登录。" if available else BROWSER_LOGIN_UNAVAILABLE_MESSAGE,
    )


@router.get("/api/linked/bilibili/cookie/status", response_model=BilibiliCookieStatusResponse)
async def get_bilibili_cookie_status(container: ApiContainerDep) -> BilibiliCookieStatusResponse:
    try:
        configured = await asyncio.to_thread(has_bilibili_cookie, container.root_dir)
    except OSError as error:
        raise HTTPException(status_code=500, detail=f"读取服务器 Cookie 状态失败：{error}") from error
    return BilibiliCookieStatusResponse(
        configured=configured,
        message="Cookie 已写入服务器" if configured else "Cookie 未写入服务器",
    )


@router.post("/api/linked/bilibili/cookie/qr", response_model=BilibiliQrStartResponse)
async def start_bilibili_cookie_qr(container: ApiContainerDep) -> BilibiliQrStartResponse:
    try:
        payload = await asyncio.to_thread(BilibiliQrLoginService(root_dir=container.root_dir).start)
    except BilibiliQrLoginError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    return BilibiliQrStartResponse(**payload)


@router.get("/api/linked/bilibili/cookie/qr/status", response_model=BilibiliQrStatusResponse)
async def poll_bilibili_cookie_qr(qrcode_key: str, container: ApiContainerDep) -> BilibiliQrStatusResponse:
    try:
        payload = await asyncio.to_thread(
            BilibiliQrLoginService(root_dir=container.root_dir).poll,
            qrcode_key,
        )
    except BilibiliQrLoginError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    return BilibiliQrStatusResponse(**payload)


@router.post("/api/linked/bilibili/cookie/init", response_model=CookieStatusResponse)
async def init_bilibili_cookie(services: WorkspaceServicesDep) -> CookieStatusResponse:
    try:
        configured = await asyncio.to_thread(services.bilibili_cookie_initializer.init)
    except (BilibiliCookieInitError, RuntimeError, OSError) as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return CookieStatusResponse(configured=configured)


@router.post("/api/linked/{provider}/cookie/init", response_model=CookieStatusResponse)
async def init_external_cookie(provider: str, services: WorkspaceServicesDep) -> CookieStatusResponse:
    initializer = services.external_cookie_initializers.get(provider.lower())
    if initializer is None:
        raise HTTPException(status_code=404, detail=f"unsupported external provider '{provider}'")
    try:
        configured = await asyncio.to_thread(initializer.init)
    except Exception as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return CookieStatusResponse(configured=configured)


@router.get("/api/linked/{provider}/cookie/status", response_model=ExternalCookieStatusResponse)
async def get_external_cookie_status(provider: str, container: ApiContainerDep) -> ExternalCookieStatusResponse:
    platform = _external_cookie_platform(provider)
    try:
        configured = await asyncio.to_thread(has_platform_cookie, container.root_dir, platform)
    except OSError as error:
        raise HTTPException(status_code=500, detail=f"读取服务器 Cookie 状态失败：{error}") from error
    return ExternalCookieStatusResponse(
        configured=configured,
        message="Cookie 已写入服务器" if configured else "Cookie 未写入服务器",
    )


@router.post("/api/linked/{provider}/cookie/import", response_model=ExternalCookieStatusResponse)
async def save_external_cookie(
    provider: str,
    payload: SaveExternalCookieRequest,
    container: ApiContainerDep,
) -> ExternalCookieStatusResponse:
    platform = _external_cookie_platform(provider)
    try:
        await asyncio.to_thread(save_platform_cookie, container.root_dir, platform, payload.cookie)
    except (ExternalCookieInitError, ValueError, OSError) as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return ExternalCookieStatusResponse(configured=True, message="Cookie 已写入服务器")


def _external_cookie_platform(provider: str) -> YtDlpPlatform:
    platform = _EXTERNAL_COOKIE_PLATFORMS.get(provider.lower())
    if platform is None:
        raise HTTPException(status_code=404, detail=f"unsupported external provider '{provider}'")
    return platform
