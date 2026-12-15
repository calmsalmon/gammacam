"""Unified security platform: ingestion, detection, routing, facade.

Importing this package touches no hardware, opens no vault, and
starts no processing.  Subsystems (vault encryption, SQLite index,
multi-camera streaming, CV detection/tracking/events, playback,
export) are composed by :class:`SecuritySystem`; user requests are
interpreted by :class:`RequestRouter` and dispatched to it.
"""

from __future__ import annotations

from unified.detection_adapter import DetectionAdapter
from unified.exceptions import (
    ClarificationNeeded,
    IngestionError,
    RequestError,
    UnifiedError,
)
from unified.ingestion import IngestionPipeline, probe_video
from unified.models import (
    AnalysisReport,
    IngestResult,
    Intent,
    IntentKind,
    ProbeInfo,
    RouterResponse,
    SystemHealth,
)
from unified.router import RequestRouter, parse_intent
from unified.system import SecuritySystem

__all__ = [
    "AnalysisReport",
    "ClarificationNeeded",
    "DetectionAdapter",
    "IngestResult",
    "IngestionError",
    "IngestionPipeline",
    "Intent",
    "IntentKind",
    "ProbeInfo",
    "RequestError",
    "RequestRouter",
    "RouterResponse",
    "SecuritySystem",
    "SystemHealth",
    "UnifiedError",
    "parse_intent",
    "probe_video",
]
