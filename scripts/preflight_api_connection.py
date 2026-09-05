"""Safely check that a RoadWatch device can reach its configured API."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Callable, Mapping
from urllib.parse import urlsplit

import requests

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from pothole_runtime.connection import ApiConnectionConfig


Probe = Callable[[str, tuple[float, float]], int]


def _check_state_dir(state_dir: Path) -> bool:
    temporary_path: Path | None = None
    writable = True
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        descriptor, filename = tempfile.mkstemp(
            dir=state_dir, prefix=".roadwatch-preflight-", suffix=".tmp"
        )
        temporary_path = Path(filename)
        os.close(descriptor)
    except OSError:
        writable = False
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink()
            except OSError:
                writable = False
    return writable


def run_preflight(environ: Mapping[str, str], probe: Probe) -> dict[str, object]:
    """Run local-writability and unauthenticated root-endpoint checks only."""
    environment = environ.get("ROADWATCH_ENVIRONMENT", "development").strip().lower()
    report: dict[str, object] = {
        "environment": environment,
        "endpoint_host": None,
        "checks": {"configuration": "invalid", "state": "not_checked", "api": "not_checked"},
        "http_status": None,
        "ok": False,
    }
    try:
        config = ApiConnectionConfig.from_environment(environ)
    except (TypeError, ValueError):
        return report

    checks = report["checks"]
    assert isinstance(checks, dict)
    report["environment"] = config.environment
    report["endpoint_host"] = urlsplit(config.api_url).hostname
    checks["configuration"] = "valid"

    if not _check_state_dir(config.state_dir):
        checks["state"] = "unwritable"
        return report
    checks["state"] = "writable"

    try:
        status = probe(f"{config.api_url}/", (5.0, 10.0))
    except Exception:
        checks["api"] = "unreachable"
        return report

    if type(status) is int and 100 <= status <= 599:
        checks["api"] = "reachable"
        report["http_status"] = status
        report["ok"] = True
    else:
        checks["api"] = "unreachable"
    return report


def _http_probe(url: str, timeout: tuple[float, float]) -> int:
    response = requests.get(url, timeout=timeout, allow_redirects=False)
    return response.status_code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check RoadWatch API reachability without authentication or mutation."
    )
    parser.add_argument("--allow-offline", action="store_true",
                        help="Permit local capture when configuration/storage pass but the API is unreachable")
    args = parser.parse_args(argv)
    report = run_preflight(os.environ, _http_probe)
    print(json.dumps(report, sort_keys=True))
    local_ready = report["checks"]["configuration"] == "valid" and report["checks"]["state"] == "writable"
    if args.allow_offline and local_ready and not report["ok"]:
        print("WARNING: API unreachable; starting local capture with queued uploads.", file=sys.stderr)
    return 0 if report["ok"] or (args.allow_offline and local_ready) else 1


if __name__ == "__main__":
    raise SystemExit(main())
