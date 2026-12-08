from __future__ import annotations

from contextlib import contextmanager
import tempfile
import unittest
from pathlib import Path
from threading import Event, Lock, Thread
from unittest.mock import MagicMock, Mock

from sqlalchemy.exc import IntegrityError

from backend.core.blob_store import BlobReference
from backend.video_summary.infrastructure.persistence.execution_context import JobLeaseLostError
from backend.video_summary.infrastructure.persistence.file_blob_store import FileBlobStore
from backend.video_summary.infrastructure.persistence.models import ExternalMediaReference
from backend.video_summary.infrastructure.persistence.sql_video_workspace import SqlVideoWorkspace
from backend.video_summary.library.models import VideoSourceDTO


def _source(path: Path) -> VideoSourceDTO:
    return VideoSourceDTO(
        series_id="series-1",
        video_id="video-1",
        title="Video",
        source_name=path.name,
        source_path=path,
        output_dir=path.parent / "jobs",
        processed=False,
        source_type="video",
    )


class _InMemoryPreviewWorkspace(SqlVideoWorkspace):
    """Keep preview artifacts in memory so the lifecycle race is testable.

    Everything that matters for the race (the per-video lock, the optimized
    copy, the blob store) stays real; only the artifact table is replaced by a
    list so the test does not need a database.
    """

    def __init__(self, root: Path, media_processor: Mock) -> None:
        super().__init__(
            session_factory=MagicMock(),
            blob_store=FileBlobStore(root / "blobs"),
            cache_root=root / "cache",
            workspace_id="workspace-1",
            media_processor=media_processor,
        )
        self.preview_blobs: list[BlobReference] = []

    def _owned_video_id(self, series_id: str, video_id: str) -> str | None:
        del series_id
        return video_id

    def _materialize_browser_preview(self, video_id: str) -> Path | None:
        del video_id
        if not self.preview_blobs:
            return None
        return self._blobs.read_path(self.preview_blobs[-1])

    def _commit_browser_preview_locked(self, video_id: str, preview_path: Path) -> BlobReference:
        with preview_path.open("rb") as stream:
            staged = self._blobs.put_staging(
                job_id=f"preview{video_id}", source=stream, content_type="video/mp4",
            )
        reference = self._blobs.commit(
            staged,
            object_key=f"artifacts/{video_id}/browser_preview/"
            f"{staged.sha256[:16]}{preview_path.suffix.lower()}",
        )
        self.preview_blobs.append(reference)
        return reference

    def _delete_browser_previews_locked(self, video_id: str, *, keep_key: str | None = None) -> None:
        del video_id
        kept: list[BlobReference] = []
        for reference in self.preview_blobs:
            if reference.key == keep_key:
                kept.append(reference)
            else:
                self._blobs.delete(reference)
        self.preview_blobs = kept


class PreviewConcurrencyTests(unittest.TestCase):
    def test_concurrent_preview_requests_build_one_derivative(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_path = root / "source.mp4"
            source_path.write_bytes(b"av1 source")
            preview_path = root / "previews" / "preview.mp4"
            preview_path.parent.mkdir(parents=True)
            preview_path.write_bytes(b"h264 preview")

            workspace = _InMemoryPreviewWorkspace(root, Mock())
            workspace.get_video_source = Mock(return_value=_source(source_path))
            workspace._media_processor.needs_browser_playback_optimization.return_value = False
            workspace._media_processor.needs_browser_playback_transcode.side_effect = (
                lambda path: Path(path).resolve() == source_path.resolve()
            )

            transcode_started = Event()
            release_create = Event()
            second_create_started = Event()
            state = {"created": False}
            create_calls: list[Path] = []

            def create(video_id: str, path: Path, *, transcode_incompatible: bool = True) -> Path:
                del video_id, transcode_incompatible
                if create_calls:
                    second_create_started.set()
                create_calls.append(path)
                if not state["created"]:
                    transcode_started.set()
                    self.assertTrue(release_create.wait(timeout=5))
                    state["created"] = True
                return preview_path

            workspace._create_browser_preview_locked = Mock(side_effect=create)
            workspace._materialize_browser_preview = Mock(
                side_effect=lambda _video_id: preview_path if state["created"] else None
            )

            # Detect the second request reaching the lock, while the first one
            # still holds it inside the gated "transcode".
            real_lock = workspace._preview_lock
            lock_attempts = 0
            lock_guard = Lock()
            second_lock_attempted = Event()

            @contextmanager
            def tracked_lock(video_id: str):
                nonlocal lock_attempts
                with lock_guard:
                    lock_attempts += 1
                    attempt = lock_attempts
                if attempt == 2:
                    second_lock_attempted.set()
                with real_lock(video_id):
                    yield

            workspace._preview_lock = tracked_lock

            results: list[VideoSourceDTO | None] = []
            errors: list[Exception] = []

            def request_preview() -> None:
                try:
                    results.append(workspace.get_video_preview_source("series-1", "video-1"))
                except Exception as exc:  # noqa: BLE001 - asserted below
                    errors.append(exc)

            first = Thread(target=request_preview, daemon=True)
            first.start()
            self.assertTrue(transcode_started.wait(timeout=5))
            second = Thread(target=request_preview, daemon=True)
            second.start()
            self.assertTrue(second_lock_attempted.wait(timeout=5))
            # The second request must be parked on the lock, not transcoding.
            self.assertFalse(second_create_started.wait(timeout=0.5))
            release_create.set()
            first.join(timeout=5)
            second.join(timeout=5)

            self.assertEqual([], errors)
            self.assertEqual(1, len(create_calls))
            self.assertEqual([preview_path, preview_path], [result.source_path for result in results])

    def test_relink_waits_for_in_flight_preview_and_removes_stale_derivative(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            old_source = root / "old-av1.mp4"
            old_source.write_bytes(b"av1 source")
            new_source = root / "new-h264.mp4"
            new_source.write_bytes(b"h264 source")

            media_processor = Mock()
            media_processor.needs_browser_playback_optimization.return_value = False
            media_processor.needs_browser_playback_transcode.side_effect = (
                lambda path: Path(path).resolve() == old_source.resolve()
            )
            workspace = _InMemoryPreviewWorkspace(root, media_processor)
            workspace.get_video_source = Mock(return_value=_source(old_source))

            external = ExternalMediaReference(video_id="video-1", source_path=str(old_source))
            workspace._sessions.return_value.__enter__.return_value.execute.return_value.mappings.return_value.first.return_value = {
                "id": "video-1", "storage_mode": "external_reference",
            }
            workspace._sessions.begin.return_value.__enter__.return_value.get.return_value = external

            transcode_started = Event()
            release_transcode = Event()

            def transcode(preview_path: Path) -> Path:
                transcode_started.set()
                self.assertTrue(release_transcode.wait(timeout=5))
                preview_path.write_bytes(b"h264 preview")
                return preview_path

            media_processor.ensure_browser_playable_mp4.side_effect = transcode

            real_lock = workspace._preview_lock
            lock_attempts = 0
            lock_guard = Lock()
            relink_lock_attempted = Event()

            @contextmanager
            def tracked_lock(video_id: str):
                nonlocal lock_attempts
                with lock_guard:
                    lock_attempts += 1
                    attempt = lock_attempts
                if attempt == 2:
                    relink_lock_attempted.set()
                with real_lock(video_id):
                    yield

            workspace._preview_lock = tracked_lock

            preview_results: list[VideoSourceDTO | None] = []
            errors: list[Exception] = []
            relink_done = Event()

            def request_preview() -> None:
                try:
                    preview_results.append(workspace.get_video_preview_source("series-1", "video-1"))
                except Exception as exc:  # noqa: BLE001 - asserted below
                    errors.append(exc)

            def relink() -> None:
                try:
                    workspace.relink_external_video(
                        series_id="series-1", video_id="video-1", source_path=new_source,
                    )
                except Exception as exc:  # noqa: BLE001 - asserted below
                    errors.append(exc)
                finally:
                    relink_done.set()

            first = Thread(target=request_preview, daemon=True)
            first.start()
            self.assertTrue(transcode_started.wait(timeout=5))
            relink_thread = Thread(target=relink, daemon=True)
            relink_thread.start()
            self.assertTrue(relink_lock_attempted.wait(timeout=5))
            # Relink must wait for the preview lock instead of swapping the
            # source underneath the running conversion.
            self.assertFalse(relink_done.wait(timeout=0.5))
            self.assertEqual([], workspace.preview_blobs)
            release_transcode.set()
            first.join(timeout=5)
            relink_thread.join(timeout=5)

            self.assertEqual([], errors)
            self.assertTrue(relink_done.is_set())
            self.assertEqual(str(new_source), external.source_path)
            # The stale AV1 derivative was committed by the first request and
            # then removed by the relink that ran after it.
            self.assertEqual([], workspace.preview_blobs)
            self.assertEqual(1, len(preview_results))
            self.assertIsNotNone(preview_results[0])
            self.assertFalse(preview_results[0].source_path.exists())
            artifacts_root = root / "blobs" / "objects" / "artifacts"
            self.assertEqual([], list(artifacts_root.rglob("*.mp4")) if artifacts_root.exists() else [])

    def test_delete_video_waits_for_an_in_flight_preview_lock(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            sessions = MagicMock()
            sessions.return_value.__enter__.return_value.execute.return_value.scalar.return_value = "video-1"
            sessions.begin.return_value.__enter__.return_value.execute.return_value.scalar.return_value = None
            workspace = SqlVideoWorkspace(
                session_factory=sessions,
                blob_store=Mock(),
                cache_root=Path(temp_dir) / "cache",
                workspace_id="workspace-1",
            )

            finished = Event()

            def delete() -> None:
                workspace.delete_video("series-1", "video-1")
                finished.set()

            with workspace._preview_lock("video-1"):
                thread = Thread(target=delete, daemon=True)
                thread.start()
                self.assertFalse(finished.wait(timeout=0.5))
            thread.join(timeout=5)
            self.assertTrue(finished.is_set())

    def test_delete_series_does_not_wait_for_an_in_flight_transcode(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            sessions = MagicMock()
            sessions.begin.return_value.__enter__.return_value.execute.return_value.scalar.return_value = None
            workspace = SqlVideoWorkspace(
                session_factory=sessions,
                blob_store=Mock(),
                cache_root=Path(temp_dir) / "cache",
                workspace_id="workspace-1",
            )

            finished = Event()

            def delete() -> None:
                workspace.delete_series("series-1")
                finished.set()

            # Holding the per-video lock (an in-flight 25-minute transcode)
            # must not block a series deletion any more.
            with workspace._preview_lock("video-1"):
                thread = Thread(target=delete, daemon=True)
                thread.start()
                self.assertTrue(finished.wait(timeout=2))
            thread.join(timeout=5)
            self.assertTrue(finished.is_set())

    def test_delete_series_handles_hundreds_of_videos_without_per_video_locks(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            video_ids = [f"video-{index}" for index in range(300)]
            sessions = MagicMock()
            begin = sessions.begin.return_value.__enter__.return_value
            begin.execute.return_value.scalar.side_effect = ["series-1", None]
            begin.execute.return_value.scalars.return_value = video_ids
            begin.execute.return_value.mappings.return_value.all.return_value = []
            workspace = SqlVideoWorkspace(
                session_factory=sessions,
                blob_store=Mock(),
                cache_root=root / "cache",
                workspace_id="workspace-1",
            )

            self.assertTrue(workspace.delete_series("series-1"))

            # The delete path must stay O(1) in file descriptors: no
            # per-video lock files may be created for a large series.
            self.assertFalse((root / "cache" / "preview-locks").exists())

    def test_preview_commit_waits_for_the_workspace_lifecycle_lock(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            preview_path = root / "preview.mp4"
            preview_path.write_bytes(b"preview bytes")
            sessions = MagicMock()
            begin = sessions.begin.return_value.__enter__.return_value
            begin.execute.return_value.scalar.return_value = 1
            sessions.return_value.__enter__.return_value.execute.return_value.scalar.return_value = 1
            workspace = SqlVideoWorkspace(
                session_factory=sessions,
                blob_store=FileBlobStore(root / "blobs"),
                cache_root=root / "cache",
                workspace_id="workspace-1",
            )

            finished = Event()

            def commit() -> None:
                workspace._commit_browser_preview_locked("video-1", preview_path)
                finished.set()

            with workspace._lifecycle_lock():
                thread = Thread(target=commit, daemon=True)
                thread.start()
                self.assertFalse(finished.wait(timeout=0.5))
            thread.join(timeout=5)
            self.assertTrue(finished.is_set())


class BrowserPreviewCommitTests(unittest.TestCase):
    def test_commit_failure_removes_the_just_committed_blob(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            preview_path = root / "preview.mp4"
            preview_path.write_bytes(b"preview bytes")
            sessions = MagicMock()
            begin_session = sessions.begin.return_value.__enter__.return_value
            begin_session.execute.return_value.scalar.return_value = 1
            begin_session.add.side_effect = RuntimeError("artifact insert failed")
            sessions.return_value.__enter__.return_value.execute.return_value.scalar.return_value = None
            workspace = SqlVideoWorkspace(
                session_factory=sessions,
                blob_store=FileBlobStore(root / "blobs"),
                cache_root=root / "cache",
                workspace_id="workspace-1",
            )

            with self.assertRaises(RuntimeError):
                workspace._commit_browser_preview_locked("video-1", preview_path)

            preview_dir = root / "blobs" / "objects" / "artifacts" / "video-1" / "browser_preview"
            self.assertEqual([], list(preview_dir.glob("*")) if preview_dir.exists() else [])

    def test_commit_keeps_the_blob_when_the_row_was_inserted_concurrently(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            preview_path = root / "preview.mp4"
            preview_path.write_bytes(b"preview bytes")
            sessions = MagicMock()
            begin_session = sessions.begin.return_value.__enter__.return_value
            begin_session.execute.return_value.scalar.return_value = 1
            begin_session.add.side_effect = IntegrityError("INSERT artifacts", {}, Exception("duplicate blob key"))
            # The duplicate row means another worker committed the same content.
            sessions.return_value.__enter__.return_value.execute.return_value.scalar.return_value = 1
            workspace = SqlVideoWorkspace(
                session_factory=sessions,
                blob_store=FileBlobStore(root / "blobs"),
                cache_root=root / "cache",
                workspace_id="workspace-1",
            )

            reference = workspace._commit_browser_preview_locked("video-1", preview_path)

            self.assertTrue(workspace._blobs.read_path(reference).is_file())

    def test_commit_propagates_lease_loss_even_when_a_row_exists(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            preview_path = root / "preview.mp4"
            preview_path.write_bytes(b"preview bytes")
            sessions = MagicMock()
            begin_session = sessions.begin.return_value.__enter__.return_value
            begin_session.execute.return_value.scalar.return_value = 1
            begin_session.add.side_effect = JobLeaseLostError("lease lost")
            # A row with the same content-addressed key already exists, but a
            # lost lease must never be reported as a successful publish.
            sessions.return_value.__enter__.return_value.execute.return_value.scalar.return_value = 1
            workspace = SqlVideoWorkspace(
                session_factory=sessions,
                blob_store=FileBlobStore(root / "blobs"),
                cache_root=root / "cache",
                workspace_id="workspace-1",
            )

            with self.assertRaises(JobLeaseLostError):
                workspace._commit_browser_preview_locked("video-1", preview_path)

            preview_dir = root / "blobs" / "objects" / "artifacts" / "video-1" / "browser_preview"
            self.assertEqual(1, len(list(preview_dir.glob("*.mp4"))))

    def test_preview_waiting_on_a_deleted_video_is_cleaned_up(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            preview_path = root / "preview.mp4"
            preview_path.write_bytes(b"preview bytes")
            sessions = MagicMock()
            begin_session = sessions.begin.return_value.__enter__.return_value
            # The video row disappeared while the preview was being prepared.
            begin_session.execute.return_value.scalar.return_value = None
            sessions.return_value.__enter__.return_value.execute.return_value.scalar.return_value = None
            workspace = SqlVideoWorkspace(
                session_factory=sessions,
                blob_store=FileBlobStore(root / "blobs"),
                cache_root=root / "cache",
                workspace_id="workspace-1",
            )

            with self.assertRaises(LookupError):
                workspace._commit_browser_preview_locked("video-1", preview_path)

            preview_dir = root / "blobs" / "objects" / "artifacts" / "video-1" / "browser_preview"
            self.assertEqual([], list(preview_dir.glob("*")) if preview_dir.exists() else [])


class PreviewLockPathSafetyTests(unittest.TestCase):
    def test_lock_names_never_escape_the_lock_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            workspace = SqlVideoWorkspace(
                session_factory=MagicMock(),
                blob_store=Mock(),
                cache_root=root / "cache",
                workspace_id="workspace-1",
            )
            outside = root / "target.lock"
            outside.write_text("must survive")
            hostile_ids = [
                "..\\..\\target",
                str(root / "absolute" / "evil"),
                "\\\\server\\share\\evil",
                "x" * 4096,
            ]
            for video_id in hostile_ids:
                with workspace._preview_lock(video_id):
                    pass

            self.assertEqual("must survive", outside.read_text())
            lock_dir = root / "cache" / "preview-locks"
            lock_files = list(lock_dir.iterdir())
            self.assertEqual(len(hostile_ids), len(lock_files))
            for lock_file in lock_files:
                self.assertEqual(lock_dir.resolve(), lock_file.parent.resolve())
                self.assertRegex(lock_file.name, r"^[0-9a-f]{64}\.lock$")

    def test_hostile_video_ids_are_rejected_before_any_lock_is_taken(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            sessions = MagicMock()
            sessions.return_value.__enter__.return_value.execute.return_value.scalar.return_value = None
            workspace = SqlVideoWorkspace(
                session_factory=sessions,
                blob_store=Mock(),
                cache_root=root / "cache",
                workspace_id="workspace-1",
            )

            self.assertIsNone(workspace.get_video_preview_source("series-1", "..\\..\\video"))
            self.assertFalse(workspace.delete_video("series-1", "C:\\Users\\Public\\evil"))
            self.assertFalse((root / "cache" / "preview-locks").exists())


if __name__ == "__main__":
    unittest.main()
