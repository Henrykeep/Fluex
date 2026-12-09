from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from backend.bilibili.qr_login import BilibiliQrLoginService


class BilibiliQrLoginServiceTest(unittest.TestCase):
    def test_start_returns_qr_image_and_key(self) -> None:
        def fake_get(url: str, **_: object) -> httpx.Response:
            self.assertIn("/qrcode/generate", url)
            return httpx.Response(
                200,
                request=httpx.Request("GET", url),
                json={
                    "code": 0,
                    "data": {
                        "qrcode_key": "qr-key",
                        "url": "https://account.bilibili.com/h5/account-h5/auth/scan-web?qrcode_key=qr-key",
                    },
                },
            )

        with tempfile.TemporaryDirectory() as root, patch("backend.bilibili.qr_login.httpx.get", side_effect=fake_get):
            payload = BilibiliQrLoginService(root_dir=Path(root)).start()

        self.assertEqual(payload["qrcode_key"], "qr-key")
        self.assertTrue(str(payload["image_data_url"]).startswith("data:image/png;base64,"))

    def test_poll_reports_scan_state(self) -> None:
        def fake_get(url: str, **_: object) -> httpx.Response:
            self.assertIn("/qrcode/poll", url)
            return httpx.Response(
                200,
                request=httpx.Request("GET", url),
                json={"code": 0, "data": {"code": 86090, "message": "scanned"}},
            )

        with tempfile.TemporaryDirectory() as root, patch("backend.bilibili.qr_login.httpx.get", side_effect=fake_get):
            payload = BilibiliQrLoginService(root_dir=Path(root)).poll("qr-key")

        self.assertEqual(payload["status"], "waiting_confirm")
        self.assertFalse(payload["configured"])

    def test_poll_success_persists_cookie(self) -> None:
        login_url = (
            "https://passport.biligame.com/crossDomain?"
            "SESSDATA=session%2Cvalue&bili_jct=csrf&DedeUserID=42&DedeUserID__ckMd5=md5&sid=sid"
        )

        def fake_get(url: str, **_: object) -> httpx.Response:
            self.assertIn("/qrcode/poll", url)
            return httpx.Response(
                200,
                request=httpx.Request("GET", url),
                json={"code": 0, "data": {"code": 0, "message": "success", "url": login_url}},
            )

        with tempfile.TemporaryDirectory() as root, patch("backend.bilibili.qr_login.httpx.get", side_effect=fake_get):
            with patch.dict(os.environ, {}, clear=False):
                payload = BilibiliQrLoginService(root_dir=Path(root)).poll("qr-key")
                saved = (Path(root) / ".env").read_text(encoding="utf-8")
                self.assertIn("BILIBILI_COOKIE=SESSDATA=session,value", saved)
                self.assertIn("bili_jct=csrf", saved)
                self.assertIn("DedeUserID=42", saved)

        self.assertEqual(payload["status"], "succeeded")
        self.assertTrue(payload["configured"])


if __name__ == "__main__":
    unittest.main()
