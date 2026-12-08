from __future__ import annotations

import unittest

from backend.bilibili.ytdlp_bilibili import _BILIBILI_DOWNLOAD_FORMATS, _capped_download_formats


class BilibiliDownloadFormatTests(unittest.TestCase):
    def test_default_formats_prefer_h264_and_aac(self) -> None:
        for label, selector in _BILIBILI_DOWNLOAD_FORMATS:
            with self.subTest(label=label):
                alternatives = selector.split("/")
                self.assertIn("vcodec^=avc", alternatives[0])
                # The merged audio stream must also be playable on iOS Safari.
                if "+ba" in alternatives[0]:
                    self.assertIn("acodec^=mp4a", alternatives[0])
                # Keep an unrestricted fallback for videos without H.264.
                self.assertTrue(any("vcodec^=avc" not in item for item in alternatives))

    def test_default_formats_still_cap_resolution_and_frame_rate(self) -> None:
        selectors = {label: selector for label, selector in _BILIBILI_DOWNLOAD_FORMATS}
        self.assertIn("height<=720", selectors["720p 30fps"])
        self.assertIn("fps<=30", selectors["720p 30fps"])
        self.assertIn("height<=480", selectors["480p"])

    def test_capped_formats_prefer_h264_and_aac(self) -> None:
        for label, selector in _capped_download_formats(1080):
            with self.subTest(label=label):
                self.assertIn("vcodec^=avc", selector)
                self.assertTrue(any("vcodec^=avc" not in item for item in selector.split("/")))

    def test_capped_formats_reject_non_positive_heights(self) -> None:
        with self.assertRaises(ValueError):
            _capped_download_formats(0)


if __name__ == "__main__":
    unittest.main()
