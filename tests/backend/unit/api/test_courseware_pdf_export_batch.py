"""课件 PDF 导出优先走一次查询的批量制品读取。"""

from types import SimpleNamespace

import backend.api.routes.videos as videos_module
from backend.api.routes.videos import export_video_courseware_pdf


class _BatchWorkspace:
    def __init__(self, deck, files):
        self._deck = deck
        self._files = files
        self.batch_calls = []
        self.single_calls = []

    def get_video_card(self, series_id, video_id):
        return SimpleNamespace(title="Deck", id=video_id)

    def get_video_courseware(self, series_id, video_id):
        return self._deck

    def materialize_artifacts(self, *, video_id, kind, filenames):
        self.batch_calls.append((video_id, kind, list(filenames)))
        return {filename: self._files.get(filename) for filename in filenames}

    def materialize_artifact(self, *, video_id, kind, filename):
        self.single_calls.append(filename)
        return self._files.get(filename)


class _PerFileWorkspace(_BatchWorkspace):
    materialize_artifacts = None


def _patch_pdf(monkeypatch):
    captured = []

    def render(paths):
        captured.append(list(paths))
        return b"pdf-bytes"

    monkeypatch.setattr(videos_module, "render_courseware_pdf", render)
    return captured


def test_courseware_pdf_export_materializes_slides_in_one_batch(tmp_path, monkeypatch):
    first = tmp_path / "slide-01.webp"
    first.write_bytes(b"slide one")
    second = tmp_path / "slide-02.webp"
    second.write_bytes(b"slide two")
    deck = {"slides": [
        {"image_filename": "slide-01.webp"},
        {"image_filename": ""},
        "not-a-mapping",
        {"image_filename": "missing.webp"},
        {"image_filename": "slide-02.webp"},
    ]}
    workspace = _BatchWorkspace(deck, {"slide-01.webp": first, "slide-02.webp": second})
    captured = _patch_pdf(monkeypatch)

    response = export_video_courseware_pdf("series-1", "video-1", SimpleNamespace(linked_series_workspace=workspace))

    assert response.body == b"pdf-bytes"
    # 幻灯片清单一次交给批量读取，未逐文件查询。
    assert workspace.batch_calls == [("video-1", "courseware_slide", ["slide-01.webp", "missing.webp", "slide-02.webp"])]
    assert workspace.single_calls == []
    # PDF 页面顺序跟幻灯片清单一致，缺失文件被跳过。
    assert captured == [[first, second]]


def test_courseware_pdf_export_falls_back_to_per_file_reads(tmp_path, monkeypatch):
    first = tmp_path / "slide-01.webp"
    first.write_bytes(b"slide one")
    deck = {"slides": [{"image_filename": "slide-01.webp"}, {"image_filename": "missing.webp"}]}
    workspace = _PerFileWorkspace(deck, {"slide-01.webp": first})
    captured = _patch_pdf(monkeypatch)

    response = export_video_courseware_pdf("series-1", "video-1", SimpleNamespace(linked_series_workspace=workspace))

    assert response.body == b"pdf-bytes"
    assert workspace.batch_calls == []
    assert workspace.single_calls == ["slide-01.webp", "missing.webp"]
    assert captured == [[first]]
