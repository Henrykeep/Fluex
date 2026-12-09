from __future__ import annotations

from backend.shared.browser_runtime import (
    BROWSER_EXECUTABLE_ENV,
    BROWSER_LOGIN_UNAVAILABLE_MESSAGE,
    find_browser_executable,
)


def test_prefers_explicit_browser_path(monkeypatch, tmp_path) -> None:
    executable_path = tmp_path / "chrome"
    executable_path.write_text("", encoding="utf-8")
    monkeypatch.setenv(BROWSER_EXECUTABLE_ENV, str(executable_path))

    executable = find_browser_executable(
        exists=lambda path: path == executable_path,
        which=lambda _command: None,
    )

    assert executable == str(executable_path)


def test_falls_back_to_path_lookup(monkeypatch) -> None:
    monkeypatch.delenv(BROWSER_EXECUTABLE_ENV, raising=False)

    executable = find_browser_executable(
        exists=lambda _path: False,
        which=lambda command: "/usr/bin/chromium" if command == "chromium" else None,
    )

    assert executable == "/usr/bin/chromium"


def test_returns_none_when_no_browser_is_installed(monkeypatch) -> None:
    monkeypatch.delenv(BROWSER_EXECUTABLE_ENV, raising=False)

    executable = find_browser_executable(
        exists=lambda _path: False,
        which=lambda _command: None,
    )

    assert executable is None
    assert "VSUMMARY_BROWSER_PATH" in BROWSER_LOGIN_UNAVAILABLE_MESSAGE
