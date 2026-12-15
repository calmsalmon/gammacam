"""Dashboard server entry point (localhost only).

Usage:
    python -m dashboard --vault portable_vault [--port 5000]

The password comes from ``VAULT_PASSWORD`` or a hidden prompt —
never from HTTP.  The server binds 127.0.0.1 exclusively.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from dashboard.app import create_app
from unified.system import SecuritySystem

__all__ = ["main"]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments.

    Args:
        argv: Argument list; defaults to ``sys.argv[1:]``.

    Returns:
        argparse.Namespace: Parsed options.
    """
    parser = argparse.ArgumentParser(
        prog="dashboard", description="Local security dashboard (127.0.0.1 only)"
    )
    parser.add_argument("--vault", required=True, help="Vault directory")
    parser.add_argument(
        "--port", type=int, default=5000, help="HTTP port (default 5000)"
    )
    parser.add_argument(
        "--transport", default="simulated", choices=["simulated", "usb"],
        help="Preview transport (default simulated)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run the dashboard server until Ctrl+C.

    Args:
        argv: Optional argument list (for testing).

    Returns:
        int: Exit code (0 = clean shutdown).
    """
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    args = parse_args(argv)
    password = os.environ.get("VAULT_PASSWORD")
    if not password:
        from security.password_manager import prompt_password

        password = prompt_password()
    system = SecuritySystem(Path(args.vault), password)
    if not system.is_unlocked:
        print(
            "Error: vault is locked (wrong password or not created)",
            file=sys.stderr,
        )
        return 1
    app = create_app(system, transport_kind=args.transport)
    print(
        f"Dashboard on http://127.0.0.1:{args.port} "
        f"(transport={args.transport}). Ctrl+C to stop."
    )
    try:
        # Host is hard-bound to loopback: dashboard is local-only.
        app.run(host="127.0.0.1", port=args.port, threaded=True, debug=False)
        return 0
    except KeyboardInterrupt:
        print("\nDashboard stopped.")
        return 0
    finally:
        system.lock()


if __name__ == "__main__":
    raise SystemExit(main())
