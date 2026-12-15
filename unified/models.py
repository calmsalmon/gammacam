"""Shared result models for the unified system."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

__all__ = [
    "AnalysisReport",
    "IngestResult",
    "Intent",
    "IntentKind",
    "ProbeInfo",
    "RouterResponse",
    "SystemHealth",
]


class IntentKind(StrEnum):
    """Routable user-intent kinds."""

    SEARCH = "search"
    EXPORT = "export"
    PLAY = "play"
    ANALYZE = "analyze"
    UPLOAD = "upload"
    EVENTS = "events"
    HEALTH = "health"
    CLARIFY = "clarify"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class ProbeInfo:
    """Probed properties of a user-supplied video file.

    Attributes:
        path: Source path.
        width: Frame width (0 when unknown).
        height: Frame height.
        fps: Frame rate (0 when unknown).
        frame_count: Frame count (0 when unknown — container headers
            for streamed formats are unreliable).
        duration_seconds: Duration from frame count/fps.
        codec: Container/codec hint (file suffix).
        size_bytes: File size.
    """

    path: Path
    width: int = 0
    height: int = 0
    fps: float = 0.0
    frame_count: int = 0
    duration_seconds: float = 0.0
    codec: str = ""
    size_bytes: int = 0


@dataclass(frozen=True, slots=True)
class IngestResult:
    """Outcome of ingesting one uploaded video.

    Attributes:
        success: Whether the video was encrypted + indexed.
        recording_id: Vault recording id on success.
        encrypted_path: Vault ``.enc`` path on success.
        probe: Probed source properties.
        error: Failure detail, or ``None`` on success.
    """

    success: bool
    recording_id: str = ""
    encrypted_path: Path | None = None
    probe: ProbeInfo | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class AnalysisReport:
    """Detection analysis outcome for one recording.

    Attributes:
        recording_id: Analyzed recording.
        camera_id: Originating camera (empty for uploads).
        source: ``camera_N`` or ``upload``.
        frames_processed: Frames run through detection.
        detections: Detection rows stored.
        events: Event rows stored.
        classes_seen: Distinct classes observed.
        event_types: Distinct event types emitted.
        error: Failure detail, or ``None`` on success.
    """

    recording_id: str
    camera_id: str = ""
    source: str = ""
    frames_processed: int = 0
    detections: int = 0
    events: int = 0
    classes_seen: tuple[str, ...] = ()
    event_types: tuple[str, ...] = ()
    error: str | None = None

    @property
    def success(self) -> bool:
        """Return True when analysis completed without error."""
        return self.error is None


@dataclass(frozen=True, slots=True)
class Intent:
    """A parsed user request, before execution.

    Attributes:
        kind: Routing target.
        raw: Original user text.
        camera_id: ``camera_N`` when mentioned.
        recording_id: Explicit recording id/prefix when mentioned.
        class_name: Object class filter (person/vehicle/...).
        date_label: ``today|yesterday|YYYY-MM-DD`` when parsed.
        date_from: Inclusive lower bound when resolved.
        date_to: Inclusive upper bound when resolved.
        destination: Export destination path when mentioned.
        path: Upload source path when mentioned.
        needs_clarification: True when ambiguous (see ``question``).
        question: Clarification question for the user.
    """

    kind: IntentKind
    raw: str
    camera_id: str = ""
    recording_id: str = ""
    class_name: str = ""
    date_label: str = ""
    date_from: str = ""
    date_to: str = ""
    destination: str = ""
    path: str = ""
    needs_clarification: bool = False
    question: str = ""


@dataclass(frozen=True, slots=True)
class RouterResponse:
    """Structured response to one routed request.

    Attributes:
        kind: The intent that was executed.
        ok: Whether execution succeeded.
        message: Human-readable summary.
        recording_ids: Matching recording ids (search/export/play).
        destination: Export destination when applicable.
        report: Analysis report when applicable.
        payload: Extra structured details (health/events/...).
    """

    kind: IntentKind
    ok: bool
    message: str
    recording_ids: tuple[str, ...] = ()
    destination: Path | None = None
    report: AnalysisReport | None = None
    payload: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SystemHealth:
    """Subsystem health snapshot.

    Attributes:
        vault_unlocked: Whether the vault is unlocked.
        recordings_indexed: Indexed recording count.
        detections_stored: Stored detection rows.
        cameras_registered: Registered camera count.
        cameras_streaming: Currently streaming cameras.
        ffmpeg_available: Whether an encoder/decoder exists.
        models_available: Whether local YOLO weights exist.
        notes: Human-readable caveats.
    """

    vault_unlocked: bool
    recordings_indexed: int
    detections_stored: int
    cameras_registered: int
    cameras_streaming: int
    ffmpeg_available: bool
    models_available: bool
    notes: tuple[str, ...] = ()
