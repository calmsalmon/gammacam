"""Central multi-camera stream manager.

One worker context per camera: transport producer thread → bounded
queue → recording consumer (existing vault pipeline) + detection
sink tee.  Cameras are fully independent: one disconnects, stalls,
or is stopped without touching the others.  Reconnection uses
bounded exponential backoff per camera.

Recording integrity: while a recording session is active the queue
applies *backpressure* (producer blocks) instead of dropping —
recorded data is never silently discarded.  When no session is
active, live blocks are dropped-oldest and counted separately
(``frames_dropped`` = live/processing drops, never recording loss).
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable
from pathlib import Path

from multicam.exceptions import CameraNotRegisteredError, StreamError, TransportError
from multicam.models import (
    CameraContext,
    ConnectionState,
    DetectionEvent,
    RecordingSessionResult,
    StreamHealth,
    StreamState,
)
from multicam.registry import CameraRegistry
from multicam.transport import CameraTransport

__all__ = ["DetectionSink", "StreamManager"]

logger = logging.getLogger(__name__)

DetectionSink = Callable[[str, bytes], list[DetectionEvent] | None]


class _CameraWorker:
    """Owns one camera's threads, queue, and context."""

    def __init__(
        self,
        context: CameraContext,
        transport: CameraTransport,
        queue_size: int,
        sink: DetectionSink | None,
    ) -> None:
        self.context = context
        self.transport = transport
        self.queue: queue.Queue[bytes] = queue.Queue(maxsize=queue_size)
        self.sink = sink
        self.stop_event = threading.Event()
        self.recording_active = threading.Event()
        self.thread: threading.Thread | None = None
        self.started_at = 0.0
        self.events: list[DetectionEvent] = []
        self.events_lock = threading.Lock()

    @property
    def camera_id(self) -> str:
        return self.context.descriptor.camera_id


class StreamManager:
    """Coordinates all camera streams and their recording sessions.

    Args:
        registry: Camera registry (identities).
        vault_factory: ``(camera_id) -> VaultManager`` for recording
            sessions (one instance per camera for lock isolation),
            or a single shared ``VaultManager``.
        transport: Transport serving all registered cameras (or a
            ``{camera_id: transport}`` mapping).
        queue_size: Bounded per-camera queue depth (blocks).
        max_reconnect_attempts: Reconnect tries before FAILED.
        reconnect_backoff_seconds: Base backoff (doubled per attempt).
    """

    def __init__(
        self,
        registry: CameraRegistry,
        vault_factory: object,
        transport: object,
        queue_size: int = 64,
        max_reconnect_attempts: int = 5,
        reconnect_backoff_seconds: float = 1.0,
    ) -> None:
        self._registry = registry
        self._vault_factory = vault_factory
        self._transport = transport
        self._queue_size = int(queue_size)
        self._max_reconnects = int(max_reconnect_attempts)
        self._backoff = float(reconnect_backoff_seconds)
        self._workers: dict[str, _CameraWorker] = {}
        self._lock = threading.RLock()
        self._sink: DetectionSink | None = None

    # -- Configuration -----------------------------------------------------------

    def set_detection_sink(self, sink: DetectionSink | None) -> None:
        """Install (or clear) the detection frame sink.

        The sink receives ``(camera_id, encoded_block)`` per block
        and may return attributed :class:`DetectionEvent` objects;
        events are recorded against the correct camera context.
        Sink exceptions are logged and never break streaming.

        Args:
            sink: Callable or ``None``.
        """
        with self._lock:
            self._sink = sink
            for worker in self._workers.values():
                worker.sink = sink

    # -- Lifecycle -----------------------------------------------------------------

    def start_camera(self, camera_id: str) -> StreamHealth:
        """Connect one camera and start its producer thread.

        Args:
            camera_id: Registered camera identifier.

        Returns:
            StreamHealth: Snapshot after start.

        Raises:
            CameraNotRegisteredError: If unregistered.
            StreamError: If already running.
        """
        descriptor = self._registry.get(camera_id)
        with self._lock:
            existing = self._workers.get(camera_id)
            if existing is not None and existing.thread is not None and existing.thread.is_alive():
                raise StreamError(f"{camera_id} is already streaming")
            context = CameraContext(descriptor=descriptor)
            worker = _CameraWorker(
                context, self._transport_for(camera_id),
                self._queue_size, self._sink,
            )
            self._workers[camera_id] = worker
        transport = worker.transport
        try:
            transport.connect(descriptor)
        except TransportError as err:
            context.connection_state = ConnectionState.FAILED
            context.stream_state = StreamState.ERROR
            context.last_error = str(err)
            raise StreamError(f"Connect failed for {camera_id}: {err}") from err
        context.connection_state = ConnectionState.CONNECTED
        context.stream_state = StreamState.STREAMING
        worker.started_at = time.monotonic()
        worker.thread = threading.Thread(
            target=self._producer_loop,
            args=(worker,),
            name=f"cam-{camera_id}",
            daemon=True,
        )
        worker.thread.start()
        logger.info("Streaming started for %s", camera_id)
        return self.health(camera_id)

    def stop_camera(self, camera_id: str) -> StreamHealth:
        """Stop one camera's stream (others unaffected).

        Args:
            camera_id: Camera identifier.

        Returns:
            StreamHealth: Snapshot after stop.
        """
        with self._lock:
            worker = self._workers.get(camera_id)
        if worker is None:
            raise CameraNotRegisteredError(
                f"No running worker for {camera_id!r}"
            )
        worker.stop_event.set()
        worker.transport.disconnect(camera_id)
        if worker.thread is not None:
            worker.thread.join(timeout=5.0)
        worker.context.connection_state = ConnectionState.DISCONNECTED
        worker.context.stream_state = StreamState.STOPPED
        logger.info("Streaming stopped for %s", camera_id)
        return self.health(camera_id)

    def stop_all(self) -> None:
        """Stop every running camera (graceful)."""
        with self._lock:
            camera_ids = list(self._workers)
        for camera_id in camera_ids:
            try:
                self.stop_camera(camera_id)
            except Exception:  # noqa: BLE001 - stop-all must not abort midway
                logger.debug("stop_all: %s failed to stop", camera_id, exc_info=True)

    def start_all(self) -> dict[str, StreamHealth]:
        """Start every registered camera (failures isolated per camera).

        Returns:
            dict[str, StreamHealth]: Health per camera started.
        """
        results: dict[str, StreamHealth] = {}
        for descriptor in self._registry.all_cameras():
            try:
                results[descriptor.camera_id] = self.start_camera(
                    descriptor.camera_id
                )
            except Exception as err:  # noqa: BLE001 - isolate per camera
                logger.error(
                    "Start failed for %s: %s", descriptor.camera_id, err
                )
        return results

    def is_running(self, camera_id: str) -> bool:
        """Return True when the camera's producer thread is alive.

        Args:
            camera_id: Camera identifier.
        """
        with self._lock:
            worker = self._workers.get(camera_id)
        return bool(
            worker is not None
            and worker.thread is not None
            and worker.thread.is_alive()
        )

    # -- Recording -------------------------------------------------------------------

    def record(
        self,
        camera_id: str,
        duration_seconds: float = 10.0,
    ) -> RecordingSessionResult:
        """Record one timed session from a running camera into the vault.

        Blocks the calling thread for the session duration while the
        producer keeps the queue backpressured (no recording drops).

        Args:
            camera_id: Camera identifier (must be streaming).
            duration_seconds: Session length (monotonic deadline).

        Returns:
            RecordingSessionResult: Outcome with vault path on success.
        """
        with self._lock:
            worker = self._workers.get(camera_id)
        if worker is None or not self.is_running(camera_id):
            return RecordingSessionResult(
                camera_id=camera_id,
                success=False,
                error=f"{camera_id} is not streaming; start it first",
            )
        if worker.recording_active.is_set():
            return RecordingSessionResult(
                camera_id=camera_id,
                success=False,
                error=f"{camera_id} already has an active recording session",
            )
        vault = self._vault_for(camera_id)
        worker.recording_active.set()
        worker.context.stream_state = StreamState.RECORDING
        started = time.monotonic()
        staged: object | None = None
        try:
            def _blocks():  # noqa: ANN202 - generator feeding the vault
                deadline = started + duration_seconds
                while time.monotonic() < deadline and not worker.stop_event.is_set():
                    try:
                        block = worker.queue.get(timeout=0.1)
                    except queue.Empty:
                        continue
                    yield block

            width, height = _transport_resolution(worker.transport, camera_id)
            if (width <= 0 or height <= 0) and worker.context.descriptor is not None:
                width = worker.context.descriptor.capabilities.width
                height = worker.context.descriptor.capabilities.height
            staged = vault.store_stream(
                _blocks(),
                duration_seconds=duration_seconds,
                width=width,
                height=height,
                camera_index=_camera_index(camera_id),
                codec="libx264",
                container="matroska",
                finalize=False,
            )
            if worker.stop_event.is_set():
                raise StreamError(f"{camera_id} stopped during recording")
            encrypted = vault.commit_stream(staged)  # type: ignore[arg-type]
            worker.context.recordings_completed += 1
            worker.context.metadata["last_recording"] = str(encrypted)
            elapsed = time.monotonic() - started
            received = worker.context.frames_received
            logger.info(
                "Recorded %s: %s (%.1fs)", camera_id, encrypted, elapsed
            )
            return RecordingSessionResult(
                camera_id=camera_id,
                success=True,
                encrypted_path=Path(encrypted),
                recording_id=getattr(staged, "recording_id", ""),
                duration_seconds=elapsed,
                frames_captured=received,
            )
        except Exception as err:  # noqa: BLE001 - structured failure result
            if staged is not None:
                try:
                    vault.discard_stream(staged)  # type: ignore[arg-type]
                except Exception:  # noqa: BLE001 - cleanup best-effort
                    pass
            worker.context.last_error = str(err)
            logger.error("Recording failed for %s: %s", camera_id, err)
            return RecordingSessionResult(
                camera_id=camera_id,
                success=False,
                error=str(err),
            )
        finally:
            worker.recording_active.clear()
            if worker.context.stream_state is StreamState.RECORDING:
                worker.context.stream_state = StreamState.STREAMING

    # -- Health / context -------------------------------------------------------------

    def health(self, camera_id: str) -> StreamHealth:
        """Return a health snapshot for one camera.

        Args:
            camera_id: Camera identifier.
        """
        with self._lock:
            worker = self._workers.get(camera_id)
        if worker is None:
            descriptor = self._registry.get(camera_id)
            return StreamHealth(
                camera_id=camera_id,
                connection_state=ConnectionState.DISCONNECTED,
                stream_state=StreamState.IDLE,
                frames_received=0,
                frames_dropped=0,
                recordings_completed=0,
                uptime_seconds=0.0,
            )
        uptime = (
            time.monotonic() - worker.started_at
            if worker.started_at and worker.thread is not None and worker.thread.is_alive()
            else 0.0
        )
        ctx = worker.context
        return StreamHealth(
            camera_id=camera_id,
            connection_state=ctx.connection_state,
            stream_state=ctx.stream_state,
            frames_received=ctx.frames_received,
            frames_dropped=ctx.frames_dropped,
            recordings_completed=ctx.recordings_completed,
            uptime_seconds=uptime,
            last_error=ctx.last_error,
        )

    def context(self, camera_id: str) -> CameraContext:
        """Return the live context for one camera.

        Args:
            camera_id: Camera identifier.
        """
        with self._lock:
            worker = self._workers.get(camera_id)
        if worker is None:
            raise CameraNotRegisteredError(
                f"No context for {camera_id!r} (not started)"
            )
        return worker.context

    def events_for(self, camera_id: str) -> list[DetectionEvent]:
        """Return detection events attributed to one camera.

        Args:
            camera_id: Camera identifier.
        """
        with self._lock:
            worker = self._workers.get(camera_id)
        if worker is None:
            return []
        with worker.events_lock:
            return list(worker.events)

    def all_events(self) -> list[DetectionEvent]:
        """Return all detection events across cameras, attributed."""
        combined: list[DetectionEvent] = []
        with self._lock:
            workers = list(self._workers.values())
        for worker in workers:
            combined.extend(self.events_for(worker.camera_id))
        return combined

    # -- Producer loop ---------------------------------------------------------------------

    def _producer_loop(self, worker: _CameraWorker) -> None:
        """Transport → bounded queue + sink tee, with reconnect backoff."""
        camera_id = worker.camera_id
        ctx = worker.context
        attempts = 0
        transport = worker.transport
        while not worker.stop_event.is_set():
            try:
                for block in transport.frames(camera_id, worker.stop_event):
                    if worker.stop_event.is_set():
                        break
                    ctx.frames_received += 1
                    self._offer(worker, block)
                    self._notify_sink(worker, block)
                break  # clean iterator end (stopped)
            except TransportError as err:
                ctx.last_error = str(err)
                if worker.stop_event.is_set():
                    break
                attempts += 1
                if attempts > self._max_reconnects:
                    ctx.connection_state = ConnectionState.FAILED
                    ctx.stream_state = StreamState.ERROR
                    logger.error(
                        "%s: giving up after %d reconnects: %s",
                        camera_id, attempts, err,
                    )
                    return
                ctx.connection_state = ConnectionState.RECONNECTING
                logger.warning(
                    "%s disconnected (%s); reconnect %d/%d in %.1fs",
                    camera_id, err, attempts, self._max_reconnects,
                    self._backoff * (2 ** (attempts - 1)),
                )
                time.sleep(min(self._backoff * (2 ** (attempts - 1)), 30.0))
                try:
                    transport.disconnect(camera_id)
                    transport.connect(ctx.descriptor)
                    attempts = 0
                    ctx.connection_state = ConnectionState.CONNECTED
                    ctx.stream_state = StreamState.STREAMING
                except TransportError:
                    continue
            except Exception as err:  # noqa: BLE001 - isolate camera faults
                ctx.last_error = str(err)
                ctx.stream_state = StreamState.ERROR
                logger.exception("%s producer crashed", camera_id)
                return

    def _offer(self, worker: _CameraWorker, block: bytes) -> None:
        """Enqueue one block honoring recording backpressure.

        Args:
            worker: Owning worker.
            block: Encoded block.
        """
        recording = worker.recording_active.is_set()
        try:
            worker.queue.put(block, timeout=0.05 if recording else 0.0)
            return
        except queue.Full:
            pass
        if recording:
            # Backpressure: block until the consumer drains a slot.
            while not worker.stop_event.is_set():
                try:
                    worker.queue.put(block, timeout=0.1)
                    return
                except queue.Full:
                    continue
            return
        # Live (not recording): drop-oldest, counted separately.
        try:
            worker.queue.get_nowait()
            worker.context.frames_dropped += 1
            worker.queue.put_nowait(block)
        except (queue.Empty, queue.Full):
            worker.context.frames_dropped += 1

    def _notify_sink(self, worker: _CameraWorker, block: bytes) -> None:
        """Tee one block to the detection sink (fault-isolated).

        Args:
            worker: Owning worker.
            block: Encoded block.
        """
        sink = worker.sink
        if sink is None:
            return
        try:
            produced = sink(worker.camera_id, block)
        except Exception:  # noqa: BLE001 - sink faults never break streams
            logger.debug("Detection sink failed for %s", worker.camera_id, exc_info=True)
            return
        if produced:
            with worker.events_lock:
                worker.events.extend(produced)

    # -- Helpers ---------------------------------------------------------------------------

    def _transport_for(self, camera_id: str) -> CameraTransport:
        """Resolve the transport for one camera.

        Args:
            camera_id: Camera identifier.

        Returns:
            CameraTransport: Bound transport.
        """
        if isinstance(self._transport, dict):
            resolved = self._transport.get(camera_id) or next(
                iter(self._transport.values())
            )
            return resolved  # type: ignore[return-value]
        return self._transport  # type: ignore[return-value]

    def _vault_for(self, camera_id: str) -> object:
        """Resolve the vault for one camera's recording session.

        Args:
            camera_id: Camera identifier.

        Returns:
            VaultManager: Per-camera or shared instance.
        """
        factory = self._vault_factory
        if callable(factory):
            return factory(camera_id)
        return factory


def _transport_resolution(transport: object, camera_id: str) -> tuple[int, int]:
    """Return a transport's encoded ``(width, height)`` when known."""
    resolution = getattr(transport, "resolution", None)
    if callable(resolution):
        try:
            width, height = resolution(camera_id)
            return int(width), int(height)
        except Exception:  # noqa: BLE001 - dimensions optional metadata
            logger.debug("transport resolution lookup failed", exc_info=True)
    return (0, 0)


def _camera_index(camera_id: str) -> int:
    """Parse the numeric index from ``camera_N``.

    Args:
        camera_id: Camera identifier.

    Returns:
        int: Index (0 when unparseable).
    """
    digits = "".join(c for c in camera_id if c.isdigit())
    return int(digits) if digits else 0
