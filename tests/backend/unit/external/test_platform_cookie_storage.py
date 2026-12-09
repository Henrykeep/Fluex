from __future__ import annotations

import pytest

from backend.external.ytdlp import (
    DOUYIN_PLATFORM,
    ExternalCookieInitError,
    YOUTUBE_PLATFORM,
    has_platform_cookie,
    load_platform_cookie_header,
    save_platform_cookie,
)


def test_saves_youtube_cookie_to_dotenv_and_process_environment(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv(YOUTUBE_PLATFORM.cookie_env, raising=False)

    save_platform_cookie(
        tmp_path,
        YOUTUBE_PLATFORM,
        "Cookie: SID=session; SAPISID=secret; LOGIN_INFO=login",
    )

    assert has_platform_cookie(tmp_path, YOUTUBE_PLATFORM)
    assert "YOUTUBE_COOKIE=SID=session; SAPISID=secret; LOGIN_INFO=login" in (
        tmp_path / ".env"
    ).read_text(encoding="utf-8")
    monkeypatch.delenv(YOUTUBE_PLATFORM.cookie_env, raising=False)
    assert "SID=session" in load_platform_cookie_header(tmp_path, YOUTUBE_PLATFORM)


def test_rejects_cookie_without_douyin_login_field(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv(DOUYIN_PLATFORM.cookie_env, raising=False)

    with pytest.raises(ExternalCookieInitError, match="缺少登录字段"):
        save_platform_cookie(tmp_path, DOUYIN_PLATFORM, "s_v_web_id=visitor")

    assert not (tmp_path / ".env").exists()


def test_saves_douyin_cookie_to_dotenv_and_process_environment(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv(DOUYIN_PLATFORM.cookie_env, raising=False)

    save_platform_cookie(
        tmp_path,
        DOUYIN_PLATFORM,
        "Cookie: sessionid=session; sessionid_ss=secure; sid_tt=token",
    )

    assert has_platform_cookie(tmp_path, DOUYIN_PLATFORM)
    assert "DOUYIN_COOKIE=sessionid=session; sessionid_ss=secure; sid_tt=token" in (
        tmp_path / ".env"
    ).read_text(encoding="utf-8")
    monkeypatch.delenv(DOUYIN_PLATFORM.cookie_env, raising=False)
    assert "sessionid=session" in load_platform_cookie_header(tmp_path, DOUYIN_PLATFORM)
