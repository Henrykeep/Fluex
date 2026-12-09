from __future__ import annotations

import pytest

from backend.shared.cookie_header import normalize_cookie_header


def test_extracts_only_the_cookie_line_from_request_headers() -> None:
    raw = """GET /watch HTTP/1.1
Host: www.youtube.com
Cookie: SID=session; SAPISID=secret
User-Agent: browser
"""

    assert normalize_cookie_header(raw) == "SID=session; SAPISID=secret"


def test_flattens_multiline_cookie_values_and_removes_duplicates() -> None:
    raw = "Cookie: UID=42;\n vc3=token; UID=ignored"

    assert normalize_cookie_header(raw) == "UID=42; vc3=token"


def test_rejects_netscape_cookie_files() -> None:
    with pytest.raises(ValueError, match="cookies.txt"):
        normalize_cookie_header("# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tSID\tvalue")
