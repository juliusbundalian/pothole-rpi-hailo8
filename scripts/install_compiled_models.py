#!/usr/bin/env python3
"""Install a validated compiled model archive under its immutable version ID."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys


BUNDLE_ROOT = Path(__file__).resolve().parents[1]
if str(BUNDLE_ROOT) not in sys.path:
    sys.path.insert(0, str(BUNDLE_ROOT))

from pothole_runtime.model_manifest import install_model_archive


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ARCHIVE", type=Path)
    parser.add_argument(
        "--destination", type=Path, default=Path("models/hailo"), metavar="DIR"
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    installed = install_model_archive(args.ARCHIVE, args.destination)
    print(installed)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
