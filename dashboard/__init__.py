"""Localhost dashboard over the unified security system.

Importing touches no hardware and starts no server.  See
:mod:`dashboard.app` for the safety properties (127.0.0.1 only,
no passwords over HTTP, simulated footage watermarked).
"""

from __future__ import annotations

from dashboard.app import create_app

__all__ = ["create_app"]
