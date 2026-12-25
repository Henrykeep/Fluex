"""面向现有库 DTO 的 MySQL 读取实现。"""

from __future__ import annotations

import logging
import mimetypes
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from threading import Lock, RLock
from typing import Any
from uuid import uuid4

from datetime import datetime, timezone
import json
import hashlib
from urllib.parse import quote
from sqlalchemy import bindparam, text
from sqlalchemy.exc import IntegrityError
from filelock import FileLock
from backend.video_summary.infrastructure.persistence.execution_context import require_execution_lease, observe_video_version, current_execution_claim
from sqlalchemy.orm import Session, sessionmaker

from backend.core.blob_store import BlobReference, BlobStore, BlobStoreError
from backend.core.errors import ActiveJobConflictError
from backend.video_summary.infrastructure.persistence.control_plane_repository import SqlControlPlaneRepository
from backend.video_summary.infrastructure.persistence.current_content_repository import SqlCurrentContentRepository
from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.models import Artifact, ExternalMediaReference, MediaObject, OutboxEvent, Video
from backend.video_summary.infrastructure.media_tools import FfmpegMediaProcessor
from backend.video_summary.infrastructure.persistence.sql_rag_source import SqlRagSourceRepository
from backend.video_summary.generation.renderers import parse_markdown
from backend.video_summary.library.markdown_exports import parse_transcript_markdown
from backend.video_summary.library.models import (
    AgentVideoContextDTO, AiSummaryVisualEvidenceDTO, ChapterCardDTO, KnowledgeCardDTO, LibrarySeriesDTO, LibraryVideoCardDTO, TranscriptSegmentDTO,
    VideoChapterCardsDTO, VideoKnowledgeCardsDTO, VideoMindmapDTO, VideoNoteDTO,
    VideoAiSummaryDTO, VideoAiSummaryVisualEvidenceDTO, VideoNotesDTO, VideoSourceDTO, VideoSummaryDTO, VideoTranscriptDTO, VideoWorkspaceToolsDTO, WorkspaceDTO, WorkspaceToolDTO,
)
from backend.video_summary.library.linked_models import LinkedSeries, LinkedVideo
from backend.video_summary.library.constants import (
    AUDIO_SUFFIXES,
    BILIBILI_INBOX_SOURCE_KIND,
    BILIBILI_INBOX_TITLE,
    MEDIA_STORAGE_MODES,
    MEDIA_SUFFIXES,
)
from backend.core.citations import CitationReference


LOGGER = logging.getLogger(__name__)

_BROWSER_PREVIEW_KIND = "browser_preview"
# File locks are serialized per lock path across threads and processes. The
# thread registry is module-wide because several SqlVideoWorkspace instances
# (provider eviction / multi-worker) can share one process.
_THREAD_LOCKS: dict[str, RLock] = {}
_THREAD_LOCKS_GUARD = Lock()


def _stable_lock_name(identifier: str) -> str:
    """Hash arbitrary identifiers before using them in a filesystem path.

    Video ids come from URL path params, where an absolute, UNC or ``..``
    segment would otherwise escape the lock directory; FileLock also unlinks
    its lock file on release unless the file is preserved.
    """
    return hashlib.sha256(identifier.encode("utf-8")).hexdigest()


def _library_video_card(video: Any, source: LinkedVideo | None, cover_sha: str | None) -> LibraryVideoCardDTO:
    """Build one card from the row projection shared by ``list_series`` and ``get_video_card``."""
    linked = video["source_kind"] not in {"video", "audio", "local"} and video["blob_key"] is None and video["external_path"] is None and video["content_version"] == 0 and video["transcript_video_id"] is None
    missing_external = video["external_path"] is not None and not Path(video["external_path"]).is_file()
    source_type = ("audio" if Path(video["external_path"]).suffix.lower() in AUDIO_SUFFIXES else "video") if video["external_path"] is not None else ("video" if linked or source is not None else video["source_kind"])
    return LibraryVideoCardDTO(
        id=video["id"], title=video["title"], source_name=Path(video["external_path"] or video["blob_key"] or "media").name,
        processed=video["summary_video_id"] is not None, status="source_missing" if missing_external else ("ready" if video["content_version"] > 0 else ("linked" if linked else "pending")),
        has_transcript=video["transcript_video_id"] is not None, source_type=source_type,
        is_linked=linked,
        source_id=source.source_id if source is not None else video["external_source_id"] or "",
        item_index=source.item_index if source is not None else 0,
        source_url=source.source_url if source is not None else "",
        provider=source.provider if source is not None else video["source_kind"] if linked else "",
        cover_url=(f"/api/videos/{quote(video['series_id'], safe='')}/{quote(video['id'], safe='')}/cover?v={cover_sha[:12]}"
                   if cover_sha else ""),
        duration_seconds=(video["duration_ms"] / 1000 if video["duration_ms"] else
                          float(source.duration_seconds) if source is not None and source.duration_seconds else None),
        updated_at=video["updated_at"].isoformat() if video["updated_at"] is not None else "",
    )


class SqlVideoWorkspace:
    """SQL 权威库的读取面；不读取旧 ``workspace`` 目录。"""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        blob_store: BlobStore,
        cache_root: Path,
        workspace_id: str,
        media_processor: FfmpegMediaProcessor | None = None,
        media_preview_enabled: bool = True,
    ) -> None:
        if not workspace_id.strip():
            raise ValueError("SqlVideoWorkspace requires an explicit workspace_id.")
        self._sessions = session_factory
        self._blobs = blob_store
        self._cache_root = cache_root
        self._workspace_id = workspace_id
        self._control = SqlControlPlaneRepository(session_factory)
        self._content = SqlCurrentContentRepository(session_factory)
        self._rag_source = SqlRagSourceRepository(session_factory)
        self._media_processor = media_processor or FfmpegMediaProcessor()
        self._media_preview_enabled = media_preview_enabled

    @property
    def cache_root(self) -> Path:
        return self._cache_root

    @property
    def session_factory(self) -> sessionmaker[Session]:
        return self._sessions

    @property
    def blob_store(self) -> BlobStore:
        return self._blobs

    @property
    def workspace_id(self) -> str:
        """The ownership boundary bound at composition time."""

        return self._workspace_id

    @staticmethod
    def get_local_workspace_id(session_factory: sessionmaker[Session]) -> str | None:
        with session_factory() as session:
            return session.execute(
                text("SELECT id FROM workspaces WHERE owner_scope_id='local-installation' AND deleted_at IS NULL ORDER BY created_at LIMIT 1")
            ).scalar()

    def get_workspace(self) -> WorkspaceDTO:
        with self._sessions() as session:
            row = session.execute(
                text("SELECT id, title FROM workspaces WHERE id=:workspace AND deleted_at IS NULL"),
                {"workspace": self._workspace_id},
            ).mappings().first()
        if row is None:
            raise LookupError(f"workspace not found '{self._workspace_id}'")
        return WorkspaceDTO(id=row["id"], title=row["title"])

    def list_series(self) -> list[LibrarySeriesDTO]:
        """Read every published series with its video cards in one query."""
        with self._sessions() as session:
            rows = session.execute(text("""SELECT s.id AS series_id,s.title AS series_title,s.source_kind AS series_source_kind,s.external_source_url,m.payload AS linked_payload,
                v.id,v.title,v.source_kind,v.external_source_id,v.content_version,v.updated_at,mo.blob_key,e.source_path AS external_path,t.video_id AS transcript_video_id,t.duration_ms,su.video_id AS summary_video_id,
                (SELECT a.sha256 FROM artifacts a WHERE a.workspace_id=:workspace AND a.video_id=v.id AND a.kind='cover'
                    ORDER BY a.created_at DESC LIMIT 1) AS cover_sha,
                (SELECT a.sha256 FROM artifacts a WHERE a.workspace_id=:workspace AND a.video_id=v.id
                    AND a.kind='screenshot' AND a.blob_key LIKE :first ORDER BY a.created_at LIMIT 1) AS screenshot_sha
                FROM series s LEFT JOIN linked_series_metadata m ON m.series_id=s.id
                LEFT JOIN videos v ON v.series_id=s.id AND v.deleted_at IS NULL
                LEFT JOIN media_objects mo ON mo.video_id=v.id AND mo.state='ready'
                LEFT JOIN external_media_references e ON e.video_id=v.id
                LEFT JOIN transcripts t ON t.video_id=v.id
                LEFT JOIN summaries su ON su.video_id=v.id
                WHERE s.workspace_id=:workspace AND s.deleted_at IS NULL AND s.import_published=1
                ORDER BY s.position,s.created_at,v.created_at"""), {"workspace": self._workspace_id, "first": "%/chapter-01.jpg"}).mappings().all()
        series_rows: dict[str, Any] = {}
        linked_videos: dict[str, dict[str, LinkedVideo]] = {}
        by_series: dict[str, list[LibraryVideoCardDTO]] = {}
        for row in rows:
            if row["series_id"] not in series_rows:
                series_rows[row["series_id"]] = row
                linked_videos[row["series_id"]] = _linked_video_sources(row["linked_payload"])
                by_series[row["series_id"]] = []
            if row["id"] is not None:
                by_series[row["series_id"]].append(
                    _library_video_card(row, linked_videos[row["series_id"]].get(row["external_source_id"]),
                        row["cover_sha"] or row["screenshot_sha"])
                )
        return [
            LibrarySeriesDTO(
                id=row["series_id"],
                title=row["series_title"],
                videos=by_series[series_id],
                is_linked=row["series_source_kind"] == "linked",
                is_agent_managed=bool(_json_object(row["linked_payload"]).get("is_agent_managed")) if row["linked_payload"] is not None else False,
                source_url=row["external_source_url"] or "",
                kind=("playground" if row["series_source_kind"] == "playground" else "bilibili_inbox" if row["series_source_kind"] == BILIBILI_INBOX_SOURCE_KIND else "standard"),
            )
            for series_id, row in series_rows.items()
        ]

    def get_video_card(self, series_id: str, video_id: str) -> LibraryVideoCardDTO | None:
        """Read one visible video as its library card without scanning every series."""
        with self._sessions() as session:
            video = session.execute(text("""SELECT v.id,v.series_id,v.title,v.source_kind,v.external_source_id,v.content_version,v.updated_at,m.blob_key,e.source_path AS external_path,t.video_id AS transcript_video_id,t.duration_ms,su.video_id AS summary_video_id,l.payload AS linked_payload,
                (SELECT a.sha256 FROM artifacts a WHERE a.workspace_id=:workspace AND a.video_id=v.id AND a.kind='cover'
                    ORDER BY a.created_at DESC LIMIT 1) AS cover_sha,
                (SELECT a.sha256 FROM artifacts a WHERE a.workspace_id=:workspace AND a.video_id=v.id
                    AND a.kind='screenshot' AND a.blob_key LIKE :first ORDER BY a.created_at LIMIT 1) AS screenshot_sha
                FROM videos v JOIN series s ON s.id=v.series_id LEFT JOIN media_objects m ON m.video_id=v.id AND m.state='ready'
                LEFT JOIN external_media_references e ON e.video_id=v.id
                LEFT JOIN transcripts t ON t.video_id=v.id
                LEFT JOIN summaries su ON su.video_id=v.id
                LEFT JOIN linked_series_metadata l ON l.series_id=s.id
                WHERE v.id=:video AND s.id=:series AND s.workspace_id=:workspace
                AND s.deleted_at IS NULL AND s.import_published=1 AND v.deleted_at IS NULL
                LIMIT 1"""), {"video": video_id, "series": series_id, "workspace": self._workspace_id,
                "first": "%/chapter-01.jpg"}).mappings().first()
        if video is None:
            return None
        source = _linked_video_sources(video["linked_payload"]).get(video["external_source_id"])
        return _library_video_card(video, source, video["cover_sha"] or video["screenshot_sha"])

    def get_series(self, series_id: str) -> LibrarySeriesDTO | None:
        """Read one published series with its own videos in a single query."""
        with self._sessions() as session:
            rows = session.execute(text("""SELECT s.id AS series_id,s.title AS series_title,s.source_kind AS series_source_kind,s.external_source_url,m.payload AS linked_payload,
                v.id,v.title,v.source_kind,v.external_source_id,v.content_version,v.updated_at,mo.blob_key,e.source_path AS external_path,t.video_id AS transcript_video_id,t.duration_ms,su.video_id AS summary_video_id,
                (SELECT a.sha256 FROM artifacts a WHERE a.workspace_id=:workspace AND a.video_id=v.id AND a.kind='cover'
                    ORDER BY a.created_at DESC LIMIT 1) AS cover_sha,
                (SELECT a.sha256 FROM artifacts a WHERE a.workspace_id=:workspace AND a.video_id=v.id
                    AND a.kind='screenshot' AND a.blob_key LIKE :first ORDER BY a.created_at LIMIT 1) AS screenshot_sha
                FROM series s LEFT JOIN linked_series_metadata m ON m.series_id=s.id
                LEFT JOIN videos v ON v.series_id=s.id AND v.deleted_at IS NULL
                LEFT JOIN media_objects mo ON mo.video_id=v.id AND mo.state='ready'
                LEFT JOIN external_media_references e ON e.video_id=v.id
                LEFT JOIN transcripts t ON t.video_id=v.id
                LEFT JOIN summaries su ON su.video_id=v.id
                WHERE s.workspace_id=:workspace AND s.deleted_at IS NULL AND s.import_published=1
                AND s.id=:series
                ORDER BY v.created_at"""), {"workspace": self._workspace_id, "series": series_id,
                "first": "%/chapter-01.jpg"}).mappings().all()
        if not rows:
            return None
        series = rows[0]
        linked_videos = _linked_video_sources(series["linked_payload"])
        return LibrarySeriesDTO(
            id=series["series_id"],
            title=series["series_title"],
            videos=[_library_video_card(row, linked_videos.get(row["external_source_id"]),
                row["cover_sha"] or row["screenshot_sha"]) for row in rows if row["id"] is not None],
            is_linked=series["series_source_kind"] == "linked",
            is_agent_managed=bool(_json_object(series["linked_payload"]).get("is_agent_managed")) if series["linked_payload"] is not None else False,
            source_url=series["external_source_url"] or "",
            kind=("playground" if series["series_source_kind"] == "playground" else "bilibili_inbox" if series["series_source_kind"] == BILIBILI_INBOX_SOURCE_KIND else "standard"),
        )

    def get_series_title(self, series_id: str) -> str | None:
        """Read only the published series title, without loading its videos."""
        with self._sessions() as session:
            return session.execute(text("SELECT title FROM series WHERE id=:series AND workspace_id=:workspace AND deleted_at IS NULL AND import_published=1"),
                {"series": series_id, "workspace": self._workspace_id}).scalar()

    def list_active_video_ids(self, series_id: str) -> set[str]:
        """Read the visible video ids of one published series without building cards."""
        with self._sessions() as session:
            return set(session.execute(text("""SELECT v.id FROM videos v JOIN series s ON s.id=v.series_id
                WHERE s.id=:series AND s.workspace_id=:workspace
                AND s.deleted_at IS NULL AND s.import_published=1 AND v.deleted_at IS NULL"""),
                {"series": series_id, "workspace": self._workspace_id}).scalars().all())

    def get_video_title(self, series_id: str, video_id: str) -> str | None:
        """Read owned video identity without opening or materializing its original media."""
        with self._sessions() as session:
            return session.execute(text("""SELECT v.title FROM videos v JOIN series s ON s.id=v.series_id
                WHERE v.id=:video AND s.id=:series AND s.workspace_id=:workspace
                AND v.deleted_at IS NULL AND s.deleted_at IS NULL"""),
                {"video": video_id, "series": series_id, "workspace": self._workspace_id}).scalar()

    def has_source_media(self, series_id: str, video_id: str) -> bool:
        with self._sessions() as session:
            return session.execute(text("""SELECT 1 FROM videos v JOIN series s ON s.id=v.series_id
                WHERE v.id=:video AND s.id=:series AND s.workspace_id=:workspace
                AND v.deleted_at IS NULL AND s.deleted_at IS NULL AND (
                    EXISTS(SELECT 1 FROM media_objects m WHERE m.video_id=v.id AND m.state='ready') OR
                    EXISTS(SELECT 1 FROM external_media_references e WHERE e.video_id=v.id))"""),
                {"video": video_id, "series": series_id, "workspace": self._workspace_id}).scalar() is not None

    def set_media_duration(self, sha256: str, duration_seconds: float) -> None:
        import math
        if not math.isfinite(duration_seconds) or duration_seconds <= 0:
            raise ValueError('Media duration must be positive and finite.')
        with self._sessions.begin() as session:
            session.execute(text("""UPDATE videos v JOIN series s ON s.id=v.series_id
                JOIN media_objects m ON m.video_id=v.id SET v.duration_ms=:duration
                WHERE s.workspace_id=:workspace AND m.sha256=:sha AND m.state='ready'"""),
                {'duration': round(duration_seconds*1000), 'workspace': self._workspace_id, 'sha': sha256})

    def get_video_source(self, series_id: str, video_id: str) -> VideoSourceDTO | None:
        with self._sessions() as session:
            row = session.execute(text("""SELECT v.id,v.title,v.source_kind,v.external_source_id,v.content_version,m.blob_key,m.sha256,m.byte_size,m.media_type,e.source_path AS external_path,l.payload AS linked_payload
                FROM videos v JOIN series s ON s.id=v.series_id LEFT JOIN media_objects m ON m.video_id=v.id AND m.state='ready'
                LEFT JOIN external_media_references e ON e.video_id=v.id
                LEFT JOIN linked_series_metadata l ON l.series_id=s.id
                WHERE v.id=:video AND s.id=:series AND s.workspace_id=:workspace AND v.deleted_at IS NULL AND s.deleted_at IS NULL"""), {"video": video_id, "series": series_id, "workspace": self._workspace_id}).mappings().first()
        if row is None:
            return None
        observe_video_version(video_id, row["content_version"])
        claim = current_execution_claim()
        media_root = self._cache_root if claim is None else self._cache_root / "attempts" / claim.id / claim.lease_token
        linked_source = _linked_video_sources(row["linked_payload"]).get(row["external_source_id"])
        source_url = linked_source.source_url if linked_source is not None else ""
        if row["external_path"] is not None:
            source_path = Path(row["external_path"])
            if not source_path.is_absolute() or not source_path.is_file():
                return None
            source_type = "audio" if source_path.suffix.lower() in AUDIO_SUFFIXES else "video"
            return VideoSourceDTO(series_id=series_id, video_id=video_id, title=row["title"], source_name=source_path.name, source_type=source_type, source_path=source_path, output_dir=media_root / "jobs" / video_id, processed=row["content_version"] > 0, source_url=source_url)
        if row["blob_key"] is None:
            return None
        filename = Path(row["blob_key"]).name
        reference = BlobReference(row["blob_key"], row["sha256"], row["byte_size"], row["media_type"])
        try:
            source_path = self._blobs.read_path(reference)
        except BlobStoreError:
            LOGGER.exception(
                "failed to read video source",
                extra={"series_id": series_id, "video_id": video_id, "blob_key": row["blob_key"]},
            )
            return None
        return VideoSourceDTO(series_id=series_id, video_id=video_id, title=row["title"], source_name=filename, source_type=row["source_kind"], source_path=source_path, output_dir=media_root / "jobs" / video_id, processed=row["content_version"] > 0, source_url=source_url)

    def _owned_video_id(self, series_id: str, video_id: str) -> str | None:
        """Return the stored id when the video is visible in this workspace."""
        with self._sessions() as session:
            return session.execute(
                text("""SELECT v.id FROM videos v JOIN series s ON s.id=v.series_id
                    WHERE v.id=:video AND v.series_id=:series AND s.workspace_id=:workspace
                    AND v.deleted_at IS NULL AND s.deleted_at IS NULL"""),
                {"video": video_id, "series": series_id, "workspace": self._workspace_id},
            ).scalar()

    def _video_is_visible(self, session: Session, video_id: str) -> bool:
        return session.execute(
            text("""SELECT 1 FROM videos v JOIN series s ON s.id=v.series_id
                WHERE v.id=:video AND s.workspace_id=:workspace
                AND v.deleted_at IS NULL AND s.deleted_at IS NULL"""),
            {"video": video_id, "workspace": self._workspace_id},
        ).scalar() is not None

    def get_video_preview_source(self, series_id: str, video_id: str) -> VideoSourceDTO | None:
        """返回浏览器可播放的预览媒体，必要时为历史媒体补建派生 Blob。

        除“索引在尾部”的无损重封装外，编码不受浏览器支持（iOS Safari 无法
        解码 AV1/HEVC）的媒体也需要生成预览副本——第一次请求会触发一次
        转码，之后直接复用 Blob 缓存。
        """
        if not self._media_preview_enabled:
            return None
        # Resolve the stored id before building a lock path: API path params can
        # contain "..", drive-letter or UNC segments that would escape the lock
        # directory (FileLock also unlinks its lock file on release by default).
        canonical_video_id = self._owned_video_id(series_id, video_id)
        if canonical_video_id is None:
            return None
        # The source and its browser derivative must be resolved under the same
        # lock as relink/delete; otherwise a preview can be committed for a
        # source that was replaced while it was being transcoded.
        with self._preview_lock(canonical_video_id):
            source = self.get_video_source(series_id, canonical_video_id)
            if source is None or source.source_path.suffix.lower() in AUDIO_SUFFIXES:
                return source
            needs_fast_start = self._media_processor.needs_browser_playback_optimization(source.source_path)
            needs_transcode = self._media_processor.needs_browser_playback_transcode(source.source_path)
            if not needs_fast_start and not needs_transcode:
                return source

            preview_path = self._materialize_browser_preview(canonical_video_id)
            # Always re-check a cached derivative: it may predate codec support
            # (an AV1 preview written by an older release) even when the current
            # source only needs a faststart container fix.
            if preview_path is not None and self._media_processor.needs_browser_playback_transcode(preview_path):
                self._delete_browser_previews_locked(canonical_video_id)
                preview_path = None
            if preview_path is None:
                try:
                    preview_path = self._create_browser_preview_locked(canonical_video_id, source.source_path)
                except LookupError:
                    # The video was deleted while its preview was being built;
                    # the commit already removed the orphaned blob.
                    return None
            return VideoSourceDTO(
                series_id=source.series_id,
                video_id=source.video_id,
                title=source.title,
                source_name=preview_path.name,
                source_type=source.source_type,
                source_path=preview_path,
                output_dir=source.output_dir,
                processed=source.processed,
                duration_seconds=source.duration_seconds,
                source_url=source.source_url,
            )

    def materialize_artifact(self, *, video_id: str, kind: str, filename: str) -> Path | None:
        if Path(filename).name != filename:
            return None
        with self._sessions() as session:
            row = session.execute(text("""SELECT a.blob_key,a.sha256,a.byte_size,a.media_type FROM artifacts a
                JOIN videos v ON v.id=a.video_id JOIN series s ON s.id=v.series_id
                WHERE a.video_id=:video AND a.kind=:kind AND s.workspace_id=:workspace AND a.blob_key LIKE :suffix
                ORDER BY a.created_at DESC LIMIT 1"""), {"video": video_id, "kind": kind, "workspace": self._workspace_id, "suffix": f"%/{filename}"}).mappings().first()
        if row is None:
            return None
        try:
            return self._blobs.materialize(
                BlobReference(row["blob_key"], row["sha256"], row["byte_size"], row["media_type"]),
                task_dir=self._cache_root / "artifacts" / video_id / kind,
                filename=filename,
            )
        except BlobStoreError:
            return None

    def list_artifacts(self, *, video_id: str, kind: str) -> list[Path]:
        with self._sessions() as session:
            rows = session.execute(text("""SELECT a.blob_key,a.sha256,a.byte_size,a.media_type FROM artifacts a
                JOIN videos v ON v.id=a.video_id JOIN series s ON s.id=v.series_id
                WHERE a.video_id=:video AND a.kind=:kind AND s.workspace_id=:workspace ORDER BY a.blob_key"""), {"video": video_id, "kind": kind, "workspace": self._workspace_id}).mappings().all()
        return [self._blobs.materialize(BlobReference(row["blob_key"], row["sha256"], row["byte_size"], row["media_type"]), task_dir=self._cache_root / "artifacts" / video_id / kind, filename=Path(row["blob_key"]).name) for row in rows]

    def materialize_artifacts(self, *, video_id: str, kind: str, filenames: list[str]) -> dict[str, Path | None]:
        """一次查询物化多个制品文件；口径与 `materialize_artifact` 一致。

        仅接受不含路径分隔符的文件名；同一文件名存在多个版本时取最新创建
        的一条。未请求的文件只出现在元数据行里、不做文件物化；缺失、非法
        文件名与 blob 校验失败都返回 `None`。
        """
        requested: list[str] = []
        for filename in filenames:
            if Path(filename).name == filename and filename not in requested:
                requested.append(filename)
        if not requested:
            return {}
        with self._sessions() as session:
            rows = session.execute(text("""SELECT a.blob_key,a.sha256,a.byte_size,a.media_type FROM artifacts a
                JOIN videos v ON v.id=a.video_id JOIN series s ON s.id=v.series_id
                WHERE a.video_id=:video AND a.kind=:kind AND s.workspace_id=:workspace
                ORDER BY a.created_at DESC"""), {"video": video_id, "kind": kind, "workspace": self._workspace_id}).mappings().all()
        newest: dict[str, Any] = {}
        for row in rows:
            newest.setdefault(Path(row["blob_key"]).name, row)
        resolved: dict[str, Path | None] = {}
        for filename in requested:
            row = newest.get(filename)
            if row is None:
                resolved[filename] = None
                continue
            try:
                resolved[filename] = self._blobs.materialize(
                    BlobReference(row["blob_key"], row["sha256"], row["byte_size"], row["media_type"]),
                    task_dir=self._cache_root / "artifacts" / video_id / kind,
                    filename=filename,
                )
            except BlobStoreError:
                resolved[filename] = None
        return resolved

    def save_generated_artifact(self, *, video_id: str, kind: str, source_path: Path, media_type: str, content_version: int | None = None, session=None) -> str:
        """Commit an independent generated asset before its processing directory is removed."""
        if session is None:
            with self._sessions.begin() as transaction:
                return self.save_generated_artifact(video_id=video_id, kind=kind, source_path=source_path,
                    media_type=media_type, content_version=content_version, session=transaction)
        if not source_path.is_file():
            raise ValueError('Generated asset file does not exist.')
        row = session.execute(text("""SELECT v.content_version FROM videos v JOIN series s ON s.id=v.series_id
            WHERE v.id=:video AND s.workspace_id=:workspace AND v.deleted_at IS NULL AND s.deleted_at IS NULL"""),
            {'video': video_id, 'workspace': self._workspace_id}).first()
        if row is None:
            raise LookupError('Video does not exist.')
        with source_path.open('rb') as stream:
            staged = self._blobs.put_staging(job_id=f'artifact{video_id}', source=stream, content_type=media_type)
        # put_staging 在流式写入时已计算整份内容的 SHA-256，对象键直接复用，避免再次整读源文件。
        reference = self._blobs.commit(staged, object_key=f'artifacts/{video_id}/{kind}/{staged.sha256}/{source_path.name}')
        require_execution_lease(session, self._workspace_id)
        existing = session.execute(text('SELECT id FROM artifacts WHERE blob_key=:key'), {'key': reference.key}).scalar()
        if existing is None:
            session.add(Artifact(id=new_ulid(), workspace_id=self._workspace_id, video_id=video_id,
                content_version=row.content_version if content_version is None else content_version,
                kind=kind, blob_key=reference.key, sha256=reference.sha256,
                byte_size=reference.byte_size, media_type=reference.content_type))
        return reference.key

    def get_saved_visual_context(self, series_id: str, video_id: str):
        from backend.video_summary.library.models import VideoAiNoteVisualContextDTO, VideoVisualInputFrameDTO
        if self.get_video_title(series_id, video_id) is None:
            return VideoAiNoteVisualContextDTO(frames=[])
        frames = [VideoVisualInputFrameDTO(chapter_id='saved-frame', timestamp_seconds=float(path.stem),
                  image_filename=path.name, image_path=path)
                  for path in self.list_artifacts(video_id=video_id, kind='note_frame')]
        return VideoAiNoteVisualContextDTO(frames=frames)

    def get_saved_visual_paths(self, series_id: str, video_id: str):
        if self.get_video_title(series_id, video_id) is None:
            raise LookupError('Video does not exist.')
        return self.list_artifacts(video_id=video_id, kind='visual_frame') or self.list_artifacts(video_id=video_id, kind='note_frame')

    def save_binary_artifact(self, *, video_id: str, kind: str, source_path: Path, content_version: int | None = None) -> None:
        if not source_path.is_file() or source_path.suffix.lower() != ".jpg":
            raise ValueError("Only existing JPEG artifact files can be committed.")
        with self._sessions() as session:
            row = session.execute(text("""SELECT v.content_version,v.series_id FROM videos v JOIN series s ON s.id=v.series_id
                WHERE v.id=:video AND s.workspace_id=:workspace AND v.deleted_at IS NULL AND s.deleted_at IS NULL"""), {"video": video_id, "workspace": self._workspace_id}).mappings().first()
        if row is None:
            raise LookupError("Video does not exist.")
        version = row["content_version"] if content_version is None else content_version
        with source_path.open("rb") as stream:
            staged = self._blobs.put_staging(job_id=f"artifact{video_id}", source=stream, content_type="image/jpeg")
        reference = self._blobs.commit(staged, object_key=f"artifacts/{video_id}/{kind}/{new_ulid()}/{source_path.name}")
        with self._sessions.begin() as session:
            require_execution_lease(session, self._workspace_id)
            existing = session.execute(text("SELECT id FROM artifacts WHERE video_id=:video AND kind=:kind AND blob_key=:key"), {"video": video_id, "kind": kind, "key": reference.key}).scalar()
            if existing is None:
                session.execute(text("INSERT INTO artifacts (id,workspace_id,video_id,content_version,kind,blob_key,sha256,byte_size,media_type,created_at,updated_at) VALUES (:id,:workspace,:video,:version,:kind,:key,:sha,:size,:type,NOW(),NOW())"), {"id": new_ulid(), "workspace": self._workspace_id, "video": video_id, "version": version, "kind": kind, "key": reference.key, "sha": reference.sha256, "size": reference.byte_size, "type": reference.content_type})

    def save_binary_artifacts(self, *, video_id: str, kind: str, source_paths: list[Path], content_version: int | None = None) -> None:
        """批量提交同类 JPEG 产物：一次内容版本读取、一次插入事务。

        对象键包含新 ULID，键不可能重复，逐文件的存在性 SELECT 一并省去。
        """
        for source_path in source_paths:
            if not source_path.is_file() or source_path.suffix.lower() != ".jpg":
                raise ValueError("Only existing JPEG artifact files can be committed.")
        if not source_paths:
            return
        with self._sessions() as session:
            row = session.execute(text("""SELECT v.content_version FROM videos v JOIN series s ON s.id=v.series_id
                WHERE v.id=:video AND s.workspace_id=:workspace AND v.deleted_at IS NULL AND s.deleted_at IS NULL"""), {"video": video_id, "workspace": self._workspace_id}).mappings().first()
        if row is None:
            raise LookupError("Video does not exist.")
        version = row["content_version"] if content_version is None else content_version
        references = []
        for source_path in source_paths:
            with source_path.open("rb") as stream:
                staged = self._blobs.put_staging(job_id=f"artifact{video_id}", source=stream, content_type="image/jpeg")
            references.append(self._blobs.commit(staged, object_key=f"artifacts/{video_id}/{kind}/{new_ulid()}/{source_path.name}"))
        with self._sessions.begin() as session:
            require_execution_lease(session, self._workspace_id)
            session.execute(text("INSERT INTO artifacts (id,workspace_id,video_id,content_version,kind,blob_key,sha256,byte_size,media_type,created_at,updated_at) VALUES (:id,:workspace,:video,:version,:kind,:key,:sha,:size,:type,NOW(),NOW())"), [
                {"id": new_ulid(), "workspace": self._workspace_id, "video": video_id, "version": version, "kind": kind, "key": reference.key, "sha": reference.sha256, "size": reference.byte_size, "type": reference.content_type}
                for reference in references
            ])

    def save_generated_artifacts(self, *, video_id: str, kind: str, source_paths: list[Path], media_type: str, content_version: int | None = None, session=None) -> list[str]:
        """批量提交内容寻址的生成产物：同键仅保留一行，插入合并为一次事务。"""
        # 空批次与非法本地路径在触库前结束，不获取连接、不开启事务。
        for source_path in source_paths:
            if not source_path.is_file():
                raise ValueError('Generated asset file does not exist.')
        if not source_paths:
            return []
        if session is None:
            with self._sessions.begin() as transaction:
                return self.save_generated_artifacts(video_id=video_id, kind=kind, source_paths=source_paths,
                    media_type=media_type, content_version=content_version, session=transaction)
        row = session.execute(text("""SELECT v.content_version FROM videos v JOIN series s ON s.id=v.series_id
            WHERE v.id=:video AND s.workspace_id=:workspace AND v.deleted_at IS NULL AND s.deleted_at IS NULL"""), {'video': video_id, 'workspace': self._workspace_id}).mappings().first()
        if row is None:
            raise LookupError('Video does not exist.')
        version = row["content_version"] if content_version is None else content_version
        references: dict[str, Any] = {}
        for source_path in source_paths:
            with source_path.open('rb') as stream:
                staged = self._blobs.put_staging(job_id=f'artifact{video_id}', source=stream, content_type=media_type)
            reference = self._blobs.commit(staged, object_key=f'artifacts/{video_id}/{kind}/{staged.sha256}/{source_path.name}')
            references.setdefault(reference.key, reference)
        require_execution_lease(session, self._workspace_id)
        existing = set(session.execute(text('SELECT blob_key FROM artifacts WHERE blob_key IN :keys').bindparams(bindparam('keys', expanding=True)), {'keys': tuple(references)}).scalars())
        rows = [
            {"id": new_ulid(), "workspace": self._workspace_id, "video": video_id, "version": version, "kind": kind, "key": key, "sha": reference.sha256, "size": reference.byte_size, "type": reference.content_type}
            for key, reference in references.items() if key not in existing
        ]
        if rows:
            session.execute(text("INSERT INTO artifacts (id,workspace_id,video_id,content_version,kind,blob_key,sha256,byte_size,media_type,created_at,updated_at) VALUES (:id,:workspace,:video,:version,:kind,:key,:sha,:size,:type,NOW(),NOW())"), rows)
        return list(references)

    def clear_generated_artifacts(self, video_id: str) -> None:
        with self._sessions.begin() as session:
            require_execution_lease(session, self._workspace_id)
            rows = session.execute(text("""SELECT a.blob_key,a.sha256,a.byte_size,a.media_type FROM artifacts a
                JOIN videos v ON v.id=a.video_id JOIN series s ON s.id=v.series_id
                WHERE a.video_id=:video AND s.workspace_id=:workspace AND a.kind IN ('screenshot','note_frame')"""), {"video": video_id, "workspace": self._workspace_id}).mappings().all()
            session.execute(text("""DELETE a FROM artifacts a JOIN videos v ON v.id=a.video_id JOIN series s ON s.id=v.series_id
                WHERE a.video_id=:video AND s.workspace_id=:workspace AND a.kind IN ('screenshot','note_frame')"""), {"video": video_id, "workspace": self._workspace_id})
        for row in rows:
            self._blobs.delete(BlobReference(row["blob_key"], row["sha256"], row["byte_size"], row["media_type"]))

    def _summary_row(self, session: Session, *, series_id: str, video_id: str) -> Any:
        """Read the summary row and content version without touching transcript segments."""
        return session.execute(text("""SELECT su.title, su.payload,v.content_version FROM summaries su JOIN videos v ON v.id=su.video_id
            JOIN series s ON s.id=v.series_id WHERE su.video_id=:video AND v.series_id=:series AND s.workspace_id=:workspace AND v.deleted_at IS NULL"""), {"video": video_id, "series": series_id, "workspace": self._workspace_id}).mappings().first()

    def has_video_summary(self, series_id: str, video_id: str) -> bool:
        """Check summary existence without loading chapters, transcript or payload."""
        with self._sessions() as session:
            return session.execute(
                text("""SELECT 1 FROM summaries su JOIN videos v ON v.id=su.video_id
                    JOIN series s ON s.id=v.series_id
                    WHERE su.video_id=:video AND v.series_id=:series
                    AND s.workspace_id=:workspace AND v.deleted_at IS NULL LIMIT 1"""),
                {"video": video_id, "series": series_id, "workspace": self._workspace_id},
            ).scalar() is not None

    def has_video_transcript(self, series_id: str, video_id: str) -> bool:
        """Check transcript existence without loading the segment rows."""
        with self._sessions() as session:
            return session.execute(
                text("""SELECT 1 FROM transcripts t JOIN videos v ON v.id=t.video_id
                    JOIN series s ON s.id=v.series_id
                    WHERE t.video_id=:video AND v.series_id=:series
                    AND s.workspace_id=:workspace AND v.deleted_at IS NULL LIMIT 1"""),
                {"video": video_id, "series": series_id, "workspace": self._workspace_id},
            ).scalar() is not None

    def get_series_artifact_presence(self, series_id: str) -> dict[str, dict[str, bool]]:
        """Batch probe the artifact flags behind export availability, one SELECT per series.

        每个可见视频固定回传总结/知识卡/思维导图/转写头/转写分片五个存在性标记，
        与 `get_video_workspace_tools` 的 EXISTS 探针以及 `has_video_transcript`
        同源，供系列导出可用性一次性判断，避免逐视频查询。
        """
        with self._sessions() as session:
            rows = session.execute(text("""SELECT v.id AS video_id,
                EXISTS(SELECT 1 FROM summaries su WHERE su.video_id=v.id) AS has_summary,
                EXISTS(SELECT 1 FROM knowledge_cards kc WHERE kc.video_id=v.id) AS has_cards,
                EXISTS(SELECT 1 FROM mindmaps mm WHERE mm.video_id=v.id) AS has_mindmap,
                EXISTS(SELECT 1 FROM transcripts t WHERE t.video_id=v.id) AS has_transcript,
                EXISTS(SELECT 1 FROM transcript_segments g WHERE g.video_id=v.id) AS has_transcript_segments
                FROM series s JOIN videos v ON v.series_id=s.id AND v.deleted_at IS NULL
                WHERE s.id=:series AND s.workspace_id=:workspace AND s.deleted_at IS NULL
                ORDER BY v.created_at"""),
                {"series": series_id, "workspace": self._workspace_id}).mappings().all()
        return {
            row["video_id"]: {
                "has_summary": bool(row["has_summary"]),
                "has_cards": bool(row["has_cards"]),
                "has_mindmap": bool(row["has_mindmap"]),
                "has_transcript": bool(row["has_transcript"]),
                "has_transcript_segments": bool(row["has_transcript_segments"]),
            }
            for row in rows
        }

    def get_series_video_knowledge_cards(
        self,
        series_id: str,
        video_ids: list[str] | None = None,
    ) -> dict[str, VideoKnowledgeCardsDTO]:
        """Batch-read every visible video's knowledge cards in one SELECT.

        `video_ids` 为 `None` 时覆盖全部可见视频；传入列表时只限定这些视频。
        每个可见视频都返回一份 DTO（没有卡片时 `cards` 为空列表），与逐视频
        `get_video_knowledge_cards` 逐字段一致；系列不存在、没有可见视频或
        `video_ids` 为空列表时返回空映射。
        """
        if video_ids is not None and not video_ids:
            return {}
        restriction = "" if video_ids is None else " AND v.id IN :video_ids"
        params: dict[str, object] = {"series": series_id, "workspace": self._workspace_id}
        if video_ids is not None:
            params["video_ids"] = list(video_ids)
        statement = text(f"""SELECT v.id AS video_id,v.title,kc.id AS card_id,kc.title AS card_title,kc.kind,kc.summary,kc.details,kc.tags,kc.keywords,kc.related_card_ids
            FROM series s JOIN videos v ON v.series_id=s.id AND v.deleted_at IS NULL
            LEFT JOIN knowledge_cards kc ON kc.video_id=v.id
            WHERE s.id=:series AND s.workspace_id=:workspace AND s.deleted_at IS NULL{restriction}
            ORDER BY v.created_at,kc.ordinal""")
        if video_ids is not None:
            statement = statement.bindparams(bindparam("video_ids", expanding=True))
        with self._sessions() as session:
            rows = session.execute(statement, params).mappings().all()
        cards_by_video: dict[str, list[KnowledgeCardDTO]] = {}
        titles: dict[str, str] = {}
        for row in rows:
            titles.setdefault(row["video_id"], row["title"])
            bucket = cards_by_video.setdefault(row["video_id"], [])
            if row["card_id"] is not None:
                bucket.append(KnowledgeCardDTO(id=row["card_id"], title=row["card_title"], kind=row["kind"], summary=row["summary"], details=row["details"], tags=_json_list(row["tags"]), keywords=_json_list(row["keywords"]), related_card_ids=_json_list(row["related_card_ids"])))
        return {
            video_id: VideoKnowledgeCardsDTO(series_id=series_id, video_id=video_id, title=title, cards=cards_by_video[video_id])
            for video_id, title in titles.items()
        }

    def get_series_video_mindmaps(
        self,
        series_id: str,
        video_ids: list[str] | None = None,
    ) -> dict[str, VideoMindmapDTO | None]:
        """Batch-read every visible video's mindmap in one SELECT.

        `video_ids` 为 `None` 时覆盖全部可见视频；传入列表时只限定这些视频。
        没有思维导图的视频映射值为 `None`，与 `get_video_mindmap` 的缺失语义
        一致；系列不存在、没有可见视频或 `video_ids` 为空列表时返回空映射。
        """
        if video_ids is not None and not video_ids:
            return {}
        restriction = "" if video_ids is None else " AND v.id IN :video_ids"
        params: dict[str, object] = {"series": series_id, "workspace": self._workspace_id}
        if video_ids is not None:
            params["video_ids"] = list(video_ids)
        statement = text(f"""SELECT v.id AS video_id,v.title,m.payload
            FROM series s JOIN videos v ON v.series_id=s.id AND v.deleted_at IS NULL
            LEFT JOIN mindmaps m ON m.video_id=v.id
            WHERE s.id=:series AND s.workspace_id=:workspace AND s.deleted_at IS NULL{restriction}
            ORDER BY v.created_at""")
        if video_ids is not None:
            statement = statement.bindparams(bindparam("video_ids", expanding=True))
        with self._sessions() as session:
            rows = session.execute(statement, params).mappings().all()
        return {
            row["video_id"]: (
                None if row["payload"] is None
                else VideoMindmapDTO(series_id=series_id, video_id=row["video_id"], title=row["title"], mindmap=_json_object(row["payload"]))
            )
            for row in rows
        }

    def get_series_video_source_presence(
        self,
        series_id: str,
        video_ids: list[str] | None = None,
    ) -> dict[str, bool]:
        """Batch-check the local source media of a series' videos in one SELECT.

        判断口径与逐视频 `get_video_source(...) is not None` 一致：外部媒体
        路径必须是存在的绝对文件；没有外部路径时，已提交 blob 必须能通过
        `read_path` 校验（不存在或校验不符即不可用）。`video_ids` 为
        `None` 时覆盖全部可见视频；传入列表时只查询/遍历这些视频（blob
        校验是整文件读取，调用方只应传入真正要检查的视频）；显式空列表
        返回空映射。每行顺带观察视频版本，供任务 claim 的输入版本跟踪。
        """
        if video_ids is not None and not video_ids:
            return {}
        restriction = "" if video_ids is None else " AND v.id IN :video_ids"
        params: dict[str, object] = {"series": series_id, "workspace": self._workspace_id}
        if video_ids is not None:
            params["video_ids"] = list(video_ids)
        statement = text(f"""SELECT v.id AS video_id,v.content_version,m.blob_key,m.sha256,m.byte_size,m.media_type,e.source_path AS external_path
            FROM series s JOIN videos v ON v.series_id=s.id AND v.deleted_at IS NULL
            LEFT JOIN media_objects m ON m.video_id=v.id AND m.state='ready'
            LEFT JOIN external_media_references e ON e.video_id=v.id
            WHERE s.id=:series AND s.workspace_id=:workspace AND s.deleted_at IS NULL{restriction}
            ORDER BY v.created_at""")
        if video_ids is not None:
            statement = statement.bindparams(bindparam("video_ids", expanding=True))
        with self._sessions() as session:
            rows = session.execute(statement, params).mappings().all()
        presence: dict[str, bool] = {}
        for row in rows:
            video_id = row["video_id"]
            observe_video_version(video_id, row["content_version"])
            presence[video_id] = self._source_media_available(
                series_id=series_id,
                video_id=video_id,
                external_path=row["external_path"],
                blob_key=row["blob_key"],
                sha256=row["sha256"],
                byte_size=row["byte_size"],
                media_type=row["media_type"],
            )
        return presence

    def _source_media_available(
        self,
        *,
        series_id: str,
        video_id: str,
        external_path: str | None,
        blob_key: str | None,
        sha256: str | None,
        byte_size: int | None,
        media_type: str | None,
    ) -> bool:
        """与 `get_video_source` 返回非 None 同口径的源媒体可用性判断。"""
        if external_path is not None:
            path = Path(external_path)
            return path.is_absolute() and path.is_file()
        if blob_key is None:
            return False
        try:
            self._blobs.read_path(BlobReference(blob_key, sha256, byte_size, media_type))
        except BlobStoreError:
            LOGGER.exception(
                "failed to read video source",
                extra={"series_id": series_id, "video_id": video_id, "blob_key": blob_key},
            )
            return False
        return True

    def has_processed_video(self, series_id: str) -> bool:
        """Check whether any published series video has a summary, without loading cards."""
        with self._sessions() as session:
            return session.execute(
                text("""SELECT 1 FROM summaries su JOIN videos v ON v.id=su.video_id
                    JOIN series s ON s.id=v.series_id
                    WHERE s.id=:series AND s.workspace_id=:workspace
                    AND s.deleted_at IS NULL AND s.import_published=1
                    AND v.deleted_at IS NULL LIMIT 1"""),
                {"series": series_id, "workspace": self._workspace_id},
            ).scalar() is not None

    def get_video_summary_context(self, series_id: str, video_id: str) -> VideoSummaryDTO | None:
        """Read the summary payload for payload-only consumers without chapter transcripts."""
        with self._sessions() as session:
            row = self._summary_row(session, series_id=series_id, video_id=video_id)
        if row is None:
            return None
        observe_video_version(video_id, row["content_version"])
        return VideoSummaryDTO(
            series_id=series_id,
            video_id=video_id,
            title=row["title"],
            summary=_json_object(row["payload"]),
        )

    def get_video_summary(self, series_id: str, video_id: str) -> VideoSummaryDTO | None:
        """Read the summary payload once plus its ordered segments in one round trip.

        UNION ALL 让总结行只取 payload、分片行只取时间与文本：省一次数据库往返的
        同时，payload 不会随分片数量逐行重复物化。分片分支同样要求总结存在
        （`summaries.video_id` 是主键，不会复制分片），总结尚未生成时不会先把
        分片读出来再返回 None。
        """
        with self._sessions() as session:
            rows = session.execute(text("""SELECT su.video_id AS summary_video_id,su.title AS summary_title,su.payload,v.content_version,
                CAST(NULL AS SIGNED) AS ordinal,CAST(NULL AS SIGNED) AS start_ms,CAST(NULL AS SIGNED) AS end_ms,CAST(NULL AS CHAR) AS text
                FROM summaries su JOIN videos v ON v.id=su.video_id
                JOIN series s ON s.id=v.series_id
                WHERE su.video_id=:video AND v.series_id=:series AND s.workspace_id=:workspace AND v.deleted_at IS NULL
                UNION ALL
                SELECT NULL,NULL,NULL,v.content_version,g.ordinal,g.start_ms,g.end_ms,g.text
                FROM transcript_segments g JOIN summaries sx ON sx.video_id=g.video_id
                JOIN videos v ON v.id=g.video_id
                JOIN series s ON s.id=v.series_id
                WHERE g.video_id=:video AND v.series_id=:series AND s.workspace_id=:workspace AND v.deleted_at IS NULL
                ORDER BY ordinal"""),
                {"video": video_id, "series": series_id, "workspace": self._workspace_id}).mappings().all()
        header = next((row for row in rows if row["summary_video_id"] is not None), None)
        if header is None:
            return None
        observe_video_version(video_id, header["content_version"])
        transcript_segments = [
            {
                "start_seconds": row["start_ms"] / 1000,
                "end_seconds": row["end_ms"] / 1000,
                "text": row["text"],
            }
            for row in rows if row["summary_video_id"] is None
        ]
        return VideoSummaryDTO(
            series_id=series_id,
            video_id=video_id,
            title=header["summary_title"],
            summary=_attach_chapter_image_urls(
                _attach_chapter_transcript(_json_object(header["payload"]), transcript_segments),
                series_id=series_id,
                video_id=video_id,
            ),
        )

    def get_video_chapter_titles(self, series_id: str, video_id: str) -> list[str]:
        """Read chapter titles from the summary payload without loading transcript segments."""
        with self._sessions() as session:
            row = session.execute(text("""SELECT v.content_version,su.payload FROM summaries su JOIN videos v ON v.id=su.video_id
                JOIN series s ON s.id=v.series_id WHERE su.video_id=:video AND v.series_id=:series AND s.workspace_id=:workspace AND v.deleted_at IS NULL"""), {"video": video_id, "series": series_id, "workspace": self._workspace_id}).mappings().first()
        if row is None:
            return []
        observe_video_version(video_id, row["content_version"])
        return _chapter_titles_from_payload(row["payload"])

    def get_video_transcript(self, series_id: str, video_id: str) -> VideoTranscriptDTO | None:
        """Read the transcript header and its segments with the ownership check folded into one SELECT."""
        with self._sessions() as session:
            rows = session.execute(text("""SELECT v.title,t.content_version,t.duration_ms,g.start_ms,g.end_ms,g.text
                FROM transcripts t JOIN videos v ON v.id=t.video_id
                JOIN series s ON s.id=v.series_id
                LEFT JOIN transcript_segments g ON g.video_id=t.video_id
                WHERE t.video_id=:video AND v.series_id=:series AND s.workspace_id=:workspace AND v.deleted_at IS NULL
                ORDER BY g.ordinal"""), {"video": video_id, "series": series_id, "workspace": self._workspace_id}).mappings().all()
        if not rows:
            return None
        header = rows[0]
        observe_video_version(video_id, header["content_version"])
        return VideoTranscriptDTO(series_id=series_id, video_id=video_id, title=header["title"], duration_seconds=(header["duration_ms"] / 1000 if header["duration_ms"] is not None else None), segments=[TranscriptSegmentDTO(start_seconds=row["start_ms"] / 1000, end_seconds=row["end_ms"] / 1000, text=row["text"]) for row in rows if row["start_ms"] is not None])

    def get_video_chapter_cards(self, series_id: str, video_id: str) -> VideoChapterCardsDTO | None:
        """Read chapter cards without loading the transcript, which cards never use."""
        with self._sessions() as session:
            row = self._summary_row(session, series_id=series_id, video_id=video_id)
        if row is None:
            return None
        observe_video_version(video_id, row["content_version"])
        cards: list[ChapterCardDTO] = []
        for item in _chapters_from_summary(_json_object(row["payload"])):
            payload = item["payload"]
            cards.append(ChapterCardDTO(id=str(payload.get("id") or new_ulid()), title=item["title"], summary=item["body"], key_points=[str(value) for value in payload.get("key_points", []) if isinstance(value, str)], start_seconds=(item["start_ms"] / 1000 if item["start_ms"] is not None else None), end_seconds=(item["end_ms"] / 1000 if item["end_ms"] is not None else None), kind=str(payload.get("kind") or "chapter")))
        return VideoChapterCardsDTO(series_id=series_id, video_id=video_id, title=row["title"], cards=cards)

    def get_video_ai_summary(self, series_id: str, video_id: str) -> VideoAiSummaryDTO | None:
        with self._sessions() as session:
            row = session.execute(text("""SELECT a.title,a.content,a.citations,a.created_at,a.updated_at FROM ai_summaries a JOIN videos v ON v.id=a.video_id
                JOIN series s ON s.id=v.series_id WHERE a.video_id=:video AND v.series_id=:series AND s.workspace_id=:workspace AND a.status='ready'"""), {"video": video_id, "series": series_id, "workspace": self._workspace_id}).mappings().first()
        if row is None:
            return None
        citations = _json_list_of_objects(row["citations"])
        return VideoAiSummaryDTO(series_id=series_id, video_id=video_id, title=row["title"], content=row["content"], created_at=row["created_at"].isoformat(), updated_at=row["updated_at"].isoformat(), citations=[CitationReference.model_validate(item) for item in citations])

    def get_video_ai_summary_visual_evidence(self, series_id: str, video_id: str) -> VideoAiSummaryVisualEvidenceDTO | None:
        """Read visual evidence with the ownership check folded into one query."""
        with self._sessions() as session:
            rows = session.execute(text("""SELECT e.id,e.timestamp_ms,e.text FROM videos v JOIN series s ON s.id=v.series_id
                LEFT JOIN ai_summary_visual_evidence e ON e.video_id=v.id
                WHERE v.id=:video AND s.id=:series AND s.workspace_id=:workspace
                AND v.deleted_at IS NULL AND s.deleted_at IS NULL ORDER BY e.ordinal"""),
                {"video": video_id, "series": series_id, "workspace": self._workspace_id}).mappings().all()
        if not rows:
            return None
        return VideoAiSummaryVisualEvidenceDTO(series_id=series_id, video_id=video_id, frames=[AiSummaryVisualEvidenceDTO(timestamp_seconds=row["timestamp_ms"] / 1000, text=row["text"]) for row in rows if row["id"] is not None])

    def get_video_visual_evidence(self, series_id: str, video_id: str):
        # Visual evidence is represented by SQL AI-summary evidence and Blob
        # artifacts. The legacy separate JSON payload has no SQL-only consumer.
        return None

    def save_video_ai_summary(self, series_id: str, video_id: str, *, title: str, content: str, citations=None) -> VideoAiSummaryDTO | None:
        if self.get_video_title(series_id, video_id) is None:
            return None
        with self._sessions.begin() as session:
            require_execution_lease(session, self._workspace_id)
            session.execute(text("""INSERT INTO ai_summaries (video_id,title,content,citations,status,created_at,updated_at)
                VALUES (:video,:title,:content,CAST(:citations AS JSON),'ready',NOW(),NOW())
                ON DUPLICATE KEY UPDATE title=VALUES(title),content=VALUES(content),citations=VALUES(citations),status='ready',updated_at=NOW()"""), {"video": video_id, "title": title.strip(), "content": content.strip(), "citations": json.dumps([item.model_dump(mode="json") for item in citations] if citations else [])})
            self._enqueue_index_change(session, series_id=series_id, video_id=video_id)
        return self.get_video_ai_summary(series_id, video_id)

    def update_video_ai_summary(self, series_id: str, video_id: str, *, title: str, content: str) -> VideoAiSummaryDTO | None:
        if self.get_video_ai_summary(series_id, video_id) is None:
            return None
        return self.save_video_ai_summary(series_id, video_id, title=title, content=content)

    def save_video_ai_summary_visual_evidence(self, series_id: str, video_id: str, *, frames: list[AiSummaryVisualEvidenceDTO]) -> None:
        if self.get_video_title(series_id, video_id) is None:
            raise ValueError("Video does not exist.")
        with self._sessions.begin() as session:
            require_execution_lease(session, self._workspace_id)
            session.execute(text("DELETE FROM ai_summary_visual_evidence WHERE video_id=:video"), {"video": video_id})
            if frames:
                # 一次 executemany 写入全部截图证据，避免每帧一次数据库往返。
                session.execute(
                    text("INSERT INTO ai_summary_visual_evidence (id,video_id,ordinal,timestamp_ms,text) VALUES (:id,:video,:ordinal,:timestamp,:text)"),
                    [
                        {"id": new_ulid(), "video": video_id, "ordinal": ordinal,
                         "timestamp": round(frame.timestamp_seconds * 1000), "text": frame.text}
                        for ordinal, frame in enumerate(frames)
                    ],
                )
            self._enqueue_index_change(session, series_id=series_id, video_id=video_id)

    def save_video_mindmap(self, series_id: str, video_id: str, *, mindmap: dict[str, Any]) -> None:
        with self._sessions.begin() as session:
            # 标题与内容版本一次读取，替代保存前的存在性检查、重复标题查询与单独版本查询。
            row = session.execute(text("""SELECT v.title,v.content_version FROM videos v JOIN series s ON s.id=v.series_id
                WHERE v.id=:video AND s.id=:series AND s.workspace_id=:workspace
                AND v.deleted_at IS NULL AND s.deleted_at IS NULL"""),
                {"video": video_id, "series": series_id, "workspace": self._workspace_id}).first()
            if row is None:
                raise ValueError("Video does not exist.")
            require_execution_lease(session, self._workspace_id)
            session.execute(text("""INSERT INTO mindmaps (id,video_id,content_version,title,payload,row_version,created_at,updated_at)
                VALUES (:id,:video,:version,:title,CAST(:payload AS JSON),1,NOW(),NOW())
                ON DUPLICATE KEY UPDATE content_version=VALUES(content_version),title=VALUES(title),payload=VALUES(payload),row_version=row_version+1,updated_at=NOW()"""), {"id": new_ulid(), "video": video_id, "version": row[1], "title": row[0], "payload": json.dumps(mindmap, ensure_ascii=False)})

    def save_video_study_plan(self, series_id: str, video_id: str, *, plan: dict[str, Any]) -> None:
        with self._sessions.begin() as session:
            # 标题与内容版本一次读取，替代保存前的存在性检查与单独版本查询。
            row = session.execute(text("""SELECT v.title,v.content_version FROM videos v JOIN series s ON s.id=v.series_id
                WHERE v.id=:video AND s.id=:series AND s.workspace_id=:workspace
                AND v.deleted_at IS NULL AND s.deleted_at IS NULL"""),
                {"video": video_id, "series": series_id, "workspace": self._workspace_id}).first()
            if row is None:
                raise ValueError("Video does not exist.")
            require_execution_lease(session, self._workspace_id)
            session.execute(text("""INSERT INTO study_plans (id,video_id,content_version,title,payload,created_at,updated_at)
                VALUES (:id,:video,:version,:title,CAST(:payload AS JSON),NOW(),NOW())
                ON DUPLICATE KEY UPDATE content_version=VALUES(content_version),title=VALUES(title),payload=VALUES(payload),updated_at=NOW()"""), {"id": new_ulid(), "video": video_id, "version": row[1], "title": row[0], "payload": json.dumps(plan, ensure_ascii=False)})

    def save_series_study_plan(self, series_id: str, *, plan: dict[str, Any]) -> None:
        with self._sessions.begin() as session:
            require_execution_lease(session, self._workspace_id)
            title = session.execute(text("SELECT title FROM series WHERE id=:series AND workspace_id=:workspace AND deleted_at IS NULL"), {"series": series_id, "workspace": self._workspace_id}).scalar()
            if title is None:
                raise LookupError("Series does not exist.")
            session.execute(text("""INSERT INTO study_plans (id,series_id,title,payload,created_at,updated_at)
                VALUES (:id,:series,:title,CAST(:payload AS JSON),NOW(),NOW())
                ON DUPLICATE KEY UPDATE title=VALUES(title),payload=VALUES(payload),updated_at=NOW()"""), {"id": new_ulid(), "series": series_id, "title": title, "payload": json.dumps(plan, ensure_ascii=False)})

    def set_study_plan_progress(self, series_id: str, video_id: str | None, *, plan_id: str | None, index: int,
                                completed_on: str | None) -> dict[str, Any] | None:
        """记录或取消某一天的完成日期。进度存在计划 JSON 里，重新生成计划时随之清空。"""
        with self._sessions.begin() as session:
            require_execution_lease(session, self._workspace_id)
            if video_id is not None:
                row = session.execute(text("""SELECT p.id,p.payload FROM study_plans p JOIN videos v ON v.id=p.video_id
                    JOIN series s ON s.id=v.series_id WHERE p.video_id=:video AND v.series_id=:series AND s.workspace_id=:workspace
                    AND v.deleted_at IS NULL FOR UPDATE"""), {"video": video_id, "series": series_id, "workspace": self._workspace_id}).mappings().first()
            else:
                row = session.execute(text("""SELECT p.id,p.payload FROM study_plans p JOIN series s ON s.id=p.series_id
                    WHERE p.series_id=:series AND s.workspace_id=:workspace AND s.deleted_at IS NULL FOR UPDATE"""),
                    {"series": series_id, "workspace": self._workspace_id}).mappings().first()
            if row is None:
                return None
            plan = _json_object(row["payload"])
            if plan.get("id") != plan_id:
                raise StudyPlanChangedError("学习计划已重新生成，请刷新后再标记。")
            if not any(item.get("index") == index for item in plan.get("sessions") or []):
                raise LookupError("Study plan has no such day.")
            progress = dict(plan.get("progress") or {})
            if completed_on:
                progress[str(index)] = completed_on
            else:
                progress.pop(str(index), None)
            plan["progress"] = progress
            session.execute(text("UPDATE study_plans SET payload=CAST(:payload AS JSON),updated_at=NOW() WHERE id=:id"),
                {"id": row["id"], "payload": json.dumps(plan, ensure_ascii=False)})
        return plan

    def get_video_study_plan(self, series_id: str, video_id: str) -> dict[str, Any] | None:
        with self._sessions() as session:
            row = session.execute(text("""SELECT p.payload FROM study_plans p JOIN videos v ON v.id=p.video_id
                JOIN series s ON s.id=v.series_id WHERE p.video_id=:video AND v.series_id=:series AND s.workspace_id=:workspace AND v.deleted_at IS NULL"""), {"video": video_id, "series": series_id, "workspace": self._workspace_id}).mappings().first()
        return None if row is None else _json_object(row["payload"])

    def get_series_study_plan(self, series_id: str) -> dict[str, Any] | None:
        with self._sessions() as session:
            row = session.execute(text("""SELECT p.payload FROM study_plans p JOIN series s ON s.id=p.series_id
                WHERE p.series_id=:series AND s.workspace_id=:workspace AND s.deleted_at IS NULL"""), {"series": series_id, "workspace": self._workspace_id}).mappings().first()
        return None if row is None else _json_object(row["payload"])

    def is_audio_only_media(self, series_id: str, video_id: str) -> bool:
        with self._sessions() as session:
            row = session.execute(text("""SELECT v.source_kind,m.blob_key,m.media_type,e.source_path FROM videos v
                JOIN series s ON s.id=v.series_id
                LEFT JOIN media_objects m ON m.video_id=v.id AND m.state='ready'
                LEFT JOIN external_media_references e ON e.video_id=v.id
                WHERE v.id=:video AND s.id=:series AND s.workspace_id=:workspace
                AND v.deleted_at IS NULL AND s.deleted_at IS NULL"""),
                {"video": video_id, "series": series_id, "workspace": self._workspace_id}).mappings().first()
        if row is None:
            return False
        if row["source_kind"] == "audio":
            return True
        media_type = str(row["media_type"] or "").lower()
        if media_type.startswith("audio/"):
            return True
        for candidate in (row["blob_key"], row["source_path"]):
            if candidate and Path(str(candidate)).suffix.lower() in AUDIO_SUFFIXES:
                return True
        return False

    def save_video_courseware(
        self,
        series_id: str,
        video_id: str,
        *,
        deck: dict[str, Any],
        slide_files: list[Path] | None = None,
    ) -> dict[str, Any]:
        title = self.get_video_title(series_id, video_id)
        if title is None:
            raise ValueError("Video does not exist.")
        new_blob_keys: set[str] = set()
        with self._sessions.begin() as session:
            require_execution_lease(session, self._workspace_id)
            old_artifacts = session.execute(text("""SELECT a.blob_key,a.sha256,a.byte_size,a.media_type FROM artifacts a
                JOIN videos v ON v.id=a.video_id JOIN series s ON s.id=v.series_id
                WHERE a.video_id=:video AND s.workspace_id=:workspace AND a.kind='courseware_slide'"""),
                {"video": video_id, "workspace": self._workspace_id}).mappings().all()
            session.execute(text("""DELETE a FROM artifacts a JOIN videos v ON v.id=a.video_id JOIN series s ON s.id=v.series_id
                WHERE a.video_id=:video AND s.workspace_id=:workspace AND a.kind='courseware_slide'"""),
                {"video": video_id, "workspace": self._workspace_id})
            version = session.execute(text("SELECT content_version FROM videos WHERE id=:video"), {"video": video_id}).scalar_one()
            slide_paths = list(slide_files or [])
            if slide_paths:
                # 整批幻灯片共享版本读取、存在性查询与一次插入，避免逐页重复事务开销。
                new_blob_keys.update(self.save_generated_artifacts(
                    video_id=video_id,
                    kind="courseware_slide",
                    source_paths=slide_paths,
                    media_type="image/webp",
                    content_version=version,
                    session=session,
                ))
            session.execute(text("""INSERT INTO courseware_decks (id,video_id,content_version,title,payload,created_at,updated_at)
                VALUES (:id,:video,:version,:title,CAST(:payload AS JSON),NOW(),NOW())
                ON DUPLICATE KEY UPDATE content_version=VALUES(content_version),title=VALUES(title),payload=VALUES(payload),updated_at=NOW()"""),
                {"id": new_ulid(), "video": video_id, "version": version, "title": title, "payload": json.dumps(deck, ensure_ascii=False)})
        for row in old_artifacts:
            # Content-addressed slide blobs share the exact same key on re-extraction; never delete active blobs.
            if row["blob_key"] in new_blob_keys:
                continue
            self._blobs.delete(BlobReference(row["blob_key"], row["sha256"], row["byte_size"], row["media_type"]))
        cached_dir = self._cache_root / "artifacts" / video_id / "courseware_slide"
        if cached_dir.exists():
            shutil.rmtree(cached_dir, ignore_errors=True)
        result = self.get_video_courseware(series_id, video_id)
        if result is None:
            raise RuntimeError("Saved courseware deck could not be reloaded.")
        return result

    def get_video_courseware(self, series_id: str, video_id: str) -> dict[str, Any] | None:
        with self._sessions() as session:
            row = session.execute(text("""SELECT c.title,c.payload,c.updated_at FROM courseware_decks c
                JOIN videos v ON v.id=c.video_id JOIN series s ON s.id=v.series_id
                WHERE c.video_id=:video AND v.series_id=:series AND s.workspace_id=:workspace AND v.deleted_at IS NULL"""),
                {"video": video_id, "series": series_id, "workspace": self._workspace_id}).mappings().first()
        if row is None:
            return None
        payload = _json_object(row["payload"])
        raw_slides = payload.get("slides") if isinstance(payload.get("slides"), list) else []
        slides: list[dict[str, Any]] = []
        for index, item in enumerate(raw_slides, start=1):
            if not isinstance(item, dict):
                continue
            filename = str(item.get("image_filename") or "")
            if not filename:
                continue
            slides.append({
                **item,
                "ordinal": int(item.get("ordinal") or index),
                "image_url": f"/api/videos/{quote(series_id, safe='')}/{quote(video_id, safe='')}/courseware/slides/{quote(filename, safe='')}",
            })
        can_regenerate = self.has_source_media(series_id, video_id) and not self.is_audio_only_media(series_id, video_id)
        return {
            "series_id": series_id,
            "video_id": video_id,
            "title": str(payload.get("title") or row["title"]),
            "duration_seconds": payload.get("duration_seconds"),
            "slide_count": len(slides),
            "slides": slides,
            "can_regenerate": can_regenerate,
            "updated_at": row["updated_at"].isoformat() if row["updated_at"] is not None else "",
        }

    def save_series_catalog(self, series_id: str, payload: dict[str, object]) -> None:
        with self._sessions.begin() as session:
            require_execution_lease(session, self._workspace_id)
            exists = session.execute(text("SELECT 1 FROM series WHERE id=:series AND workspace_id=:workspace AND deleted_at IS NULL"), {"series": series_id, "workspace": self._workspace_id}).scalar()
            if exists is None:
                raise LookupError("Series does not exist.")
            session.execute(text("""INSERT INTO series_catalogs (series_id,payload,created_at,updated_at) VALUES (:series,CAST(:payload AS JSON),NOW(),NOW())
                ON DUPLICATE KEY UPDATE payload=VALUES(payload),updated_at=NOW()"""), {"series": series_id, "payload": json.dumps(payload, ensure_ascii=False)})

    def save_series_mindmap(self, series_id: str, *, mindmap: dict[str, Any]) -> None:
        with self._sessions.begin() as session:
            require_execution_lease(session, self._workspace_id)
            title = session.execute(text("SELECT title FROM series WHERE id=:series AND workspace_id=:workspace AND deleted_at IS NULL"), {"series": series_id, "workspace": self._workspace_id}).scalar_one()
            session.execute(text("""INSERT INTO mindmaps (id,series_id,title,payload,row_version,created_at,updated_at)
                VALUES (:id,:series,:title,CAST(:payload AS JSON),1,NOW(),NOW())
                ON DUPLICATE KEY UPDATE title=VALUES(title),payload=VALUES(payload),row_version=row_version+1,updated_at=NOW()"""), {"id": new_ulid(), "series": series_id, "title": title, "payload": json.dumps(mindmap, ensure_ascii=False)})

    def get_series_dir(self, series_id: str) -> Path:
        # Compatibility for media workflows that require a temporary directory.
        # It is not a persisted artifact location.
        target = self._cache_root / "series-work" / series_id
        target.mkdir(parents=True, exist_ok=True)
        return target

    def find_agent_series_id_by_title(self, title: str) -> str | None:
        """只读取标题匹配的链接系列元数据，不构建整库视频卡片。"""
        with self._sessions() as session:
            rows = session.execute(text("""SELECT s.id,s.title,m.payload FROM series s
                JOIN linked_series_metadata m ON m.series_id=s.id
                WHERE s.workspace_id=:workspace AND s.deleted_at IS NULL AND s.import_published=1
                AND s.title=:title
                ORDER BY s.position,s.created_at"""), {"workspace": self._workspace_id, "title": title}).mappings().all()
        for row in rows:
            # 数据库排序规则可能把大小写不同的标题视为相等，这里保持原有的精确比较语义。
            if row["title"] == title and bool(_json_object(row["payload"]).get("is_agent_managed")):
                return row["id"]
        return None

    def get_linked_series(self, series_id: str) -> LinkedSeries | None:
        with self._sessions() as session:
            row = session.execute(text("SELECT s.title,m.payload FROM linked_series_metadata m JOIN series s ON s.id=m.series_id WHERE s.id=:series AND s.workspace_id=:workspace AND s.deleted_at IS NULL"), {"series": series_id, "workspace": self._workspace_id}).mappings().first()
        if row is None:
            return None
        payload = _json_object(row["payload"])
        return LinkedSeries(series_id=series_id, title=row["title"], cover_url=str(payload.get("cover_url") or ""), source_url=str(payload.get("source_url") or ""), is_agent_managed=bool(payload.get("is_agent_managed")), videos=[_linked_video_from_payload(item) for item in payload.get("videos", []) if isinstance(item, dict)])

    def get_linked_video_for_download(self, series_id: str, video_id: str) -> LinkedVideo | None:
        """将库内 ULID 映射为链接元数据中用于下载的平台 ID。"""

        linked_series = self.get_linked_series(series_id)
        if linked_series is None:
            return None
        direct = next((item for item in linked_series.videos if item.video_id == video_id), None)
        if direct is not None:
            return direct
        with self._sessions() as session:
            external_source_id = session.execute(
                text("""SELECT v.external_source_id FROM videos v JOIN series s ON s.id=v.series_id
                    WHERE v.id=:video AND v.series_id=:series AND s.workspace_id=:workspace AND v.deleted_at IS NULL"""),
                {"video": video_id, "series": series_id, "workspace": self._workspace_id},
            ).scalar()
        if not isinstance(external_source_id, str) or not external_source_id:
            return None
        return next((item for item in linked_series.videos if item.video_id == external_source_id), None)

    def save_linked_series(self, series: LinkedSeries) -> LinkedSeries:
        workspace_id = self._workspace_id
        with self._sessions.begin() as session:
            require_execution_lease(session, self._workspace_id)
            existing = session.execute(
                text("SELECT id FROM series WHERE id=:series AND workspace_id=:workspace"),
                {"series": series.series_id, "workspace": workspace_id},
            ).scalar()
            if existing is None and series.source_url:
                existing = session.execute(
                    text("""SELECT id FROM series
                        WHERE workspace_id=:workspace AND source_kind='linked'
                          AND external_source_url=:source_url AND deleted_at IS NULL"""),
                    {"workspace": workspace_id, "source_url": series.source_url},
                ).scalar()
            persisted = replace(series, series_id=existing or (new_ulid() if series.source_url else series.series_id))
            if existing is None:
                position = int(session.execute(text("SELECT COALESCE(MAX(position),-1)+1 FROM series WHERE workspace_id=:workspace"), {"workspace": workspace_id}).scalar_one())
                session.execute(text("INSERT INTO series (id,workspace_id,title,position,source_kind,external_source_url,row_version,created_at,updated_at) VALUES (:id,:workspace,:title,:position,'linked',:url,1,NOW(),NOW())"), {"id": persisted.series_id, "workspace": workspace_id, "title": persisted.title, "position": position, "url": persisted.source_url})
            else:
                session.execute(text("UPDATE series SET title=:title,external_source_url=:url,updated_at=NOW() WHERE id=:id AND workspace_id=:workspace"), {"id": persisted.series_id, "title": persisted.title, "url": persisted.source_url, "workspace": workspace_id})
            external_ids = [item.video_id for item in persisted.videos]
            existing_videos: dict[str, Any] = {}
            if external_ids:
                # 一次取回本系列下所有已存在的链接视频，避免每个视频一次查询。
                rows = session.execute(
                    text("""SELECT v.id,v.deleted_at,v.external_source_id FROM videos v JOIN series s ON s.id=v.series_id
                        WHERE v.series_id=:series AND s.workspace_id=:workspace AND v.external_source_id IN :externals
                        ORDER BY v.id""").bindparams(bindparam("externals", expanding=True)),
                    {"series": persisted.series_id, "workspace": workspace_id, "externals": external_ids},
                ).mappings().all()
                for row in rows:
                    existing_videos.setdefault(row["external_source_id"], row)
            for item in persisted.videos:
                existing_video = existing_videos.get(item.video_id)
                if existing_video is None:
                    session.add(
                        Video(
                            id=new_ulid(),
                            series_id=persisted.series_id,
                            title=item.title,
                            source_kind=item.provider,
                            external_source_id=item.video_id,
                            duration_ms=item.duration_seconds * 1000,
                        )
                    )
                elif existing_video["deleted_at"] is not None:
                    _clear_deleted_video_content(session, video_id=existing_video["id"])
                    session.execute(
                        text("""UPDATE videos
                            SET deleted_at=NULL,title=:title,source_kind=:kind,duration_ms=:duration,
                                content_version=0,row_version=row_version+1,updated_at=NOW()
                            WHERE id=:id"""),
                        {"id": existing_video["id"], "title": item.title, "kind": item.provider, "duration": item.duration_seconds * 1000},
                    )
                else:
                    session.execute(
                        text("UPDATE videos SET title=:title,source_kind=:kind,duration_ms=:duration,row_version=row_version+1,updated_at=NOW() WHERE id=:id"),
                        {"id": existing_video["id"], "title": item.title, "kind": item.provider, "duration": item.duration_seconds * 1000},
                    )
            payload = {"cover_url": persisted.cover_url, "source_url": persisted.source_url, "is_agent_managed": persisted.is_agent_managed, "videos": [item.__dict__ for item in persisted.videos]}
            session.execute(text("INSERT INTO linked_series_metadata (series_id,payload,created_at,updated_at) VALUES (:series,CAST(:payload AS JSON),NOW(),NOW()) ON DUPLICATE KEY UPDATE payload=VALUES(payload),updated_at=NOW()"), {"series": persisted.series_id, "payload": json.dumps(payload, ensure_ascii=False)})
        return persisted

    def delete_linked_series(self, series_id: str) -> bool:
        return self.delete_series(series_id)

    def get_external_media_reference_path(self, series_id: str, video_id: str | None = None) -> Path | None:
        """读取数据库中记录的原始外部媒体路径（即使文件已移走），用于文件/文件夹选择框定位初始目录。"""
        with self._sessions() as session:
            if video_id is not None:
                raw = session.execute(
                    text("""SELECT e.source_path FROM external_media_references e
                        JOIN videos v ON v.id=e.video_id JOIN series s ON s.id=v.series_id
                        WHERE v.id=:video AND v.series_id=:series AND s.workspace_id=:workspace AND v.deleted_at IS NULL"""),
                    {"video": video_id, "series": series_id, "workspace": self._workspace_id},
                ).scalar()
                if raw:
                    return Path(str(raw))
            raw_any = session.execute(
                text("""SELECT e.source_path FROM external_media_references e
                    JOIN videos v ON v.id=e.video_id JOIN series s ON s.id=v.series_id
                    WHERE v.series_id=:series AND s.workspace_id=:workspace AND v.deleted_at IS NULL
                    ORDER BY v.created_at LIMIT 1"""),
                {"series": series_id, "workspace": self._workspace_id},
            ).scalar()
        return Path(str(raw_any)) if raw_any else None

    def relink_series_from_directory(
        self,
        *,
        series_id: str,
        directory: Path,
        only_missing: bool = False,
    ) -> int:
        """在指定文件夹中按文件名匹配并批量重新链接系列下的视频。"""
        if not directory.is_dir():
            raise ValueError("所选路径不是有效文件夹。")
        by_name: dict[str, Path] = {}
        by_stem: dict[str, Path] = {}
        candidate_files = list(directory.iterdir())
        for sub in list(candidate_files):
            if sub.is_dir():
                try:
                    candidate_files.extend(sub.iterdir())
                except OSError:
                    continue
        for item in candidate_files:
            if not item.is_file() or item.suffix.lower() not in MEDIA_SUFFIXES:
                continue
            resolved = item.resolve()
            by_name.setdefault(resolved.name.lower(), resolved)
            by_stem.setdefault(resolved.stem.lower(), resolved)

        with self._sessions() as session:
            rows = session.execute(
                text("""SELECT v.id,v.title,e.source_path FROM videos v
                    JOIN series s ON s.id=v.series_id
                    LEFT JOIN external_media_references e ON e.video_id=v.id
                    WHERE v.series_id=:series AND s.workspace_id=:workspace
                    AND v.deleted_at IS NULL AND s.deleted_at IS NULL"""),
                {"series": series_id, "workspace": self._workspace_id},
            ).mappings().all()

        relinked_count = 0
        for row in rows:
            ext_raw = str(row["source_path"] or "")
            if only_missing and ext_raw and Path(ext_raw).is_file():
                continue
            ext_path = Path(ext_raw) if ext_raw else None
            matched: Path | None = None
            if ext_path is not None:
                matched = by_name.get(ext_path.name.lower()) or by_stem.get(ext_path.stem.lower())
            if matched is None and row["title"]:
                title_key = str(row["title"]).strip().lower()
                matched = by_name.get(title_key) or by_stem.get(title_key)
            if matched is not None:
                try:
                    self.relink_external_video(series_id=series_id, video_id=row["id"], source_path=matched)
                    relinked_count += 1
                except (LookupError, ValueError):
                    continue
        return relinked_count

    def _resolve_relink_video(self, series_id: str, video_id: str):
        with self._sessions() as session:
            resolved_video = session.execute(
                text("""SELECT v.id,s.storage_mode FROM videos v JOIN series s ON s.id=v.series_id
                    WHERE v.id=:video AND v.series_id=:series AND s.workspace_id=:workspace AND v.deleted_at IS NULL"""),
                {"video": video_id, "series": series_id, "workspace": self._workspace_id},
            ).mappings().first()
            if resolved_video is None:
                resolved_video = session.execute(
                text("""SELECT v.id,s.storage_mode FROM videos v JOIN series s ON s.id=v.series_id
                    WHERE v.external_source_id=:video AND v.series_id=:series AND s.workspace_id=:workspace AND v.deleted_at IS NULL"""),
                {"video": video_id, "series": series_id, "workspace": self._workspace_id},
                ).mappings().first()
        return resolved_video

    def relink_external_video(self, *, series_id: str, video_id: str, source_path: Path) -> None:
        if not source_path.is_absolute() or not source_path.is_file() or source_path.suffix.lower() not in MEDIA_SUFFIXES:
            raise ValueError("Relink source must be an existing absolute media file.")
        resolved_video = self._resolve_relink_video(series_id, video_id)
        if resolved_video is None:
            raise LookupError("Linked video does not exist.")
        resolved_video_id = resolved_video["id"]
        # Delete the old preview, replace the source and (optionally) prepare
        # the new preview as one critical section. A concurrent preview GET
        # must not transliterate the old source after the relink already
        # swapped it in the database.
        with self._preview_lock(resolved_video_id):
            resolved_video = self._resolve_relink_video(series_id, video_id)
            if resolved_video is None:
                raise LookupError("Linked video does not exist.")
            storage_mode = resolved_video["storage_mode"]
            self._validate_import_paths([source_path], storage_mode)
            self._delete_browser_previews_locked(resolved_video_id)
            # The source swap must serialize with delete_series so the delete
            # cannot snapshot a series while this video is being re-pointed.
            # Only the short DB sections take the lifecycle lock.
            with self._lifecycle_lock():
                with self._sessions.begin() as session:
                    require_execution_lease(session, self._workspace_id)
                    if not self._video_is_visible(session, resolved_video_id):
                        raise LookupError("Linked video does not exist.")
                    external = session.get(ExternalMediaReference, resolved_video_id)
                    if external is not None:
                        external.source_path = str(source_path)
            if external is not None:
                self._prepare_browser_preview_locked(resolved_video_id, source_path)
                return
            reference = self._commit_media_source(
                resolved_video_id, source_path, storage_mode=storage_mode,
                object_key=f"media/{resolved_video_id}/{new_ulid()}/source{source_path.suffix.lower()}",
            )
            previous: list[Any] = []
            try:
                with self._lifecycle_lock():
                    with self._sessions.begin() as session:
                        require_execution_lease(session, self._workspace_id)
                        if not self._video_is_visible(session, resolved_video_id):
                            raise LookupError("Linked video does not exist.")
                        previous = session.execute(text("SELECT blob_key,sha256,byte_size,media_type FROM media_objects WHERE video_id=:video"), {"video": resolved_video_id}).mappings().all()
                        session.execute(text("DELETE FROM media_objects WHERE video_id=:video"), {"video": resolved_video_id})
                        session.add(MediaObject(id=new_ulid(), video_id=resolved_video_id, blob_key=reference.key, media_type=reference.content_type, byte_size=reference.byte_size, sha256=reference.sha256, state="ready"))
            except Exception:
                # The new source blob never became referenced. Drop it so a
                # deletion that won the race does not leave an orphan.
                self._delete_blob_best_effort(reference)
                raise
            for row in previous:
                self._blobs.delete(BlobReference(row["blob_key"], row["sha256"], row["byte_size"], row["media_type"]))
            if storage_mode == "hardlink":
                self._prepare_browser_preview_locked(resolved_video_id, source_path)

    def attach_downloaded_file(self, series_id: str, video_id: str, source_path: Path) -> None:
        self.relink_external_video(series_id=series_id, video_id=video_id, source_path=source_path)
        source_path.unlink(missing_ok=True)

    def get_video_workspace_tools(self, series_id: str, video_id: str) -> VideoWorkspaceToolsDTO | None:
        """Report tool availability with one presence query instead of hydrating every artifact."""
        with self._sessions() as session:
            video = session.execute(text("""SELECT v.title,v.content_version,v.source_kind,m.blob_key,m.media_type,e.source_path AS external_path,
                EXISTS(SELECT 1 FROM media_objects sm WHERE sm.video_id=v.id AND sm.state='ready') AS has_media_object,
                EXISTS(SELECT 1 FROM external_media_references se WHERE se.video_id=v.id) AS has_external,
                EXISTS(SELECT 1 FROM summaries su WHERE su.video_id=v.id) AS has_summary,
                EXISTS(SELECT 1 FROM transcripts t WHERE t.video_id=v.id) AS has_transcript,
                EXISTS(SELECT 1 FROM knowledge_cards kc WHERE kc.video_id=v.id) AS has_cards,
                EXISTS(SELECT 1 FROM mindmaps mm WHERE mm.video_id=v.id) AS has_mindmap,
                EXISTS(SELECT 1 FROM ai_summaries a WHERE a.video_id=v.id AND a.status='ready') AS has_ai_summary,
                EXISTS(SELECT 1 FROM study_plans sp WHERE sp.video_id=v.id) AS has_study_plan,
                EXISTS(SELECT 1 FROM courseware_decks c WHERE c.video_id=v.id) AS has_courseware,
                EXISTS(SELECT 1 FROM notes n WHERE n.video_id=v.id AND n.deleted_at IS NULL AND n.source='manual') AS has_notes
                FROM videos v JOIN series s ON s.id=v.series_id
                LEFT JOIN media_objects m ON m.video_id=v.id AND m.state='ready'
                LEFT JOIN external_media_references e ON e.video_id=v.id
                WHERE v.id=:video AND s.id=:series AND s.workspace_id=:workspace
                AND v.deleted_at IS NULL AND s.deleted_at IS NULL LIMIT 1"""),
                {"video": video_id, "series": series_id, "workspace": self._workspace_id}).mappings().first()
            if video is None:
                return None
        return _tools_from_video_row(video, series_id=series_id, video_id=video_id,
            media_preview_enabled=self._media_preview_enabled)

    def get_agent_video_context(self, series_id: str, video_id: str) -> AgentVideoContextDTO | None:
        """Read the Agent 视频会话所需的元数据与工具状态 in one SELECT.

        与逐一调用 `get_workspace` / `get_series_title` / `get_video_title` /
        `get_video_workspace_tools` / `get_video_chapter_titles` 的语义一致：
        工作区缺失抛 `LookupError`，系列缺失或未发布返回 `None`，视频不可见时
        `video_title` 与 `tools` 为 `None`、`chapter_titles` 为空列表。
        """
        with self._sessions() as session:
            row = session.execute(text("""SELECT w.title AS workspace_title,s.title AS series_title,v.title,v.content_version,v.source_kind,m.blob_key,m.media_type,e.source_path AS external_path,su.payload AS summary_payload,
                EXISTS(SELECT 1 FROM media_objects sm WHERE sm.video_id=v.id AND sm.state='ready') AS has_media_object,
                EXISTS(SELECT 1 FROM external_media_references se WHERE se.video_id=v.id) AS has_external,
                EXISTS(SELECT 1 FROM summaries sx WHERE sx.video_id=v.id) AS has_summary,
                EXISTS(SELECT 1 FROM transcripts t WHERE t.video_id=v.id) AS has_transcript,
                EXISTS(SELECT 1 FROM knowledge_cards kc WHERE kc.video_id=v.id) AS has_cards,
                EXISTS(SELECT 1 FROM mindmaps mm WHERE mm.video_id=v.id) AS has_mindmap,
                EXISTS(SELECT 1 FROM ai_summaries a WHERE a.video_id=v.id AND a.status='ready') AS has_ai_summary,
                EXISTS(SELECT 1 FROM study_plans sp WHERE sp.video_id=v.id) AS has_study_plan,
                EXISTS(SELECT 1 FROM courseware_decks cd WHERE cd.video_id=v.id) AS has_courseware,
                EXISTS(SELECT 1 FROM notes n WHERE n.video_id=v.id AND n.deleted_at IS NULL AND n.source='manual') AS has_notes
                FROM workspaces w
                LEFT JOIN series s ON s.id=:series AND s.workspace_id=w.id AND s.deleted_at IS NULL AND s.import_published=1
                LEFT JOIN videos v ON v.id=:video AND v.series_id=s.id AND v.deleted_at IS NULL
                LEFT JOIN media_objects m ON m.video_id=v.id AND m.state='ready'
                LEFT JOIN external_media_references e ON e.video_id=v.id
                LEFT JOIN summaries su ON su.video_id=v.id
                WHERE w.id=:workspace AND w.deleted_at IS NULL LIMIT 1"""),
                {"series": series_id, "video": video_id, "workspace": self._workspace_id}).mappings().first()
        if row is None:
            raise LookupError(f"workspace not found '{self._workspace_id}'")
        if row["series_title"] is None:
            return None
        tools = _tools_from_video_row(row, series_id=series_id, video_id=video_id,
            media_preview_enabled=self._media_preview_enabled) if row["title"] is not None else None
        return AgentVideoContextDTO(workspace_title=row["workspace_title"], series_title=row["series_title"],
            video_title=row["title"], chapter_titles=_chapter_titles_from_payload(row["summary_payload"]), tools=tools)

    def import_local_series_from_paths(self, *, title: str, source_paths: list[Path], storage_mode: str = "copy") -> LibrarySeriesDTO:
        workspace_id = self._workspace_id
        if not title.strip() or not source_paths:
            raise ValueError("A workspace, non-empty title, and media files are required.")
        self._validate_import_paths(source_paths, storage_mode)
        series_id = self._control.create_series_at_next_position(
            workspace_id=workspace_id,
            title=title.strip(),
            source_kind="local",
            storage_mode=storage_mode,
        )
        self._import_paths(series_id, source_paths, storage_mode=storage_mode)
        series = self.get_series(series_id)
        if series is None:
            raise LookupError("Series does not exist.")
        return series

    def can_hardlink(self, source_path: Path) -> bool:
        return self._blobs.can_hardlink(source_path)

    def import_local_series_videos_from_paths(self, *, series_id: str, source_paths: list[Path]) -> list[LibraryVideoCardDTO]:
        with self._sessions() as session:
            storage_mode = session.execute(text("SELECT storage_mode FROM series WHERE id=:series AND workspace_id=:workspace AND deleted_at IS NULL"), {"series": series_id, "workspace": self._workspace_id}).scalar()
        if storage_mode is None:
            raise LookupError("Series does not exist.")
        self._import_paths(series_id, source_paths, storage_mode=storage_mode)
        series = self.get_series(series_id)
        if series is None:
            raise LookupError("Series does not exist.")
        return series.videos

    def ensure_playground_series(self) -> str:
        return self._control.ensure_playground_series(workspace_id=self._workspace_id)

    def ensure_bilibili_inbox_series(self) -> str:
        return self._control.ensure_series_by_source_kind(
            workspace_id=self._workspace_id,
            source_kind=BILIBILI_INBOX_SOURCE_KIND,
            title=BILIBILI_INBOX_TITLE,
        )

    def import_local_playground_videos_from_paths(self, *, source_paths: list[Path]) -> list[LibraryVideoCardDTO]:
        return self.import_local_series_videos_from_paths(
            series_id=self.ensure_playground_series(), source_paths=source_paths,
        )

    def rename_series(self, series_id: str, title: str) -> bool:
        if not title.strip():
            raise ValueError("Series title is required.")
        with self._sessions.begin() as session:
            require_execution_lease(session, self._workspace_id)
            result = session.execute(text("UPDATE series SET title=:title,row_version=row_version+1,updated_at=NOW() WHERE id=:id AND workspace_id=:workspace AND deleted_at IS NULL"), {"id": series_id, "workspace": self._workspace_id, "title": title.strip()})
            if result.rowcount == 1:
                self._enqueue_index_change(session, series_id=series_id, event_type="series_changed")
        return result.rowcount == 1

    def rename_video(self, series_id: str, video_id: str, title: str) -> bool:
        if not title.strip():
            raise ValueError("Video title is required.")
        with self._sessions.begin() as session:
            require_execution_lease(session, self._workspace_id)
            result = session.execute(text("""UPDATE videos SET title=:title,row_version=row_version+1,updated_at=NOW()
                WHERE id=:video AND series_id=:series AND deleted_at IS NULL AND EXISTS
                (SELECT 1 FROM series s WHERE s.id=:series AND s.workspace_id=:workspace AND s.deleted_at IS NULL)"""), {"video": video_id, "series": series_id, "workspace": self._workspace_id, "title": title.strip()})
            if result.rowcount == 1:
                self._enqueue_index_change(session, series_id=series_id, video_id=video_id, event_type="video_changed")
        return result.rowcount == 1

    def delete_video(self, series_id: str, video_id: str) -> bool:
        # Never build a filesystem lock path from an unvalidated path param.
        canonical_video_id = self._owned_video_id(series_id, video_id)
        if canonical_video_id is None:
            return False
        # Hold the preview lock so a long transcode cannot publish a preview
        # after the video row (and its artifact cleanup) is gone.
        with self._preview_lock(canonical_video_id):
            with self._sessions.begin() as session:
                require_execution_lease(session, self._workspace_id)
                owned_series = session.execute(text("SELECT id FROM series WHERE id=:series AND workspace_id=:workspace AND deleted_at IS NULL FOR UPDATE"),
                    {"series": series_id, "workspace": self._workspace_id}).scalar()
                if owned_series is None:
                    return False
                owned_video = session.execute(text("SELECT id FROM videos WHERE id=:video AND series_id=:series AND deleted_at IS NULL FOR UPDATE"),
                    {"video": video_id, "series": series_id}).scalar()
                if owned_video is None:
                    return False
                active_job = session.execute(text("""SELECT id FROM jobs
                    WHERE workspace_id=:workspace AND resource_id IN (:video,:series)
                    AND status IN ('queued','retrying','running','cancelling') LIMIT 1"""), {"workspace": self._workspace_id, "video": video_id, "series": series_id}).scalar()
                if active_job is not None:
                    raise ActiveJobConflictError(f"视频 '{series_id}/{video_id}' 有活跃任务，不能删除。")
                rows = session.execute(text("""SELECT m.blob_key,m.sha256,m.byte_size,m.media_type FROM media_objects m
                    JOIN videos v ON v.id=m.video_id JOIN series s ON s.id=v.series_id
                    WHERE m.video_id=:video AND v.series_id=:series AND s.workspace_id=:workspace
                    UNION ALL
                    SELECT a.blob_key,a.sha256,a.byte_size,a.media_type FROM artifacts a
                    JOIN videos v ON v.id=a.video_id JOIN series s ON s.id=v.series_id
                    WHERE a.video_id=:video AND v.series_id=:series AND s.workspace_id=:workspace"""), {"video": video_id, "series": series_id, "workspace": self._workspace_id}).mappings().all()
                cleanup = self._prepare_resource_cleanup(session, rows=rows, video_ids=[video_id])
                self._delete_video_rows(session, video_id)
                self._enqueue_index_change(session, series_id=series_id, video_id=video_id, event_type="video_deleted")
            self.delete_resource_files(cleanup)
            return True

    def delete_series(self, series_id: str) -> bool:
        # Preview publication takes the same workspace lifecycle lock around its
        # artifact insert. Holding it across the row snapshot, deletion and blob
        # cleanup closes the orphan window without taking a per-video file lock:
        # an in-flight transcode only holds the video lock, so it is never
        # waited on here, and its later commit sees the video is gone and
        # removes its own blob. Per-video locks would also cost one fd per
        # video, which large series cannot afford.
        with self._lifecycle_lock():
            with self._sessions.begin() as session:
                require_execution_lease(session, self._workspace_id)
                owned_series = session.execute(text("SELECT id FROM series WHERE id=:series AND workspace_id=:workspace AND deleted_at IS NULL FOR UPDATE"), {"series": series_id, "workspace": self._workspace_id}).scalar()
                if owned_series is None:
                    return False
                active_job = session.execute(text("""SELECT j.id FROM jobs j
                    WHERE j.workspace_id=:workspace AND j.status IN ('queued','retrying','running','cancelling')
                    AND (j.resource_id=:series OR j.resource_id IN (SELECT id FROM videos WHERE series_id=:series))
                    LIMIT 1"""), {"workspace": self._workspace_id, "series": series_id}).scalar()
                if active_job is not None:
                    raise ActiveJobConflictError(f"系列 '{series_id}' 有活跃任务，不能删除。")
                video_ids = list(session.execute(text("SELECT id FROM videos WHERE series_id=:series ORDER BY id FOR UPDATE"), {"series": series_id}).scalars())
                rows = session.execute(text("""SELECT m.blob_key,m.sha256,m.byte_size,m.media_type FROM media_objects m
                    JOIN videos v ON v.id=m.video_id JOIN series s ON s.id=v.series_id
                    WHERE v.series_id=:series AND s.workspace_id=:workspace
                    UNION ALL
                    SELECT a.blob_key,a.sha256,a.byte_size,a.media_type FROM artifacts a
                    WHERE a.workspace_id=:workspace AND (a.series_id=:series OR a.video_id IN
                    (SELECT id FROM videos WHERE series_id=:series))"""), {"series": series_id, "workspace": self._workspace_id}).mappings().all()
                cleanup = self._prepare_resource_cleanup(session, rows=rows, video_ids=video_ids, series_id=series_id)
                self._delete_videos_rows(session, video_ids)
                for video_id in video_ids:
                    self._enqueue_index_change(session, series_id=series_id, video_id=video_id, event_type="video_deleted")
                session.execute(text("DELETE FROM artifacts WHERE series_id=:series"), {"series": series_id})
                session.execute(text("DELETE FROM series WHERE id=:series"), {"series": series_id})
                self._enqueue_index_change(session, series_id=series_id, event_type="series_deleted")
            self.delete_resource_files(cleanup)
            return True

    @staticmethod
    def _delete_video_rows(session: Session, video_id: str) -> None:
        SqlVideoWorkspace._delete_videos_rows(session, [video_id])

    @staticmethod
    def _delete_videos_rows(session: Session, video_ids: list[str]) -> None:
        # Remove restrictive references first; the remaining content uses FK cascades.
        if not video_ids:
            return
        for table in ("transcripts", "artifacts", "external_media_references", "media_objects", "videos"):
            column = "id" if table == "videos" else "video_id"
            session.execute(text(f"DELETE FROM {table} WHERE {column} IN :videos").bindparams(
                bindparam("videos", expanding=True)), {"videos": video_ids})

    def _prepare_resource_cleanup(self, session: Session, *, rows, video_ids: list[str],
        series_id: str | None = None) -> dict[str, Any]:
        job_ids = list(session.execute(text("""SELECT id FROM jobs WHERE workspace_id=:workspace
            AND (resource_id=:series OR resource_id IN :videos)""").bindparams(
                bindparam("videos", expanding=True)),
            {"workspace": self._workspace_id, "series": series_id, "videos": video_ids}).scalars())
        cleanup = {"blobs": [dict(row) for row in rows], "video_ids": video_ids,
            "series_id": series_id, "job_ids": job_ids}
        _enqueue_outbox_event(session, workspace_id=self._workspace_id, aggregate_type="resource",
            aggregate_id=series_id or video_ids[0], event_type="resource_cleanup_requested",
            payload=cleanup, occurred_at=datetime.now(timezone.utc))
        return cleanup

    def delete_resource_files(self, cleanup: dict[str, Any]) -> None:
        """Idempotent file cleanup, retried by Outbox after the SQL transaction commits."""
        for row in cleanup["blobs"]:
            self._blobs.delete(BlobReference(row["blob_key"], row["sha256"], row["byte_size"], row["media_type"]))
        paths = [self._cache_root / kind / video_id
            for video_id in cleanup["video_ids"]
            for kind in ("media", "jobs", "artifacts", "previews", "preview-staging", "generation-stages")]
        paths.extend(self._cache_root / "attempts" / job_id for job_id in cleanup["job_ids"])
        if cleanup["series_id"] is not None:
            paths.append(self._cache_root / "series-work" / cleanup["series_id"])
        root = self._cache_root.resolve()
        root.mkdir(parents=True, exist_ok=True)
        # The request and Outbox may clean the same directories concurrently.
        with FileLock(root / "resource-cleanup.lock"):
            for path in paths:
                path.resolve().relative_to(root)
                if path.exists():
                    shutil.rmtree(path)

    def _validate_import_paths(self, source_paths: list[Path], storage_mode: str) -> None:
        if storage_mode not in MEDIA_STORAGE_MODES:
            raise ValueError(f"Unsupported media storage mode: {storage_mode}")
        for source_path in source_paths:
            if not source_path.is_absolute() or not source_path.is_file() or source_path.suffix.lower() not in MEDIA_SUFFIXES:
                raise ValueError(f"Media path is invalid: {source_path}")
            if storage_mode == "hardlink" and not self._blobs.can_hardlink(source_path):
                raise ValueError(f"Hard links require source and Blob storage on the same volume: {source_path}")

    def _import_paths(self, series_id: str, source_paths: list[Path], storage_mode: str = "copy") -> None:
        self._validate_import_paths(source_paths, storage_mode)
        with self._sessions() as session:
            exists = session.execute(text("SELECT 1 FROM series WHERE id=:series AND workspace_id=:workspace AND deleted_at IS NULL"), {"series": series_id, "workspace": self._workspace_id}).scalar()
        if exists is None:
            raise LookupError("Series does not exist.")
        for source_path in source_paths:
            digest = _sha256_path(source_path)
            video_id = self._control.create_video(series_id=series_id, title=source_path.stem, source_kind="audio" if source_path.suffix.lower() in AUDIO_SUFFIXES else "video", external_source_id=digest)
            if storage_mode == "external_reference":
                with self._sessions.begin() as session:
                    require_execution_lease(session, self._workspace_id)
                    session.add(ExternalMediaReference(video_id=video_id, source_path=str(source_path)))
                with self._preview_lock(video_id):
                    self._prepare_browser_preview_locked(video_id, source_path)
                continue
            reference = self._commit_media_source(
                video_id, source_path, storage_mode=storage_mode,
                object_key=f"media/{video_id}/source{source_path.suffix.lower()}",
            )
            with self._sessions.begin() as session:
                require_execution_lease(session, self._workspace_id)
                session.add(MediaObject(id=new_ulid(), video_id=video_id, blob_key=reference.key, media_type=reference.content_type, byte_size=reference.byte_size, sha256=reference.sha256, state="ready"))
            if storage_mode == "hardlink":
                with self._preview_lock(video_id):
                    self._prepare_browser_preview_locked(video_id, source_path)

    def _commit_media_source(self, video_id: str, source_path: Path, *, storage_mode: str, object_key: str) -> BlobReference:
        if storage_mode == "hardlink":
            staged = self._blobs.put_staging_hardlink(job_id=f"import{video_id}", source_path=source_path, content_type="application/octet-stream")
        elif self._media_preview_enabled and self._media_processor.needs_browser_playback_optimization(source_path):
            # Only fix the container here; codec conversion must never replace
            # the archived source, it belongs to the browser preview artifact.
            with self._optimized_media_copy(video_id, source_path, transcode_incompatible=False) as optimized:
                with optimized.open("rb") as stream:
                    staged = self._blobs.put_staging(job_id=f"import{video_id}", source=stream, content_type="application/octet-stream")
        else:
            with source_path.open("rb") as stream:
                staged = self._blobs.put_staging(job_id=f"import{video_id}", source=stream, content_type="application/octet-stream")
        return self._blobs.commit(staged, object_key=object_key)

    def _prepare_browser_preview_locked(self, video_id: str, source_path: Path) -> None:
        """在导入或下载期间预建有尾部索引或分片的 MP4 预览副本。

        调用方必须已持有该视频的预览锁。只做快速的无损重封装；编码转换
        可能耗时几十分钟，留给首次预览请求按需完成，避免阻塞导入/下载。
        需要转码的源也不预建 faststart 副本，否则首播时还要删除重建。
        """
        if not self._media_preview_enabled:
            return
        if not self._media_processor.needs_browser_playback_optimization(source_path):
            return
        if self._media_processor.needs_browser_playback_transcode(source_path):
            return
        # A concurrent preview request may have published the derivative
        # between the DB commit and this lock; reuse it instead of remuxing.
        if self._materialize_browser_preview(video_id) is not None:
            return
        self._create_browser_preview_locked(video_id, source_path, transcode_incompatible=False)

    @contextmanager
    def _optimized_media_copy(
        self,
        video_id: str,
        source_path: Path,
        *,
        transcode_incompatible: bool = True,
    ) -> Iterator[Path]:
        """Optimize a private copy; never write through a source hard link."""
        staging_dir = self._cache_root / "preview-staging" / video_id
        staging_dir.mkdir(parents=True, exist_ok=True)
        preview_path = staging_dir / f".{uuid4().hex}.preview{source_path.suffix.lower()}"
        try:
            shutil.copyfile(source_path, preview_path)
            if transcode_incompatible:
                self._media_processor.ensure_browser_playable_mp4(preview_path)
            else:
                self._media_processor.ensure_mp4_fast_start(preview_path)
            yield preview_path
        finally:
            preview_path.unlink(missing_ok=True)

    def _create_browser_preview_locked(
        self,
        video_id: str,
        source_path: Path,
        *,
        transcode_incompatible: bool = True,
    ) -> Path:
        """Persist one preview and serve it directly from the object store.

        The caller must hold this video's preview lock.
        """
        with self._optimized_media_copy(
            video_id,
            source_path,
            transcode_incompatible=transcode_incompatible,
        ) as preview_path:
            reference = self._commit_browser_preview_locked(video_id, preview_path)
        return self._blobs.read_path(reference)

    def _commit_browser_preview_locked(self, video_id: str, preview_path: Path) -> BlobReference:
        media_type, _ = mimetypes.guess_type(preview_path.name)
        with preview_path.open("rb") as stream:
            staged = self._blobs.put_staging(
                job_id=f"preview{video_id}",
                source=stream,
                content_type=media_type or "video/mp4",
            )
        # Content-addressed key: rebuilding a preview never collides with a
        # different preview that a crashed run left under the old fixed key.
        reference = self._blobs.commit(
            staged,
            object_key=(
                f"artifacts/{video_id}/{_BROWSER_PREVIEW_KIND}/"
                f"{staged.sha256[:16]}{preview_path.suffix.lower()}"
            ),
        )
        try:
            # Publishing the row must serialize with delete_series, which
            # snapshots and deletes artifact rows and their blobs; a row
            # committed after that snapshot would have no cleanup entry.
            with self._lifecycle_lock():
                with self._sessions.begin() as session:
                    require_execution_lease(session, self._workspace_id)
                    if not self._video_is_visible(session, video_id):
                        raise LookupError("Video disappeared while preparing its browser preview.")
                    session.add(
                        Artifact(
                            id=new_ulid(),
                            workspace_id=self._workspace_id,
                            video_id=video_id,
                            content_version=None,
                            kind=_BROWSER_PREVIEW_KIND,
                            blob_key=reference.key,
                            sha256=reference.sha256,
                            byte_size=reference.byte_size,
                            media_type=reference.content_type,
                        )
                    )
                try:
                    self._delete_browser_previews_locked(video_id, keep_key=reference.key)
                except Exception:
                    # The new preview is already usable; stale rows must not fail the request.
                    LOGGER.exception(
                        "failed to remove stale browser previews",
                        extra={"video_id": video_id, "keep_key": reference.key},
                    )
        except IntegrityError:
            # Only a duplicate content-addressed row from a concurrent retry
            # may be treated as success; anything else is a real failure.
            if self._browser_preview_artifact_exists(reference.key):
                return reference
            self._delete_blob_best_effort(reference)
            raise
        except Exception:
            # Lease loss, closure or connectivity failures must stay visible.
            # Drop the orphan blob only when no artifact row references it.
            if not self._browser_preview_artifact_exists(reference.key):
                self._delete_blob_best_effort(reference)
            raise
        return reference

    def _delete_blob_best_effort(self, reference: BlobReference) -> None:
        try:
            self._blobs.delete(reference)
        except Exception:
            # Cleanup failures must not mask the error that triggered them.
            LOGGER.exception("failed to delete preview blob", extra={"blob_key": reference.key})

    def _browser_preview_artifact_exists(self, blob_key: str) -> bool:
        try:
            with self._sessions() as session:
                return session.execute(
                    text("SELECT 1 FROM artifacts WHERE blob_key=:key LIMIT 1"),
                    {"key": blob_key},
                ).scalar() is not None
        except Exception:
            LOGGER.exception("failed to verify browser preview artifact", extra={"blob_key": blob_key})
            # Keep the blob when the database cannot confirm it is orphaned.
            return True

    def _materialize_browser_preview(self, video_id: str) -> Path | None:
        with self._sessions() as session:
            row = session.execute(text("""SELECT a.blob_key,a.sha256,a.byte_size,a.media_type FROM artifacts a
                JOIN videos v ON v.id=a.video_id JOIN series s ON s.id=v.series_id
                WHERE a.video_id=:video AND a.kind=:kind AND s.workspace_id=:workspace
                ORDER BY a.created_at DESC, a.id DESC LIMIT 1"""), {"video": video_id, "kind": _BROWSER_PREVIEW_KIND, "workspace": self._workspace_id}).mappings().first()
        if row is None:
            return None
        try:
            return self._blobs.read_path(
                BlobReference(row["blob_key"], row["sha256"], row["byte_size"], row["media_type"])
            )
        except BlobStoreError:
            LOGGER.exception("failed to read browser preview", extra={"video_id": video_id})
            return None

    def _delete_browser_previews_locked(self, video_id: str, *, keep_key: str | None = None) -> None:
        """Delete browser preview artifacts for one video.

        The caller must hold this video's preview lock. ``keep_key`` protects a
        just-committed preview while older rows/blobs are removed.
        """
        delete_sql = "DELETE FROM artifacts WHERE video_id=:video AND kind=:kind"
        params: dict[str, Any] = {"video": video_id, "kind": _BROWSER_PREVIEW_KIND}
        if keep_key is not None:
            delete_sql += " AND blob_key<>:keep"
            params["keep"] = keep_key
        with self._sessions.begin() as session:
            require_execution_lease(session, self._workspace_id)
            rows = session.execute(text("""SELECT a.blob_key,a.sha256,a.byte_size,a.media_type FROM artifacts a
                JOIN videos v ON v.id=a.video_id JOIN series s ON s.id=v.series_id
                WHERE a.video_id=:video AND a.kind=:kind AND s.workspace_id=:workspace"""), {"video": video_id, "kind": _BROWSER_PREVIEW_KIND, "workspace": self._workspace_id}).mappings().all()
            session.execute(text(delete_sql), params)
        for row in rows:
            if keep_key is None or row["blob_key"] != keep_key:
                self._blobs.delete(BlobReference(row["blob_key"], row["sha256"], row["byte_size"], row["media_type"]))

    @contextmanager
    def _file_lock(self, directory: str, identifier: str) -> Iterator[None]:
        # Hash the identifier instead of embedding it in the path: video ids
        # arrive from URL path params and an absolute/UNC/".." segment would
        # escape the lock directory. preserve_lock_file keeps FileLock from
        # unlinking the target on release, which could delete unrelated files.
        lock_path = self._cache_root / directory / f"{_stable_lock_name(identifier)}.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        key = str(lock_path.resolve())
        with _THREAD_LOCKS_GUARD:
            thread_lock = _THREAD_LOCKS.setdefault(key, RLock())
        with thread_lock, FileLock(key, preserve_lock_file=True):
            yield

    @contextmanager
    def _preview_lock(self, video_id: str) -> Iterator[None]:
        """Serialize one video's preview lifecycle across threads and processes.

        Callers must not nest this context manager: the file lock is an OS
        lock, and nested acquisition would deadlock in another process while
        the outer acquisition is still running.
        """
        with self._file_lock("preview-locks", video_id):
            yield

    @contextmanager
    def _lifecycle_lock(self) -> Iterator[None]:
        """Serialize preview publication with destructive series changes.

        Held only for the short DB commit/delete sections, never for a
        transcode or file copy, so deleting a large series cannot hang behind
        a long conversion.
        """
        with self._file_lock("lifecycle-locks", f"workspace\0{self._workspace_id}"):
            yield

    def get_video_knowledge_cards(self, series_id: str, video_id: str) -> VideoKnowledgeCardsDTO | None:
        """Read knowledge cards with the ownership check folded into one query."""
        with self._sessions() as session:
            rows = session.execute(text("""SELECT v.title,kc.id AS card_id,kc.title AS card_title,kc.kind,kc.summary,kc.details,kc.tags,kc.keywords,kc.related_card_ids
                FROM videos v JOIN series s ON s.id=v.series_id LEFT JOIN knowledge_cards kc ON kc.video_id=v.id
                WHERE v.id=:video AND v.series_id=:series AND s.workspace_id=:workspace AND v.deleted_at IS NULL
                ORDER BY kc.ordinal"""), {"video": video_id, "series": series_id, "workspace": self._workspace_id}).mappings().all()
        if not rows:
            return None
        return VideoKnowledgeCardsDTO(series_id=series_id, video_id=video_id, title=rows[0]["title"], cards=[KnowledgeCardDTO(id=row["card_id"], title=row["card_title"], kind=row["kind"], summary=row["summary"], details=row["details"], tags=_json_list(row["tags"]), keywords=_json_list(row["keywords"]), related_card_ids=_json_list(row["related_card_ids"])) for row in rows if row["card_id"] is not None])

    def get_video_notes(self, series_id: str, video_id: str) -> VideoNotesDTO | None:
        """Read manual notes with the ownership check folded into one query."""
        with self._sessions() as session:
            rows = session.execute(text("""SELECT v.title,n.id AS note_id,n.title AS note_title,n.content,n.source,n.created_at,n.updated_at
                FROM videos v JOIN series s ON s.id=v.series_id
                LEFT JOIN notes n ON n.video_id=v.id AND n.deleted_at IS NULL AND n.source='manual'
                WHERE v.id=:video AND v.series_id=:series AND s.workspace_id=:workspace AND v.deleted_at IS NULL
                ORDER BY n.updated_at DESC"""), {"video": video_id, "series": series_id, "workspace": self._workspace_id}).mappings().all()
        if not rows:
            return None
        return VideoNotesDTO(series_id=series_id, video_id=video_id, title=rows[0]["title"], notes=[VideoNoteDTO(id=row["note_id"], title=row["note_title"], content=row["content"], source=row["source"], created_at=row["created_at"].isoformat(), updated_at=row["updated_at"].isoformat()) for row in rows if row["note_id"] is not None])

    def _series_summary_transcript_rows(
        self,
        session: Session,
        series_id: str,
        video_ids: list[str] | None = None,
    ) -> tuple[list[Any], list[Any]]:
        """系列内 header 行（含总结 payload，每视频一行）与分片行（无 payload）。

        `video_ids` 为 `None` 时覆盖全部可见视频；传入列表时两条 SQL 都只
        限定这些视频，避免为不需要的视频读取 payload 或分片。
        """
        restriction = "" if video_ids is None else " AND v.id IN :video_ids"
        params: dict[str, object] = {"series": series_id, "workspace": self._workspace_id}
        if video_ids is not None:
            params["video_ids"] = list(video_ids)
        header_statement = text(f"""SELECT v.id AS video_id,v.title,v.content_version,
            su.title AS summary_title,su.payload AS summary_payload,
            t.video_id AS transcript_video_id,t.content_version AS transcript_content_version,t.duration_ms
            FROM series s JOIN videos v ON v.series_id=s.id AND v.deleted_at IS NULL
            LEFT JOIN summaries su ON su.video_id=v.id
            LEFT JOIN transcripts t ON t.video_id=v.id
            WHERE s.id=:series AND s.workspace_id=:workspace AND s.deleted_at IS NULL{restriction}
            ORDER BY v.created_at""")
        segment_statement = text(f"""SELECT g.video_id,g.start_ms,g.end_ms,g.text
            FROM series s JOIN videos v ON v.series_id=s.id AND v.deleted_at IS NULL
            JOIN transcript_segments g ON g.video_id=v.id
            WHERE s.id=:series AND s.workspace_id=:workspace AND s.deleted_at IS NULL{restriction}
            ORDER BY v.created_at,g.ordinal""")
        if video_ids is not None:
            header_statement = header_statement.bindparams(bindparam("video_ids", expanding=True))
            segment_statement = segment_statement.bindparams(bindparam("video_ids", expanding=True))
        header_rows = session.execute(header_statement, params).mappings().all()
        if not header_rows:
            return [], []
        segment_rows = session.execute(segment_statement, params).mappings().all()
        return header_rows, segment_rows

    def get_series_video_assets(self, series_id: str) -> dict[str, dict[str, object]]:
        """Batch-read every visible video's retrieval artifacts in a constant number of SELECTs.

        每个系列的查询数与视频数量无关（固定 6 条）。总结/转写头与分片分两条
        SELECT：header 行每视频一行、分片行只取时间与文本，payload 不会随分片
        数量逐行复制。返回的 DTO 与逐视频调用 `get_video_summary` /
        `get_video_transcript` / `get_video_notes` / `get_video_knowledge_cards` /
        `get_video_ai_summary` / `get_video_ai_summary_visual_evidence` 逐字段
        一致（含 `observe_video_version` 的版本取值），供 RAG 索引构建与签名
        健康检查复用；`visual_evidence` 固定为 `None`（与专门读取器一致）。
        """
        with self._sessions() as session:
            header_rows, segment_rows = self._series_summary_transcript_rows(session, series_id)
            if not header_rows:
                return {}
            note_rows = session.execute(text("""SELECT v.id AS video_id,v.title,n.id AS note_id,n.title AS note_title,n.content,n.source,n.created_at,n.updated_at
                FROM series s JOIN videos v ON v.series_id=s.id AND v.deleted_at IS NULL
                LEFT JOIN notes n ON n.video_id=v.id AND n.deleted_at IS NULL AND n.source='manual'
                WHERE s.id=:series AND s.workspace_id=:workspace AND s.deleted_at IS NULL
                ORDER BY v.created_at,n.updated_at DESC"""),
                {"series": series_id, "workspace": self._workspace_id}).mappings().all()
            card_rows = session.execute(text("""SELECT v.id AS video_id,v.title,kc.id AS card_id,kc.title AS card_title,kc.kind,kc.summary,kc.details,kc.tags,kc.keywords,kc.related_card_ids
                FROM series s JOIN videos v ON v.series_id=s.id AND v.deleted_at IS NULL
                LEFT JOIN knowledge_cards kc ON kc.video_id=v.id
                WHERE s.id=:series AND s.workspace_id=:workspace AND s.deleted_at IS NULL
                ORDER BY v.created_at,kc.ordinal"""),
                {"series": series_id, "workspace": self._workspace_id}).mappings().all()
            ai_rows = session.execute(text("""SELECT v.id AS video_id,a.video_id AS ai_video_id,a.title,a.content,a.citations,a.created_at,a.updated_at
                FROM series s JOIN videos v ON v.series_id=s.id AND v.deleted_at IS NULL
                LEFT JOIN ai_summaries a ON a.video_id=v.id AND a.status='ready'
                WHERE s.id=:series AND s.workspace_id=:workspace AND s.deleted_at IS NULL
                ORDER BY v.created_at"""),
                {"series": series_id, "workspace": self._workspace_id}).mappings().all()
            evidence_rows = session.execute(text("""SELECT v.id AS video_id,e.id,e.timestamp_ms,e.text
                FROM series s JOIN videos v ON v.series_id=s.id AND v.deleted_at IS NULL
                LEFT JOIN ai_summary_visual_evidence e ON e.video_id=v.id
                WHERE s.id=:series AND s.workspace_id=:workspace AND s.deleted_at IS NULL
                ORDER BY v.created_at,e.ordinal"""),
                {"series": series_id, "workspace": self._workspace_id}).mappings().all()
        return _assemble_video_assets(series_id, header_rows=header_rows, segment_rows=segment_rows,
            note_rows=note_rows, card_rows=card_rows, ai_rows=ai_rows, evidence_rows=evidence_rows)

    def get_video_assets_by_series(
        self, series_ids: list[str], *, video_ids: list[str] | None = None,
    ) -> dict[str, dict[str, dict[str, object]]]:
        """一次取回多个系列的检索制品，查询数与系列/视频数量无关（固定 6 条）。

        与逐系列调用 `get_series_video_assets` 逐字段一致，行集只按 `series_id`
        分组；供 RAG 签名在一次检索中覆盖整个工作区。传入空列表时零查询，
        没有任何视频的系列返回空映射。`video_ids` 提供时只取这些视频的行
        （增量刷新只变更少量视频时避免整系列放大）。
        """
        if not series_ids:
            return {}
        if video_ids is not None and not video_ids:
            return {series_id: {} for series_id in series_ids}
        params = {"series": list(series_ids), "workspace": self._workspace_id}
        video_filter = ""
        binds = [bindparam("series", expanding=True)]
        if video_ids is not None:
            params["videos"] = list(video_ids)
            video_filter = " AND v.id IN :videos"
            binds.append(bindparam("videos", expanding=True))
        with self._sessions() as session:
            header_rows = session.execute(text(f"""SELECT s.id AS series_id,v.id AS video_id,v.title,v.content_version,
                su.title AS summary_title,su.payload AS summary_payload,
                t.video_id AS transcript_video_id,t.content_version AS transcript_content_version,t.duration_ms
                FROM series s JOIN videos v ON v.series_id=s.id AND v.deleted_at IS NULL
                LEFT JOIN summaries su ON su.video_id=v.id
                LEFT JOIN transcripts t ON t.video_id=v.id
                WHERE s.id IN :series AND s.workspace_id=:workspace AND s.deleted_at IS NULL{video_filter}
                ORDER BY v.created_at""").bindparams(*binds),
                params).mappings().all()
            if not header_rows:
                return {series_id: {} for series_id in series_ids}
            segment_rows = session.execute(text(f"""SELECT s.id AS series_id,g.video_id,g.start_ms,g.end_ms,g.text
                FROM series s JOIN videos v ON v.series_id=s.id AND v.deleted_at IS NULL
                JOIN transcript_segments g ON g.video_id=v.id
                WHERE s.id IN :series AND s.workspace_id=:workspace AND s.deleted_at IS NULL{video_filter}
                ORDER BY v.created_at,g.ordinal""").bindparams(*binds),
                params).mappings().all()
            note_rows = session.execute(text(f"""SELECT s.id AS series_id,v.id AS video_id,v.title,n.id AS note_id,n.title AS note_title,n.content,n.source,n.created_at,n.updated_at
                FROM series s JOIN videos v ON v.series_id=s.id AND v.deleted_at IS NULL
                LEFT JOIN notes n ON n.video_id=v.id AND n.deleted_at IS NULL AND n.source='manual'
                WHERE s.id IN :series AND s.workspace_id=:workspace AND s.deleted_at IS NULL{video_filter}
                ORDER BY v.created_at,n.updated_at DESC""").bindparams(*binds),
                params).mappings().all()
            card_rows = session.execute(text(f"""SELECT s.id AS series_id,v.id AS video_id,v.title,kc.id AS card_id,kc.title AS card_title,kc.kind,kc.summary,kc.details,kc.tags,kc.keywords,kc.related_card_ids
                FROM series s JOIN videos v ON v.series_id=s.id AND v.deleted_at IS NULL
                LEFT JOIN knowledge_cards kc ON kc.video_id=v.id
                WHERE s.id IN :series AND s.workspace_id=:workspace AND s.deleted_at IS NULL{video_filter}
                ORDER BY v.created_at,kc.ordinal""").bindparams(*binds),
                params).mappings().all()
            ai_rows = session.execute(text(f"""SELECT s.id AS series_id,v.id AS video_id,a.video_id AS ai_video_id,a.title,a.content,a.citations,a.created_at,a.updated_at
                FROM series s JOIN videos v ON v.series_id=s.id AND v.deleted_at IS NULL
                LEFT JOIN ai_summaries a ON a.video_id=v.id AND a.status='ready'
                WHERE s.id IN :series AND s.workspace_id=:workspace AND s.deleted_at IS NULL{video_filter}
                ORDER BY v.created_at""").bindparams(*binds),
                params).mappings().all()
            evidence_rows = session.execute(text(f"""SELECT s.id AS series_id,v.id AS video_id,e.id,e.timestamp_ms,e.text
                FROM series s JOIN videos v ON v.series_id=s.id AND v.deleted_at IS NULL
                LEFT JOIN ai_summary_visual_evidence e ON e.video_id=v.id
                WHERE s.id IN :series AND s.workspace_id=:workspace AND s.deleted_at IS NULL{video_filter}
                ORDER BY v.created_at,e.ordinal""").bindparams(*binds),
                params).mappings().all()
        grouped: dict[str, dict[str, list[Any]]] = {
            series_id: {"header": [], "segment": [], "note": [], "card": [], "ai": [], "evidence": []}
            for series_id in series_ids
        }
        for key, rows in (("header", header_rows), ("segment", segment_rows), ("note", note_rows),
            ("card", card_rows), ("ai", ai_rows), ("evidence", evidence_rows)):
            for row in rows:
                grouped.setdefault(row["series_id"], {name: [] for name in
                    ("header", "segment", "note", "card", "ai", "evidence")})[key].append(row)
        return {
            series_id: _assemble_video_assets(series_id, header_rows=rows["header"], segment_rows=rows["segment"],
                note_rows=rows["note"], card_rows=rows["card"], ai_rows=rows["ai"], evidence_rows=rows["evidence"])
            if rows["header"] else {}
            for series_id, rows in grouped.items()
        }

    def get_series_summary_transcript(
        self,
        series_id: str,
        video_ids: list[str] | None = None,
    ) -> dict[str, dict[str, object]]:
        """Batch-read summaries and transcripts in two SELECTs, optionally limited to `video_ids`.

        agent 系列全文上下文只需要总结与转写：header 行（含 payload）每视频
        一行、分片行只取时间与文本，payload 不随分片复制；传入 `video_ids`
        时两条 SQL 都只限定这些视频。总结 DTO 不做章节转写/截图扩展，与
        `get_video_summary_context` 逐字段一致；转写与 `get_video_transcript`
        一致。
        """
        with self._sessions() as session:
            header_rows, segment_rows = self._series_summary_transcript_rows(session, series_id, video_ids)
        return {
            video_id: {"summary": summary, "transcript": transcript}
            for video_id, (summary, transcript) in _summary_transcript_assets(
                series_id, header_rows, segment_rows, expand_chapters=False).items()
        }

    def get_series_summary_contexts(self, series_id: str) -> dict[str, VideoSummaryDTO | None]:
        """Batch-read every visible video's summary payload in one SELECT.

        系列目录重建只需要每个视频的总结 payload 与标题：header 行每视频一行，
        不触碰转写分片，返回 DTO 与 `get_video_summary_context` 逐字段一致。
        """
        with self._sessions() as session:
            header_rows = session.execute(text("""SELECT v.id AS video_id,v.content_version,
                su.title AS summary_title,su.payload AS summary_payload
                FROM series s JOIN videos v ON v.series_id=s.id AND v.deleted_at IS NULL
                LEFT JOIN summaries su ON su.video_id=v.id
                WHERE s.id=:series AND s.workspace_id=:workspace AND s.deleted_at IS NULL
                ORDER BY v.created_at"""),
                {"series": series_id, "workspace": self._workspace_id}).mappings().all()
        contexts: dict[str, VideoSummaryDTO | None] = {}
        for header in header_rows:
            video_id = header["video_id"]
            if header["summary_payload"] is None:
                contexts[video_id] = None
                continue
            observe_video_version(video_id, header["content_version"])
            contexts[video_id] = VideoSummaryDTO(series_id=series_id, video_id=video_id,
                title=header["summary_title"], summary=_json_object(header["summary_payload"]))
        return contexts

    def get_series_notes(self, series_id: str) -> list[VideoNotesDTO] | None:
        """Manual notes of every video in a series, one query; `None` when the series does not exist."""
        with self._sessions() as session:
            rows = session.execute(text("""SELECT v.id AS video_id,v.title AS video_title,n.id AS note_id,n.title AS note_title,n.content,n.source,n.created_at,n.updated_at
                FROM series s LEFT JOIN videos v ON v.series_id=s.id AND v.deleted_at IS NULL
                LEFT JOIN notes n ON n.video_id=v.id AND n.deleted_at IS NULL AND n.source='manual'
                WHERE s.id=:series AND s.workspace_id=:workspace AND s.deleted_at IS NULL
                ORDER BY v.created_at,n.updated_at DESC"""), {"series": series_id, "workspace": self._workspace_id}).mappings().all()
        if not rows:
            return None
        grouped: dict[str, VideoNotesDTO] = {}
        for row in rows:
            if row["note_id"] is None:
                continue
            entry = grouped.setdefault(row["video_id"], VideoNotesDTO(series_id=series_id, video_id=row["video_id"], title=row["video_title"], notes=[]))
            entry.notes.append(VideoNoteDTO(id=row["note_id"], title=row["note_title"], content=row["content"], source=row["source"],
                created_at=row["created_at"].isoformat(), updated_at=row["updated_at"].isoformat()))
        return list(grouped.values())

    def create_video_note(self, series_id: str, video_id: str, *, title: str, content: str, source: str) -> VideoNoteDTO | None:
        if not title.strip() or not content.strip() or source not in {"manual", "agent"}:
            raise ValueError("Invalid note payload.")
        if self.get_video_title(series_id, video_id) is None:
            return None
        note_id, now = new_ulid(), datetime.now(timezone.utc)
        with self._sessions.begin() as session:
            require_execution_lease(session, self._workspace_id)
            session.execute(text("INSERT INTO notes (id,video_id,title,content,source,row_version,created_at,updated_at) VALUES (:id,:video,:title,:content,:source,1,:now,:now)"), {"id": note_id, "video": video_id, "title": title.strip(), "content": content.strip(), "source": source, "now": now})
            _enqueue_outbox_event(
                session,
                workspace_id=self._workspace_id,
                aggregate_type="note",
                aggregate_id=note_id,
                event_type="note_published",
                payload={"video_id": video_id},
                occurred_at=now,
            )
        self._refresh_rag(series_id, video_id)
        return VideoNoteDTO(id=note_id, title=title.strip(), content=content.strip(), source=source, created_at=now.isoformat(), updated_at=now.isoformat())

    def update_video_note(self, series_id: str, video_id: str, note_id: str, *, title: str, content: str) -> VideoNoteDTO | None:
        if not title.strip() or not content.strip() or self.get_video_title(series_id, video_id) is None:
            return None
        now = datetime.now(timezone.utc)
        with self._sessions.begin() as session:
            require_execution_lease(session, self._workspace_id)
            result = session.execute(text("UPDATE notes SET title=:title,content=:content,row_version=row_version+1,updated_at=:now WHERE id=:id AND video_id=:video AND deleted_at IS NULL"), {"id": note_id, "video": video_id, "title": title.strip(), "content": content.strip(), "now": now})
            if result.rowcount != 1:
                return None
            created_at = session.execute(
                text("SELECT created_at FROM notes WHERE id=:id AND video_id=:video AND deleted_at IS NULL"),
                {"id": note_id, "video": video_id},
            ).scalar_one()
            _enqueue_outbox_event(
                session,
                workspace_id=self._workspace_id,
                aggregate_type="note",
                aggregate_id=note_id,
                event_type="note_published",
                payload={"video_id": video_id},
                occurred_at=now,
            )
        self._refresh_rag(series_id, video_id)
        return VideoNoteDTO(id=note_id, title=title.strip(), content=content.strip(), source="manual", created_at=created_at.isoformat(), updated_at=now.isoformat())

    def delete_video_note(self, series_id: str, video_id: str, note_id: str) -> bool | None:
        if self.get_video_title(series_id, video_id) is None:
            return None
        with self._sessions.begin() as session:
            require_execution_lease(session, self._workspace_id)
            result = session.execute(text("UPDATE notes SET deleted_at=:now,row_version=row_version+1 WHERE id=:id AND video_id=:video AND deleted_at IS NULL"), {"id": note_id, "video": video_id, "now": datetime.now(timezone.utc)})
            if result.rowcount == 1:
                self._enqueue_index_change(session, series_id=series_id, video_id=video_id, event_type="note_published")
        changed = result.rowcount == 1
        if changed:
            self._refresh_rag(series_id, video_id)
        return changed

    def _enqueue_index_change(self, session: Session, *, series_id: str, video_id: str | None = None,
        event_type: str = "content_published") -> None:
        _enqueue_outbox_event(session, workspace_id=self._workspace_id,
            aggregate_type="video" if video_id is not None else "series", aggregate_id=video_id or series_id,
            event_type=event_type, payload={"series_id": series_id, "video_id": video_id},
            occurred_at=datetime.now(timezone.utc))

    def save_video_knowledge_cards(self, series_id: str, video_id: str, *, title: str, cards: list[KnowledgeCardDTO]) -> None:
        if self.get_video_title(series_id, video_id) is None:
            raise ValueError("Video does not exist.")
        persisted_ids = _persisted_card_ids(cards)
        with self._sessions.begin() as session:
            require_execution_lease(session, self._workspace_id)
            version = session.execute(text("SELECT content_version FROM videos WHERE id=:video FOR UPDATE"), {"video": video_id}).scalar_one()
            session.execute(text("DELETE FROM knowledge_cards WHERE video_id=:video"), {"video": video_id})
            session.execute(text("DELETE FROM knowledge_card_sets WHERE video_id=:video"), {"video": video_id})
            session.execute(text("INSERT INTO knowledge_card_sets (video_id,content_version,title,status,created_at,updated_at) VALUES (:video,:version,:title,'ready',NOW(),NOW())"), {"video": video_id, "version": version, "title": title})
            if cards:
                # 一次 executemany 写入整批卡片，避免每张卡一次数据库往返。
                session.execute(
                    text("INSERT INTO knowledge_cards (id,video_id,ordinal,title,kind,summary,details,tags,keywords,related_card_ids) VALUES (:id,:video,:ordinal,:title,:kind,:summary,:details,CAST(:tags AS JSON),CAST(:keywords AS JSON),CAST(:related AS JSON))"),
                    [
                        {
                            "id": persisted_ids[card.id],
                            "video": video_id,
                            "ordinal": ordinal,
                            "title": card.title,
                            "kind": card.kind,
                            "summary": card.summary,
                            "details": card.details,
                            "tags": json.dumps(card.tags),
                            "keywords": json.dumps(card.keywords),
                            "related": json.dumps([persisted_ids[related_id] for related_id in card.related_card_ids if related_id in persisted_ids]),
                        }
                        for ordinal, card in enumerate(cards)
                    ],
                )
            _enqueue_outbox_event(
                session,
                workspace_id=self._workspace_id,
                aggregate_type="video_content",
                aggregate_id=video_id,
                event_type="knowledge_cards_published",
                payload={"video_id": video_id},
                occurred_at=datetime.now(timezone.utc),
            )
        self._refresh_rag(series_id, video_id)

    def update_video_summary(self, series_id: str, video_id: str, *, markdown: str) -> VideoSummaryDTO | None:
        current = self._current_payload(series_id, video_id)
        if current is None or current["summary"] is None:
            return None
        parsed = parse_markdown(markdown)
        current["summary"] = {"title": str(parsed.get("title") or current["summary"]["title"]), "markdown": markdown.strip() + "\n", "payload": parsed, "chapters": _chapters_from_summary(parsed)}
        return self._publish_manual_content(series_id, video_id, current, "summary_edit")

    def update_video_transcript(self, series_id: str, video_id: str, *, markdown: str) -> VideoTranscriptDTO | None:
        current = self._current_payload(series_id, video_id)
        if current is None:
            return None
        current["transcript"]["segments"] = [{"start_ms": round(float(item["start_seconds"]) * 1000), "end_ms": round(float(item["end_seconds"]) * 1000), "text": str(item["text"]).strip()} for item in parse_transcript_markdown(markdown)]
        self._publish_manual_content(series_id, video_id, current, "transcript_edit")
        return self.get_video_transcript(series_id, video_id)

    def _publish_manual_content(self, series_id: str, video_id: str, payload: dict[str, Any], operation: str) -> VideoSummaryDTO | None:
        workspace_id = self._workspace_id
        job = self._control.submit_job(workspace_id=workspace_id, resource_type="video", resource_id=video_id, operation=operation, request_payload={"video_id": video_id}, active_key=f"video:{video_id}:{operation}")
        self._content.stage(job_id=job.id, video_id=video_id, payload=payload)
        self._content.publish(job_id=job.id)
        self.clear_generated_artifacts(video_id)
        self._refresh_rag(series_id, video_id)
        return self.get_video_summary(series_id, video_id)

    def publish_generated_content(
        self,
        *,
        series_id: str,
        video_id: str,
        job_id: str,
        worker_id: str,
        lease_token: str,
        payload: dict[str, Any],
    ) -> None:
        """Publish one worker-owned generation result without creating a second job."""

        if self.get_video_title(series_id, video_id) is None:
            raise LookupError(f"video not found '{series_id}/{video_id}'")
        self._content.stage(
            job_id=job_id,
            video_id=video_id,
            payload=payload,
            worker_id=worker_id,
            lease_token=lease_token,
        )
        published = self._content.publish(job_id=job_id, worker_id=worker_id, lease_token=lease_token, finish_job=False)
        observe_video_version(video_id, published.content_version, published=True)
        self.clear_generated_artifacts(video_id)

    def _current_payload(self, series_id: str, video_id: str) -> dict[str, Any] | None:
        with self._sessions() as session:
            source = session.execute(text("""SELECT 1 FROM videos v JOIN series s ON s.id=v.series_id
                WHERE v.id=:video AND v.series_id=:series AND s.workspace_id=:workspace AND v.deleted_at IS NULL"""), {"video": video_id, "series": series_id, "workspace": self._workspace_id}).scalar()
            transcript = session.execute(text("SELECT language,source_type,duration_ms FROM transcripts WHERE video_id=:video"), {"video": video_id}).mappings().first()
            summary = session.execute(text("SELECT title,markdown,payload,content_format_version FROM summaries WHERE video_id=:video"), {"video": video_id}).mappings().first()
            if source is None or transcript is None:
                return None
            segments = session.execute(text("SELECT start_ms,end_ms,text FROM transcript_segments WHERE video_id=:video ORDER BY ordinal"), {"video": video_id}).mappings().all()
        summary_content = None
        if summary is not None:
            payload = _json_object(summary["payload"])
            summary_content = {"title": summary["title"], "markdown": summary["markdown"], "payload": payload,
                "content_format_version": summary["content_format_version"], "chapters": _chapters_from_summary(payload)}
        return {"transcript": {**dict(transcript), "segments": [dict(row) for row in segments]}, "summary": summary_content}

    def _refresh_rag(self, series_id: str, video_id: str) -> None:
        self._rag_source.refresh_video(workspace_id=self._workspace_id, series_id=series_id, video_id=video_id)

    def get_video_mindmap(self, series_id: str, video_id: str) -> VideoMindmapDTO | None:
        with self._sessions() as session:
            row = session.execute(text("""SELECT v.title,m.payload FROM mindmaps m JOIN videos v ON v.id=m.video_id
                JOIN series s ON s.id=v.series_id WHERE m.video_id=:video AND v.series_id=:series AND s.workspace_id=:workspace AND v.deleted_at IS NULL"""), {"video": video_id, "series": series_id, "workspace": self._workspace_id}).mappings().first()
        return None if row is None else VideoMindmapDTO(series_id=series_id, video_id=video_id, title=row["title"], mindmap=_json_object(row["payload"]))

    def get_series_mindmap(self, series_id: str) -> VideoMindmapDTO | None:
        with self._sessions() as session:
            row = session.execute(text("SELECT s.title,m.payload FROM mindmaps m JOIN series s ON s.id=m.series_id WHERE m.series_id=:series AND s.workspace_id=:workspace AND s.deleted_at IS NULL"), {"series": series_id, "workspace": self._workspace_id}).mappings().first()
        return None if row is None else VideoMindmapDTO(series_id=series_id, video_id="", title=row["title"], mindmap=_json_object(row["payload"]))

    def get_series_catalog(self, series_id: str) -> dict[str, object] | None:
        with self._sessions() as session:
            value = session.execute(text("""SELECT c.payload FROM series_catalogs c JOIN series s ON s.id=c.series_id
                WHERE c.series_id=:series AND s.workspace_id=:workspace AND s.deleted_at IS NULL"""), {"series": series_id, "workspace": self._workspace_id}).scalar()
        return None if value is None else _json_object(value)

    def get_rag_documents(self, series_id: str, video_id: str) -> list[dict[str, object]]:
        workspace_id = self._workspace_id
        self._rag_source.refresh_video(workspace_id=workspace_id, series_id=series_id, video_id=video_id)
        with self._sessions() as session:
            rows = session.execute(text("""SELECT c.id,c.text,c.start_ms,c.end_ms,c.note_id,c.card_id,c.metadata,d.source_type,v.title
                FROM rag_chunks c JOIN rag_documents d ON d.id=c.document_id JOIN videos v ON v.id=d.video_id
                JOIN series s ON s.id=v.series_id
                WHERE d.workspace_id=:workspace AND d.series_id=:series AND d.video_id=:video
                AND s.workspace_id=:workspace AND s.deleted_at IS NULL AND v.deleted_at IS NULL
                AND v.content_version=d.source_content_version AND d.state='ready' ORDER BY d.source_type,c.ordinal"""), {"workspace": workspace_id, "series": series_id, "video": video_id}).mappings().all()
        return [{"text": row["text"], "metadata": {**_json_object(row["metadata"]), "doc_id": row["id"], "series_id": series_id, "video_id": video_id, "title": row["title"], "source_type": row["source_type"], "start_seconds": row["start_ms"] / 1000 if row["start_ms"] is not None else None, "end_seconds": row["end_ms"] / 1000 if row["end_ms"] is not None else None, "note_id": row["note_id"] or "", "card_id": row["card_id"] or ""}} for row in rows]


def _chapters_from_summary(summary: dict[str, Any]) -> list[dict[str, Any]]:
    chapters = summary.get("chapters", [])
    if not isinstance(chapters, list):
        return []
    result: list[dict[str, Any]] = []
    for chapter in chapters:
        if not isinstance(chapter, dict):
            continue
        start = chapter.get("start_seconds")
        end = chapter.get("end_seconds")
        result.append(
            {
                "title": str(chapter.get("title") or "Untitled"),
                "start_ms": round(float(start) * 1000) if isinstance(start, (int, float)) else None,
                "end_ms": round(float(end) * 1000) if isinstance(end, (int, float)) else None,
                "body": str(chapter.get("summary") or chapter.get("body") or ""),
                "payload": chapter,
            }
        )
    return result


def _chapter_titles_from_payload(payload: object) -> list[str]:
    """Read chapter titles from a summary payload with the blank-title filtering of the dedicated reader."""
    chapters = _json_object(payload).get("chapters", []) if payload is not None else []
    if not isinstance(chapters, list):
        return []
    return [str(chapter.get("title", "")).strip() for chapter in chapters
        if isinstance(chapter, dict) and str(chapter.get("title", "")).strip()]


def _tools_from_video_row(video: Any, *, series_id: str, video_id: str, media_preview_enabled: bool) -> VideoWorkspaceToolsDTO:
    """Build the workspace tool states from the shared presence-probe row projection."""
    has_summary, has_transcript = bool(video["has_summary"]), bool(video["has_transcript"])
    has_ai_summary = bool(video["has_ai_summary"])
    has_cards, has_mindmap = bool(video["has_cards"]), bool(video["has_mindmap"])
    has_study_plan, has_courseware = bool(video["has_study_plan"]), bool(video["has_courseware"])
    if has_summary or has_transcript:
        observe_video_version(video_id, video["content_version"])
    has_source = bool(video["has_media_object"] or video["has_external"])
    is_audio_only = video["source_kind"] == "audio" or str(video["media_type"] or "").lower().startswith("audio/") or any(
        candidate and Path(str(candidate)).suffix.lower() in AUDIO_SUFFIXES
        for candidate in (video["blob_key"], video["external_path"]))
    has_media = media_preview_enabled and has_source
    if has_courseware:
        courseware_available = True
        courseware_status = "ready"
    elif is_audio_only:
        courseware_available = False
        courseware_status = "audio_only"
    elif has_source:
        courseware_available = True
        courseware_status = "available"
    elif has_summary or has_transcript:
        courseware_available = False
        courseware_status = "source_released"
    else:
        courseware_available = False
        courseware_status = "blocked"
    ready = lambda value: "ready" if value else "pending"
    return VideoWorkspaceToolsDTO(series_id=series_id, video_id=video_id, overview=WorkspaceToolDTO(id="overview", title="AI整理逐字稿", available=True, generated=has_summary, status=ready(has_summary)), ai_summary=WorkspaceToolDTO(id="ai-summary", title="AI概括", available=True, generated=has_ai_summary, status=ready(has_ai_summary)), knowledge_cards=WorkspaceToolDTO(id="knowledge-cards", title="知识卡片", available=has_summary, generated=has_cards, status="ready" if has_cards else ("available" if has_summary else "blocked")), mindmap=WorkspaceToolDTO(id="mindmap", title="思维导图", available=has_summary, generated=has_mindmap, status="ready" if has_mindmap else ("available" if has_summary else "blocked")), notes=WorkspaceToolDTO(id="notes", title="笔记", available=True, generated=bool(video["has_notes"]), status="ready"), preview=WorkspaceToolDTO(id="preview", title="视频预览", available=has_media, generated=has_media, status="ready" if has_media else "unavailable", preview_url=f"/api/videos/{series_id}/{video_id}/preview" if has_media else None, subtitle_url=f"/api/videos/{series_id}/{video_id}/subtitles.vtt" if has_transcript else None), ai_todo="继续生成可用内容。", study_plan=WorkspaceToolDTO(id="study-plan", title="学习计划", available=has_summary, generated=has_study_plan, status="ready" if has_study_plan else ("available" if has_summary else "blocked")), courseware=WorkspaceToolDTO(id="courseware", title="视频课件", available=courseware_available, generated=has_courseware, status=courseware_status))


class StudyPlanChangedError(RuntimeError):
    """勾选进度时页面上的计划已被重新生成。"""


def _clear_deleted_video_content(session: Session, *, video_id: str) -> None:
    """清除软删除视频的遗留内容，使重新导入从未下载状态开始。"""

    for table in (
        "ai_summary_visual_evidence",
        "ai_summaries",
        "notes",
        "mindmaps",
        "study_plans",
        "courseware_decks",
        "knowledge_cards",
        "knowledge_card_sets",
        "summary_chapters",
        "summaries",
        "transcript_segments",
        "transcripts",
        "video_content_state",
        "job_content_staging",
        "external_media_references",
        "media_objects",
        "artifacts",
    ):
        session.execute(text(f"DELETE FROM {table} WHERE video_id=:video"), {"video": video_id})


def _enqueue_outbox_event(
    session: Session,
    *,
    workspace_id: str,
    aggregate_type: str,
    aggregate_id: str,
    event_type: str,
    payload: dict[str, Any],
    occurred_at: datetime,
) -> None:
    if not workspace_id.strip():
        raise ValueError("Outbox events require a workspace_id.")
    session.add(
        OutboxEvent(
            id=new_ulid(),
            workspace_id=workspace_id,
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            event_type=event_type,
            payload=payload,
            occurred_at=occurred_at,
            attempt_count=0,
        )
    )


def _persisted_card_ids(cards: list[KnowledgeCardDTO]) -> dict[str, str]:
    """把模型输出的局部卡片 ID 映射为全局可索引的数据库 ID。"""

    source_ids = [card.id for card in cards]
    if any(not source_id for source_id in source_ids):
        raise ValueError("Generated knowledge cards must include non-empty source IDs.")
    if len(set(source_ids)) != len(source_ids):
        raise ValueError("Generated knowledge card source IDs must be unique within a response.")
    return {source_id: new_ulid() for source_id in source_ids}


def _linked_video_from_payload(item: dict[str, object]) -> LinkedVideo:
    source_id = str(item.get("source_id") or item.get("bvid") or "").strip()
    item_index = int(item.get("item_index") or item.get("page") or 1)
    return LinkedVideo(
        source_id=source_id,
        item_index=item_index,
        title=str(item.get("title") or ""),
        cover_url=str(item.get("cover_url") or ""),
        duration_seconds=int(item.get("duration_seconds") or 0),
        source_url=str(item.get("source_url") or ""),
        provider=str(item.get("provider") or "bilibili"),
        download_key=str(item.get("download_key") or ""),
    )


def _linked_video_sources(payload: object) -> dict[str, LinkedVideo]:
    if payload is None:
        return {}
    sources = [_linked_video_from_payload(item) for item in _json_object(payload).get("videos", [])]
    return {source.video_id: source for source in sources}


def _json_object(value: object) -> dict[str, Any]:
    decoded = json.loads(value) if isinstance(value, str) else value
    if not isinstance(decoded, dict):
        raise ValueError("Expected a JSON object in the SQL content store.")
    return decoded


def _json_list(value: object) -> list[str]:
    decoded = json.loads(value) if isinstance(value, str) else value
    if not isinstance(decoded, list) or not all(isinstance(item, str) for item in decoded):
        raise ValueError("Expected a JSON string array in the SQL content store.")
    return decoded


def _json_list_of_objects(value: object) -> list[dict[str, Any]]:
    decoded = json.loads(value) if isinstance(value, str) else value
    if not isinstance(decoded, list) or not all(isinstance(item, dict) for item in decoded):
        raise ValueError("Expected a JSON object array in the SQL content store.")
    return decoded


def _attach_chapter_transcript(
    summary: dict[str, Any],
    transcript_segments: list[dict[str, Any]],
) -> dict[str, Any]:
    """Restore per-chapter transcript expansion from current SQL transcript rows."""

    chapters = summary.get("chapters")
    if not isinstance(chapters, list):
        return summary

    assigned_segments: list[list[dict[str, Any]]] = [[] for _ in chapters]
    ranges = [
        (_as_optional_seconds(chapter.get("start_seconds")), _as_optional_seconds(chapter.get("end_seconds")))
        if isinstance(chapter, dict) else (None, None)
        for chapter in chapters
    ]
    for segment in transcript_segments:
        for index, (start, end) in enumerate(ranges):
            if start is not None and end is not None and start <= segment["start_seconds"] < end:
                assigned_segments[index].append(segment)
                break

    enriched_chapters: list[object] = []
    for index, chapter in enumerate(chapters):
        if not isinstance(chapter, dict):
            enriched_chapters.append(chapter)
            continue
        enriched_chapters.append({**chapter, "transcript_segments": assigned_segments[index]})
    return {**summary, "chapters": enriched_chapters}


def _attach_chapter_image_urls(
    summary: dict[str, Any],
    *,
    series_id: str,
    video_id: str,
) -> dict[str, Any]:
    """为已生成的章节截图补齐前端可直接读取的 API 地址。"""

    chapters = summary.get("chapters")
    if not isinstance(chapters, list):
        return summary

    enriched_chapters: list[object] = []
    for chapter in chapters:
        if not isinstance(chapter, dict):
            enriched_chapters.append(chapter)
            continue
        image_filename = chapter.get("image_filename")
        if (
            not isinstance(image_filename, str)
            or Path(image_filename).name != image_filename
            or Path(image_filename).suffix.lower() != ".jpg"
        ):
            enriched_chapters.append(chapter)
            continue
        enriched_chapters.append(
            {
                **chapter,
                "image_url": (
                    f"/api/videos/{quote(series_id, safe='')}/{quote(video_id, safe='')}"
                    f"/screenshots/{quote(image_filename, safe='')}"
                ),
            }
        )
    return {**summary, "chapters": enriched_chapters}


def _assemble_video_assets(
    series_id: str,
    *,
    header_rows: list[Any],
    segment_rows: list[Any],
    note_rows: list[Any],
    card_rows: list[Any],
    ai_rows: list[Any],
    evidence_rows: list[Any],
) -> dict[str, dict[str, object]]:
    """把已按系列取回的行集装配为逐视频检索制品（单系列与多系列读取共用）。"""
    assets = {
        video_id: {"summary": summary, "transcript": transcript,
            # 每个可见视频都带齐全部键：缺失制品与逐视频读取器一致地返回 None，
            # 避免调用方按视频是否存在某类制品去猜测键是否存在。
            "notes": None, "knowledge_cards": None,
            "visual_evidence": None, "ai_summary": None, "ai_summary_visual_evidence": None}
        for video_id, (summary, transcript) in _summary_transcript_assets(series_id, header_rows, segment_rows).items()
    }
    notes: dict[str, list[Any]] = {}
    for row in note_rows:
        notes.setdefault(row["video_id"], []).append(row)
    for video_id, rows in notes.items():
        assets.setdefault(video_id, {})["notes"] = VideoNotesDTO(series_id=series_id, video_id=video_id,
            title=rows[0]["title"], notes=[VideoNoteDTO(id=row["note_id"], title=row["note_title"], content=row["content"],
                source=row["source"], created_at=row["created_at"].isoformat(), updated_at=row["updated_at"].isoformat())
                for row in rows if row["note_id"] is not None])
    cards: dict[str, list[Any]] = {}
    for row in card_rows:
        cards.setdefault(row["video_id"], []).append(row)
    for video_id, rows in cards.items():
        assets.setdefault(video_id, {})["knowledge_cards"] = VideoKnowledgeCardsDTO(series_id=series_id, video_id=video_id,
            title=rows[0]["title"], cards=[KnowledgeCardDTO(id=row["card_id"], title=row["card_title"], kind=row["kind"],
                summary=row["summary"], details=row["details"], tags=_json_list(row["tags"]),
                keywords=_json_list(row["keywords"]), related_card_ids=_json_list(row["related_card_ids"]))
                for row in rows if row["card_id"] is not None])
    ai_summaries: dict[str, Any] = {}
    for row in ai_rows:
        if row["ai_video_id"] is not None:
            ai_summaries[row["video_id"]] = row
    for video_id, row in ai_summaries.items():
        assets.setdefault(video_id, {})["ai_summary"] = VideoAiSummaryDTO(series_id=series_id, video_id=video_id,
            title=row["title"], content=row["content"], created_at=row["created_at"].isoformat(),
            updated_at=row["updated_at"].isoformat(),
            citations=[CitationReference.model_validate(item) for item in _json_list_of_objects(row["citations"])])
    evidence: dict[str, list[Any]] = {}
    for row in evidence_rows:
        evidence.setdefault(row["video_id"], []).append(row)
    for video_id, rows in evidence.items():
        assets.setdefault(video_id, {})["ai_summary_visual_evidence"] = VideoAiSummaryVisualEvidenceDTO(
            series_id=series_id, video_id=video_id,
            frames=[AiSummaryVisualEvidenceDTO(timestamp_seconds=row["timestamp_ms"] / 1000, text=row["text"])
                for row in rows if row["id"] is not None])
    return assets


def _summary_transcript_assets(
    series_id: str,
    header_rows: list[Any],
    segment_rows: list[Any],
    *,
    expand_chapters: bool = True,
) -> dict[str, tuple[VideoSummaryDTO | None, VideoTranscriptDTO | None]]:
    """把 header/分片行装配为逐视频的总结与转写 DTO，口径与逐视频读取器一致。

    `expand_chapters=False` 时总结保持原始 payload（不做章节转写/截图扩展），
    与 `get_video_summary_context` 一致，供只消费 payload 字段的调用方使用。
    """
    segments_by_video: dict[str, list[dict[str, object]]] = {}
    for row in segment_rows:
        if row["start_ms"] is None:
            continue
        segments_by_video.setdefault(row["video_id"], []).append(
            {"start_seconds": row["start_ms"] / 1000, "end_seconds": row["end_ms"] / 1000, "text": row["text"]})
    assets: dict[str, tuple[VideoSummaryDTO | None, VideoTranscriptDTO | None]] = {}
    for header in header_rows:
        video_id = header["video_id"]
        segments = segments_by_video.get(video_id, [])
        summary = transcript = None
        if header["summary_payload"] is not None:
            observe_video_version(video_id, header["content_version"])
            payload = _json_object(header["summary_payload"])
            if expand_chapters:
                payload = _attach_chapter_image_urls(
                    _attach_chapter_transcript(payload, segments),
                    series_id=series_id, video_id=video_id)
            summary = VideoSummaryDTO(series_id=series_id, video_id=video_id, title=header["summary_title"],
                summary=payload)
        if header["transcript_video_id"] is not None:
            # 与 get_video_transcript 一致：转写按 transcripts.content_version 观察。
            observe_video_version(video_id, header["transcript_content_version"])
            transcript = VideoTranscriptDTO(series_id=series_id, video_id=video_id, title=header["title"],
                duration_seconds=(header["duration_ms"] / 1000 if header["duration_ms"] is not None else None),
                segments=[TranscriptSegmentDTO(start_seconds=item["start_seconds"], end_seconds=item["end_seconds"], text=item["text"]) for item in segments])
        assets[video_id] = (summary, transcript)
    return assets


def _as_optional_seconds(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _sha256_path(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1_048_576):
            digest.update(chunk)
    return digest.hexdigest()
