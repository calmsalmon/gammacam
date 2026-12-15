"""Centralized user-request router (deterministic, no shell, no LLM).

Parses plain-English requests into typed :class:`Intent` objects and
dispatches them to :class:`SecuritySystem` subsystems.  Ambiguous
requests return a clarification response instead of guessing.
User text is only ever parsed as data — never executed.
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta
from pathlib import Path

from storage.models import SearchFilters
from unified.exceptions import ClarificationNeeded
from unified.models import Intent, IntentKind, RouterResponse
from unified.system import SecuritySystem

__all__ = ["RequestRouter", "parse_intent"]

logger = logging.getLogger(__name__)

_CAMERA_RE = re.compile(r"camera[\s_]*(\d+)", re.IGNORECASE)
_ID_RE = re.compile(r"\b([0-9a-f]{12,32})\b", re.IGNORECASE)
_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_MONTHS = {
    m.lower(): i + 1
    for i, m in enumerate(
        [
            "January", "February", "March", "April", "May", "June",
            "July", "August", "September", "October", "November",
            "December",
        ]
    )
}
_MONTH_DAY_RE = re.compile(
    r"\b(" + "|".join(_MONTHS) + r")\s+(\d{1,2})\b", re.IGNORECASE
)
_CLASS_WORDS = {
    "person": "person",
    "people": "person",
    "vehicle": "vehicle",
    "car": "car",
    "truck": "truck",
    "package": "package",
    "box": "box",
}


def parse_intent(text: str, today: date | None = None) -> Intent:
    """Parse one user request into a typed intent.

    Args:
        text: Raw user request.
        today: Reference date for today/yesterday (tests inject).

    Returns:
        Intent: Parsed intent (``needs_clarification`` when ambiguous).
    """
    reference = today or date.today()
    lowered = text.lower()
    camera_match = _CAMERA_RE.search(text)
    camera_id = f"camera_{camera_match.group(1)}" if camera_match else ""
    id_match = _ID_RE.search(text)
    recording_id = id_match.group(1).lower() if id_match else ""
    class_name = ""
    for word, canonical in _CLASS_WORDS.items():
        if re.search(rf"\b{word}\b", lowered):
            class_name = canonical
            break
    date_from, date_to, date_label = _resolve_dates(text, reference)

    destination = ""
    dest_match = re.search(r"(?:to|as)\s+(\S+\.(?:mkv|mp4|avi|mov))", lowered)
    if dest_match:
        destination = dest_match.group(1)
    path_match = re.search(
        r"(\S+\.(?:mp4|mkv|avi|mov|webm|m4v))", lowered
    )
    upload_path = ""
    if any(w in lowered for w in ("upload", "ingest", "import", "analyze this")):
        if path_match:
            upload_path = path_match.group(1)

    kind = _classify_kind(lowered)
    intent = Intent(
        kind=kind,
        raw=text,
        camera_id=camera_id,
        recording_id=recording_id,
        class_name=class_name,
        date_label=date_label,
        date_from=date_from,
        date_to=date_to,
        destination=destination,
        path=upload_path,
    )
    return _apply_clarification(intent)


def _resolve_dates(
    text: str, reference: date
) -> tuple[str, str, str]:
    """Resolve today/yesterday/ISO/month-day mentions to bounds.

    Args:
        text: Raw request.
        reference: Today for relative resolution.

    Returns:
        tuple[str, str, str]: (from, to, label) ISO bounds.
    """
    lowered = text.lower()
    iso_match = _DATE_RE.search(text)
    target: date | None = None
    label = ""
    if "yesterday" in lowered:
        target = reference - timedelta(days=1)
        label = "yesterday"
    elif "today" in lowered:
        target = reference
        label = "today"
    elif iso_match:
        try:
            target = date.fromisoformat(iso_match.group(1))
            label = iso_match.group(1)
        except ValueError:
            target = None
    if target is None:
        month_match = _MONTH_DAY_RE.search(text)
        if month_match:
            month = _MONTHS[month_match.group(1).lower()]
            day = int(month_match.group(2))
            try:
                target = date(reference.year, month, day)
                label = target.isoformat()
            except ValueError:
                target = None
    if target is None:
        return "", "", ""
    start = datetime.combine(target, datetime.min.time()).isoformat()
    end = datetime.combine(target, datetime.max.time()).isoformat()
    return start, end, label


def _classify_kind(lowered: str) -> IntentKind:
    """Map request wording to an intent kind.

    Args:
        lowered: Lowercased request.

    Returns:
        IntentKind: The routed kind.
    """
    if any(w in lowered for w in ("upload", "ingest", "import")):
        return IntentKind.UPLOAD
    if "analyze" in lowered or "analyse" in lowered or "detect" in lowered:
        return IntentKind.ANALYZE
    if any(w in lowered for w in ("export", "download")):
        return IntentKind.EXPORT
    if any(w in lowered for w in ("play", "watch", "show me the video")):
        return IntentKind.PLAY
    if "event" in lowered:
        return IntentKind.EVENTS
    if any(w in lowered for w in ("health", "status")):
        return IntentKind.HEALTH
    if any(
        w in lowered
        for w in ("find", "search", "show", "list", "get", "look for")
    ):
        return IntentKind.SEARCH
    return IntentKind.UNKNOWN


def _apply_clarification(intent: Intent) -> Intent:
    """Flag intents that need user clarification before execution.

    Args:
        intent: Parsed intent.

    Returns:
        Intent: Possibly flagged with a question.
    """
    if intent.kind is IntentKind.UNKNOWN:
        return Intent(
            kind=intent.kind, raw=intent.raw,
            needs_clarification=True,
            question=(
                "I could not tell what you would like me to do. Try: "
                "'find recordings from camera 1 yesterday', "
                "'export recording <id> to clip.mkv', "
                "'analyze recording <id>', or 'system health'."
            ),
        )
    if intent.kind in (IntentKind.EXPORT, IntentKind.PLAY, IntentKind.ANALYZE):
        if not intent.recording_id and not (
            intent.date_label or intent.camera_id or intent.class_name
        ):
            return Intent(
                kind=intent.kind, raw=intent.raw,
                camera_id=intent.camera_id, class_name=intent.class_name,
                needs_clarification=True,
                question=(
                    "Which recording? Provide a recording id, or filter "
                    "by camera/date/class (e.g. 'export the recording "
                    "from camera 1 yesterday to clip.mkv')."
                ),
            )
    if intent.kind is IntentKind.UPLOAD and not intent.path:
        return Intent(
            kind=intent.kind, raw=intent.raw, needs_clarification=True,
            question="Which video file should I ingest? Include its path.",
        )
    if intent.kind is IntentKind.SEARCH and not (
        intent.camera_id or intent.class_name or intent.date_label
        or intent.recording_id
    ):
        return Intent(
            kind=intent.kind, raw=intent.raw, needs_clarification=True,
            question=(
                "Search by what? Try a camera ('camera 1'), a date "
                "('yesterday'), or a class ('person', 'vehicle')."
            ),
        )
    return intent


class RequestRouter:
    """Routes parsed intents to SecuritySystem subsystems.

    Args:
        system: Unified facade.
    """

    def __init__(self, system: SecuritySystem) -> None:
        self._system = system

    def handle(self, text: str) -> RouterResponse:
        """Parse and execute one user request.

        Args:
            text: Natural-language request.

        Returns:
            RouterResponse: Clarification when ambiguous, otherwise
                the executed operation's structured result.
        """
        intent = parse_intent(text)
        if intent.needs_clarification:
            return RouterResponse(
                kind=IntentKind.CLARIFY,
                ok=False,
                message=intent.question,
                payload={"question": intent.question},
            )
        handler = {
            IntentKind.SEARCH: self._handle_search,
            IntentKind.EXPORT: self._handle_export,
            IntentKind.PLAY: self._handle_play,
            IntentKind.ANALYZE: self._handle_analyze,
            IntentKind.UPLOAD: self._handle_upload,
            IntentKind.EVENTS: self._handle_events,
            IntentKind.HEALTH: self._handle_health,
        }.get(intent.kind)
        if handler is None:
            return RouterResponse(
                kind=intent.kind, ok=False,
                message=f"Unsupported request: {text!r}",
            )
        try:
            return handler(intent)
        except ClarificationNeeded:
            raise
        except Exception as err:  # noqa: BLE001 - router reports, never crashes
            logger.exception("Router execution failed for %r", text)
            return RouterResponse(
                kind=intent.kind, ok=False, message=f"Failed: {err}"
            )

    # -- Handlers -----------------------------------------------------------------

    def _handle_search(self, intent: Intent) -> RouterResponse:
        filters = SearchFilters(
            recording_id_contains=intent.recording_id,
            date_from=intent.date_from,
            date_to=intent.date_to,
            camera_id=intent.camera_id,
            tags=(
                (f"{intent.class_name}_detected",)
                if intent.class_name in ("person", "vehicle", "car", "truck")
                else ()
            ),
        )
        result = self._system.search(filters)
        return RouterResponse(
            kind=intent.kind,
            ok=True,
            message=f"{result.total} recording(s) matched",
            recording_ids=tuple(r.recording_id for r in result.items),
            payload={"total": result.total},
        )

    def _resolve_single(self, intent: Intent) -> str:
        """Resolve an intent to exactly one recording id.

        Args:
            intent: Parsed intent with id or filters.

        Returns:
            str: The single matching recording id.

        Raises:
            ClarificationNeeded: When zero or multiple match.
        """
        if intent.recording_id:
            match = self._system.search(
                SearchFilters(
                    recording_id_contains=intent.recording_id
                )
            )
            if match.total == 1:
                return match.items[0].recording_id
            if match.total == 0:
                raise ClarificationNeeded(
                    f"No recording matches id {intent.recording_id!r}."
                )
        filters = SearchFilters(
            date_from=intent.date_from,
            date_to=intent.date_to,
            camera_id=intent.camera_id,
            tags=(
                (f"{intent.class_name}_detected",)
                if intent.class_name
                else ()
            ),
        )
        result = self._system.search(filters)
        if result.total == 1:
            return result.items[0].recording_id
        if result.total == 0:
            raise ClarificationNeeded(
                "No recordings match those criteria."
            )
        raise ClarificationNeeded(
            f"{result.total} recordings match; specify a recording id "
            "to disambiguate."
        )

    def _handle_export(self, intent: Intent) -> RouterResponse:
        try:
            recording_id = self._resolve_single(intent)
        except ClarificationNeeded as err:
            return RouterResponse(
                kind=intent.kind, ok=False, message=err.question,
                payload={"question": err.question},
            )
        destination = Path(
            intent.destination or f"{recording_id[:12]}.mkv"
        )
        result = self._system.export(recording_id, destination)
        return RouterResponse(
            kind=intent.kind,
            ok=result.is_success,
            message=(
                f"Exported to {result.destination}"
                if result.is_success
                else f"Export failed: {result.error}"
            ),
            recording_ids=(recording_id,),
            destination=result.destination,
        )

    def _handle_play(self, intent: Intent) -> RouterResponse:
        try:
            recording_id = self._resolve_single(intent)
        except ClarificationNeeded as err:
            return RouterResponse(
                kind=intent.kind, ok=False, message=err.question,
                payload={"question": err.question},
            )
        status = self._system.play(recording_id)
        return RouterResponse(
            kind=intent.kind,
            ok=status.message == "completed",
            message=f"Playback {status.message}: {status.frames_shown} frames",
            recording_ids=(recording_id,),
        )

    def _handle_analyze(self, intent: Intent) -> RouterResponse:
        try:
            recording_id = self._resolve_single(intent)
        except ClarificationNeeded as err:
            return RouterResponse(
                kind=intent.kind, ok=False, message=err.question,
                payload={"question": err.question},
            )
        report = self._system.analyze(recording_id)
        return RouterResponse(
            kind=intent.kind,
            ok=report.success,
            message=(
                f"{report.detections} detections, {report.events} events "
                f"over {report.frames_processed} frames"
                if report.success
                else f"Analysis failed: {report.error}"
            ),
            recording_ids=(recording_id,),
            report=report,
        )

    def _handle_upload(self, intent: Intent) -> RouterResponse:
        result = self._system.ingest_upload(Path(intent.path))
        return RouterResponse(
            kind=intent.kind,
            ok=result.success,
            message=(
                f"Ingested as recording {result.recording_id[:12]}"
                if result.success
                else f"Ingestion failed: {result.error}"
            ),
            recording_ids=(result.recording_id,) if result.success else (),
            destination=result.encrypted_path,
        )

    def _handle_events(self, intent: Intent) -> RouterResponse:
        rows = self._system.search_detections(
            class_name=intent.class_name,
            camera_id=intent.camera_id,
            kind="event",
        )
        return RouterResponse(
            kind=intent.kind,
            ok=True,
            message=f"{len(rows)} event(s) stored",
            recording_ids=tuple(
                sorted({str(r["recording_id"]) for r in rows})
            ),
            payload={"events": len(rows)},
        )

    def _handle_health(self, intent: Intent) -> RouterResponse:
        health = self._system.health()
        return RouterResponse(
            kind=intent.kind,
            ok=True,
            message=(
                f"vault={'unlocked' if health.vault_unlocked else 'locked'}, "
                f"recordings={health.recordings_indexed}, "
                f"detections={health.detections_stored}, "
                f"cameras={health.cameras_registered}"
            ),
            payload={
                "vault_unlocked": health.vault_unlocked,
                "recordings_indexed": health.recordings_indexed,
                "detections_stored": health.detections_stored,
                "cameras_registered": health.cameras_registered,
                "ffmpeg_available": health.ffmpeg_available,
                "models_available": health.models_available,
                "notes": list(health.notes),
            },
        )
