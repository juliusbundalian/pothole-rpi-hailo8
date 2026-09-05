#!/usr/bin/env python3
"""Summarize a timings sidecar and optionally the entire local event ledger."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pothole_runtime.diagnostics import audit_field_run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("timings", type=Path)
    parser.add_argument("--event-db", type=Path)
    args = parser.parse_args()
    print(json.dumps(audit_field_run(args.timings, args.event_db), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
