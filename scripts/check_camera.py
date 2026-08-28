#!/usr/bin/env python3
"""Capture and report one frame using a configured Pi camera."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
from typing import Callable, Iterable

import yaml


BUNDLE_ROOT = Path(__file__).resolve().parents[1]
if str(BUNDLE_ROOT) not in sys.path:
    sys.path.insert(0, str(BUNDLE_ROOT))

from pothole_runtime.cameras import CameraDependencies, create_camera
from pothole_runtime.config import CameraConfig


def load_camera_config(path: Path) -> CameraConfig:
    """Load the camera subsection used by the standalone diagnostic."""

    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"could not read camera YAML: {path}") from exc
    except yaml.YAMLError as exc:
        raise ValueError(f"could not parse camera YAML: {path}") from exc
    if not isinstance(raw, dict):
        raise ValueError("camera YAML must contain a mapping")
    camera = raw.get("camera", raw)
    if not isinstance(camera, dict):
        raise ValueError("camera field must contain a mapping")
    try:
        return CameraConfig(
            kind=str(camera["kind"]),
            backend=str(camera["backend"]),
            device=str(camera["device"]),
            width=int(camera["width"]),
            height=int(camera["height"]),
            calibration=None,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("camera YAML requires kind, backend, device, width, and height") from exc


def _readable_video_paths(
    paths: Iterable[Path], is_readable: Callable[[Path], bool]
) -> list[Path]:
    return [path for path in paths if is_readable(path)]


def run_camera_check(
    camera_config_path: Path,
    dependencies: CameraDependencies | None = None,
    *,
    video_paths: Iterable[Path] | None = None,
    is_readable: Callable[[Path], bool] | None = None,
) -> str:
    """Capture one configured frame and return a concise diagnostic report."""

    config = load_camera_config(Path(camera_config_path))
    camera = create_camera(config, dependencies)
    try:
        try:
            camera.start()
        except Exception as exc:
            if config.kind != "dji":
                raise
            candidates = _readable_video_paths(
                video_paths if video_paths is not None else Path("/dev").glob("video*"),
                is_readable if is_readable is not None else lambda path: os.access(path, os.R_OK),
            )
            listed = ", ".join(str(path) for path in candidates) or "none"
            raise RuntimeError(
                f"configured DJI device {config.device} failed: {exc}. "
                f"Readable /dev/video* candidates: {listed}"
            ) from exc
        frame = camera.read()
        return (
            f"backend={config.backend} device={config.device} "
            f"resolution={frame.shape[1]}x{frame.shape[0]}"
        )
    finally:
        camera.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--camera-config", type=Path, required=True, help="camera YAML path")
    args = parser.parse_args(argv)
    try:
        print(run_camera_check(args.camera_config))
    except (RuntimeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
