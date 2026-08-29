"""Run the explicitly-confirmed staging idempotency smoke check."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

import requests

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from pothole_runtime.connection import ApiConnectionConfig
from pothole_runtime.staging_smoke import run_staging_smoke


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Write a deterministic idempotency fixture to the staging RoadWatch API."
    )
    parser.add_argument("--confirm-staging-write", action="store_true")
    parser.add_argument("--run-id")
    args = parser.parse_args(argv)
    if not args.confirm_staging_write:
        parser.error("--confirm-staging-write is required")
    if not args.run_id:
        parser.error("--run-id is required")

    fixture_path = PROJECT_ROOT / "contracts" / "pi-connection-v1.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    config = ApiConnectionConfig.from_environment(os.environ)
    report = run_staging_smoke(config, fixture, args.run_id, requests.Session())
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
