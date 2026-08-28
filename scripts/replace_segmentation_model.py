#!/usr/bin/env python3
"""Install a validated pothole segmentation checkpoint by content identity."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile


BUNDLE_ROOT = Path(__file__).resolve().parents[1]
if str(BUNDLE_ROOT) not in sys.path:
    sys.path.insert(0, str(BUNDLE_ROOT))

from pothole_runtime.model_manifest import (
    ModelManifestError,
    sha256_file,
    validate_segmentation_checkpoint,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("CHECKPOINT", type=Path)
    parser.add_argument(
        "--destination", type=Path, default=Path("models/source"), metavar="DIR"
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    from ultralytics import YOLO

    args.destination.mkdir(parents=True, exist_ok=True)
    checkpoint_fd, checkpoint_temp_name = tempfile.mkstemp(
        prefix=".replace-checkpoint-", suffix=".pt", dir=args.destination
    )
    checkpoint_temp = Path(checkpoint_temp_name)
    manifest_temp: Path | None = None
    checkpoint_path: Path | None = None
    manifest_path: Path | None = None
    published_checkpoint = False
    published_manifest = False
    try:
        with args.CHECKPOINT.open("rb") as source, os.fdopen(
            checkpoint_fd, "wb"
        ) as output:
            shutil.copyfileobj(source, output)

        staged_checksum = sha256_file(checkpoint_temp)
        manifest = validate_segmentation_checkpoint(checkpoint_temp, YOLO)
        if manifest["source_sha256"] != staged_checksum:
            raise ModelManifestError("staged checkpoint changed during validation")
        if sha256_file(checkpoint_temp) != staged_checksum:
            raise ModelManifestError("staged checkpoint changed after validation")

        checkpoint_path = (
            args.destination / f"pothole-seg-{staged_checksum[:12]}.pt"
        )
        manifest_path = checkpoint_path.with_suffix(".json")
        if os.path.lexists(checkpoint_path) or os.path.lexists(manifest_path):
            raise FileExistsError(
                f"refusing to overwrite segmentation model: {checkpoint_path}"
            )

        document = {**manifest, "checkpoint": checkpoint_path.name}
        manifest_fd, manifest_temp_name = tempfile.mkstemp(
            prefix=".replace-manifest-", dir=args.destination, text=True
        )
        manifest_temp = Path(manifest_temp_name)
        with os.fdopen(manifest_fd, "w", encoding="utf-8") as output:
            json.dump(document, output, indent=2, sort_keys=True)
            output.write("\n")

        os.link(checkpoint_temp, checkpoint_path)
        published_checkpoint = True
        os.link(manifest_temp, manifest_path)
        published_manifest = True
    except Exception:
        if published_manifest and manifest_path is not None:
            manifest_path.unlink(missing_ok=True)
        if published_checkpoint and checkpoint_path is not None:
            checkpoint_path.unlink(missing_ok=True)
        raise
    finally:
        checkpoint_temp.unlink(missing_ok=True)
        if manifest_temp is not None:
            manifest_temp.unlink(missing_ok=True)

    assert checkpoint_path is not None
    assert manifest_path is not None
    print(checkpoint_path)
    print(manifest_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
