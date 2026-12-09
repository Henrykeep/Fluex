from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.shared.bilibili_ytdlp import has_bilibili_cookie, load_bilibili_cookie_header


class BilibiliCookieStatusTest(unittest.TestCase):
    def test_reads_cookie_from_dotenv(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            dotenv = Path(root) / ".env"
            dotenv.write_text(
                "BILIBILI_COOKIE=SESSDATA=session-value; bili_jct=csrf\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"BILIBILI_COOKIE": "", "BILIBILI_SESSDATA": ""}):
                self.assertTrue(has_bilibili_cookie(Path(root)))
                self.assertIn("SESSDATA=session-value", load_bilibili_cookie_header(Path(root)))

    def test_process_environment_takes_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / ".env").write_text(
                "BILIBILI_COOKIE=SESSDATA=dotenv-value\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"BILIBILI_COOKIE": "SESSDATA=process-value"}, clear=False):
                self.assertEqual(
                    load_bilibili_cookie_header(Path(root)),
                    "SESSDATA=process-value",
                )

    def test_cookie_without_sessdata_is_not_configured(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / ".env").write_text(
                "BILIBILI_COOKIE=bili_jct=csrf-only\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"BILIBILI_COOKIE": "", "BILIBILI_SESSDATA": ""}):
                self.assertFalse(has_bilibili_cookie(Path(root)))


if __name__ == "__main__":
    unittest.main()
