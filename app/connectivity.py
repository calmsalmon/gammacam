"""Offline-first connectivity reporting.

Internet, local-network, and per-camera connectivity are separate
states and are never conflated here. Probes are short, cached, and
never required for local functionality: losing the internet only
changes this report, never disables cameras, recording, or search.
"""

from __future__ import annotations

import socket
import threading
import time
from enum import StrEnum

__all__ = ["ConnectivityMonitor", "ConnectivityState"]


class ConnectivityState(StrEnum):
    """Aggregate connectivity state shown in the UI."""

    ONLINE = "online"
    LOCAL_ONLY = "local_network_only"
    DISCONNECTED = "disconnected"
    OFFLINE_MODE = "offline_mode"


class ConnectivityMonitor:
    """Cached, non-blocking network state probes.

    Args:
        force_offline: Manual offline switch; when True the monitor
            always reports offline mode (local features unaffected).
        probe_timeout_seconds: Per-probe timeout.
        cache_seconds: How long a probe result is reused.
    """

    def __init__(
        self,
        force_offline: bool = False,
        probe_timeout_seconds: float = 0.8,
        cache_seconds: float = 5.0,
    ) -> None:
        self._force_offline = force_offline
        self._timeout = probe_timeout_seconds
        self._cache_seconds = cache_seconds
        self._lock = threading.Lock()
        self._cached_state = ConnectivityState.OFFLINE_MODE if force_offline else ConnectivityState.DISCONNECTED
        self._cached_at = 0.0
        self._internet = False
        self._local_network = False

    @property
    def force_offline(self) -> bool:
        """Return True when the manual offline switch is on."""
        return self._force_offline

    def snapshot(self) -> dict[str, object]:
        """Return the current connectivity report (refreshing if stale)."""
        if self._force_offline:
            return self._report(ConnectivityState.OFFLINE_MODE, False, False)
        now = time.monotonic()
        with self._lock:
            fresh = (now - self._cached_at) < self._cache_seconds
            state, internet, local = self._cached_state, self._internet, self._local_network
        if not fresh:
            state, internet, local = self._probe()
            with self._lock:
                self._cached_state, self._internet, self._local_network = state, internet, local
                self._cached_at = time.monotonic()
        return self._report(state, internet, local)

    def _probe(self) -> tuple[ConnectivityState, bool, bool]:
        """Probe internet reachability and local addressing."""
        internet = self._probe_internet()
        local = self._has_local_address()
        if internet:
            return ConnectivityState.ONLINE, True, True
        if local:
            return ConnectivityState.LOCAL_ONLY, False, True
        return ConnectivityState.DISCONNECTED, False, False

    def _probe_internet(self) -> bool:
        """Return True when a public endpoint answers (TCP only)."""
        sock: socket.socket | None = None
        try:
            sock = socket.create_connection(("1.1.1.1", 53), timeout=self._timeout)
            return True
        except OSError:
            return False
        finally:
            if sock is not None:
                sock.close()

    @staticmethod
    def _has_local_address() -> bool:
        """Return True when this machine has a usable local address."""
        sock: socket.socket | None = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.connect(("192.0.2.1", 9))  # UDP connect sends nothing
            return bool(sock.getsockname()[0])
        except OSError:
            try:
                return bool(socket.gethostbyname(socket.gethostname()))
            except OSError:
                return False
        finally:
            if sock is not None:
                sock.close()

    @staticmethod
    def _report(state: ConnectivityState, internet: bool, local: bool) -> dict[str, object]:
        """Build the JSON-ready connectivity report."""
        messages = {
            ConnectivityState.ONLINE: "Online. Local security features do not depend on this.",
            ConnectivityState.LOCAL_ONLY: (
                "Local network available, internet unavailable. "
                "Cameras, recording, and search keep working locally."
            ),
            ConnectivityState.DISCONNECTED: (
                "No network detected. Local USB cameras, recording, "
                "and search keep working."
            ),
            ConnectivityState.OFFLINE_MODE: (
                "Offline mode. Everything local remains available; "
                "no internet is required."
            ),
        }
        return {
            "state": str(state),
            "internet_available": internet,
            "local_network_available": local,
            "offline_mode": state is ConnectivityState.OFFLINE_MODE or not internet,
            "message": messages[state],
        }
