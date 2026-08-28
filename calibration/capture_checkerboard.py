#!/usr/bin/env python3
"""Capture valid checkerboard views at the selected runtime camera resolution."""

from __future__ import annotations

import argparse
import importlib
import math
from pathlib import Path
import shutil
import sys
import time
from typing import Any, Callable

import numpy as np


BUNDLE_ROOT = Path(__file__).resolve().parents[1]
if str(BUNDLE_ROOT) not in sys.path:
    sys.path.insert(0, str(BUNDLE_ROOT))


DEFAULT_MINIMUM_INTERVAL_SECONDS = 1.0
DEFAULT_MINIMUM_CORNER_DISPLACEMENT_PX = 12.0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--camera-config",
        type=Path,
        required=True,
        help="selected DJI or global-shutter camera YAML used by the runtime",
    )
    parser.add_argument("--output", type=Path, required=True, help="new image directory")
    parser.add_argument("--columns", type=int, required=True, help="interior corners per row")
    parser.add_argument("--rows", type=int, required=True, help="interior corners per column")
    parser.add_argument("--count", type=int, default=20, help="valid views to save (default: 20)")
    parser.add_argument(
        "--minimum-interval-seconds",
        type=float,
        default=DEFAULT_MINIMUM_INTERVAL_SECONDS,
        help="minimum time between saved views (default: 1.0)",
    )
    parser.add_argument(
        "--minimum-corner-displacement-px",
        type=float,
        default=DEFAULT_MINIMUM_CORNER_DISPLACEMENT_PX,
        help="minimum mean detected-corner movement between saved views (default: 12)",
    )
    return parser


def validate_capture_destination(output: Path) -> Path:
    """Create a destination exactly once, refusing to mix calibration sessions."""
    output.mkdir(parents=True, exist_ok=False)
    return output


def load_camera_config(path: Path) -> Any:
    """Load the camera selection without initializing either hardware backend."""
    import yaml

    from pothole_runtime.config import CameraConfig

    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    section = raw.get("camera", raw) if isinstance(raw, dict) else None
    if not isinstance(section, dict):
        raise ValueError("camera YAML must contain a camera mapping")
    try:
        config = CameraConfig(
            kind=str(section["kind"]),
            backend=str(section["backend"]),
            device=str(section["device"]),
            width=int(section["width"]),
            height=int(section["height"]),
            calibration=None,
        )
    except KeyError as exc:
        raise ValueError(f"missing camera field: {exc.args[0]}") from exc
    if config.kind not in {"dji", "global-shutter"}:
        raise ValueError("camera kind must be dji or global-shutter")
    expected_backend = {"dji": "uvc", "global-shutter": "picamera2"}[config.kind]
    if config.backend != expected_backend:
        raise ValueError(f"{config.kind} camera requires backend: {expected_backend}")
    if config.width <= 0 or config.height <= 0:
        raise ValueError("camera dimensions must be positive")
    return config


def _write_png_exclusively(cv2: Any, output: Path, frame: Any) -> None:
    encoded_ok, encoded = cv2.imencode(".png", frame)
    if not encoded_ok:
        raise RuntimeError(f"could not encode checkerboard image: {output}")
    with output.open("xb") as image_file:
        image_file.write(encoded.tobytes())


def _validate_diversity_gate(
    minimum_interval_seconds: float,
    minimum_corner_displacement_px: float,
) -> None:
    if (
        not math.isfinite(minimum_interval_seconds)
        or minimum_interval_seconds <= 0
        or not math.isfinite(minimum_corner_displacement_px)
        or minimum_corner_displacement_px <= 0
    ):
        raise ValueError(
            "minimum interval and corner displacement must be positive finite values"
        )


def _detected_corner_points(corners: Any, expected_count: int) -> np.ndarray | None:
    if corners is None:
        return None
    try:
        points = np.asarray(corners, dtype=np.float64).reshape(-1, 2)
    except (TypeError, ValueError):
        return None
    if points.shape != (expected_count, 2) or not np.isfinite(points).all():
        return None
    return points


def capture_checkerboards(
    camera: Any,
    cv2: Any,
    output: Path,
    columns: int,
    rows: int,
    count: int,
    *,
    minimum_interval_seconds: float = DEFAULT_MINIMUM_INTERVAL_SECONDS,
    minimum_corner_displacement_px: float = DEFAULT_MINIMUM_CORNER_DISPLACEMENT_PX,
    monotonic: Callable[[], float] = time.monotonic,
) -> int:
    """Save ``count`` detected, time-separated, spatially diverse board views."""
    if columns < 2 or rows < 2 or count < 1:
        raise ValueError("checkerboard dimensions must be at least 2 and count must be positive")
    _validate_diversity_gate(
        minimum_interval_seconds, minimum_corner_displacement_px
    )
    validate_capture_destination(output)
    saved = 0
    last_saved_at: float | None = None
    last_saved_corners: np.ndarray | None = None
    waiting_message_printed = False
    print(
        "automatic diversity gate: after each saved view, wait at least "
        f"{minimum_interval_seconds:g}s and move or tilt the checkerboard until "
        "mean detected-corner displacement reaches "
        f"{minimum_corner_displacement_px:g}px"
    )
    try:
        camera.start()
        while saved < count:
            frame = camera.read()
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            found, corners = cv2.findChessboardCorners(gray, (columns, rows))
            if not found:
                continue
            detected_corners = _detected_corner_points(corners, columns * rows)
            if detected_corners is None:
                continue
            detected_at = float(monotonic())
            if last_saved_at is not None and last_saved_corners is not None:
                elapsed = detected_at - last_saved_at
                displacement = float(
                    np.linalg.norm(
                        detected_corners - last_saved_corners,
                        axis=1,
                    ).mean()
                )
                if (
                    elapsed < minimum_interval_seconds
                    or displacement < minimum_corner_displacement_px
                ):
                    if not waiting_message_printed:
                        print(
                            "checkerboard detected; waiting for both minimum time "
                            "and checkerboard movement before saving the next view"
                        )
                        waiting_message_printed = True
                    continue
            saved += 1
            _write_png_exclusively(cv2, output / f"checkerboard-{saved:04d}.png", frame)
            last_saved_at = detected_at
            last_saved_corners = detected_corners.copy()
            waiting_message_printed = False
            print(f"saved checkerboard view {saved}/{count}")
    finally:
        primary_error = sys.exc_info()[1]
        close_error: BaseException | None = None
        try:
            camera.close()
        except BaseException as exc:
            close_error = exc
        if primary_error is not None or close_error is not None:
            try:
                shutil.rmtree(output)
            except BaseException:
                if primary_error is None and close_error is None:
                    raise
        if close_error is not None and primary_error is None:
            raise close_error
    return saved


def main() -> int:
    args = build_parser().parse_args()
    if args.columns < 2 or args.rows < 2 or args.count < 1:
        raise SystemExit("checkerboard dimensions must be at least 2 and count must be positive")
    try:
        _validate_diversity_gate(
            args.minimum_interval_seconds,
            args.minimum_corner_displacement_px,
        )
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    config = load_camera_config(args.camera_config)
    cv2 = importlib.import_module("cv2")
    from pothole_runtime.cameras import create_camera

    saved = capture_checkerboards(
        create_camera(config),
        cv2,
        args.output,
        args.columns,
        args.rows,
        args.count,
        minimum_interval_seconds=args.minimum_interval_seconds,
        minimum_corner_displacement_px=args.minimum_corner_displacement_px,
    )
    print(f"captured {saved} valid checkerboard views in {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
