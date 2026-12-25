"""生成产物对象键复用 put_staging 已算好的内容摘要，不再整读源文件。"""

from __future__ import annotations

import hashlib
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from sqlalchemy import text


def _jpg(path, color):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (12, 8), color).save(path)
    return path


def _rows(mysql_sessions, video_id):
    with mysql_sessions() as session:
        return session.execute(
            text("SELECT kind,blob_key,sha256 FROM artifacts WHERE video_id=:video"), {"video": video_id}
        ).mappings().all()


def test_generated_artifacts_reuse_staged_digest_without_rereading_source(stored_video, mysql_sessions, tmp_path):
    workspace, _series_id, video_id = stored_video
    files = [_jpg(tmp_path / "pool" / f"frame-{index}.jpg", (index * 60, 10, 10)) for index in range(2)]
    single = _jpg(tmp_path / "single" / "cover.jpg", (0, 200, 0))

    # 旧实现先在源文件上整份 read_bytes 求摘要；新实现直接使用 put_staging 的 sha256。
    with patch.object(Path, "read_bytes", side_effect=AssertionError("source file must not be re-read")):
        workspace.save_generated_artifacts(
            video_id=video_id, kind="visual_frame", source_paths=files, media_type="image/jpeg"
        )
        workspace.save_generated_artifact(
            video_id=video_id, kind="cover", source_path=single, media_type="image/jpeg"
        )

    rows = _rows(mysql_sessions, video_id)
    assert len(rows) == 3
    blob_root = tmp_path / "blobs" / "objects"
    for path in [*files, single]:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        matched = [row for row in rows if row["blob_key"].endswith(f"/{digest}/{path.name}")]
        assert len(matched) == 1
        assert matched[0]["sha256"] == digest
        assert blob_root.joinpath(*matched[0]["blob_key"].split("/")).is_file()
