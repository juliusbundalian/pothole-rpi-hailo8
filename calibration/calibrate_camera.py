#!/usr/bin/env python3
"""Solve a camera calibration from checkerboards captured by this Hailo bundle."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import importlib
import os
from pathlib import Path
import sys
import tempfile
from typing import Any


BUNDLE_ROOT = Path(__file__).resolve().parents[1]
if str(BUNDLE_ROOT) not in sys.path:
    sys.path.insert(0, str(BUNDLE_ROOT))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--images", type=Path, required=True, help="checkerboard PNG directory")
    parser.add_argument(
        "--camera-config", type=Path, required=True, help="runtime camera YAML used for capture"
    )
    parser.add_argument("--columns", type=int, required=True, help="interior corners per row")
    parser.add_argument("--rows", type=int, required=True, help="interior corners per column")
    parser.add_argument("--square-size-mm", type=float, required=True, help="checker square size")
    parser.add_argument("--camera-height-m", type=float, required=True, help="lens height above road")
    parser.add_argument("--pitch-deg", type=float, required=True, help="downward camera pitch")
    parser.add_argument("--roll-deg", type=float, required=True, help="camera roll")
    parser.add_argument("--yaw-deg", type=float, required=True, help="camera yaw")
    parser.add_argument("--output", type=Path, required=True, help="new calibration YAML")
    parser.add_argument("--stabilization", choices=("off", "on"), required=True, help="state during capture")
    parser.add_argument("--lens-notes", required=True, help="nonblank lens/crop notes; use 'unknown' if unavailable")
    parser.add_argument("--focus-notes", required=True, help="nonblank focus notes; use 'unknown' if unavailable")
    parser.add_argument("--mount-notes", required=True, help="nonblank mount notes; use 'unknown' if unavailable")
    return parser


def load_camera_config(path: Path) -> Any:
    """Reuse the capture utility's exact camera-config validation."""
    calibration_dir = Path(__file__).resolve().parent
    if str(calibration_dir) not in sys.path:
        sys.path.insert(0, str(calibration_dir))
    from capture_checkerboard import load_camera_config as load

    return load(path)


class CalibrationInput(tuple):
    """Immutable filename, encoded bytes, and owned decoded frame."""

    def __new__(cls, name: str, encoded: bytes, frame: Any | None) -> "CalibrationInput":
        return tuple.__new__(cls, (name, encoded, frame))

    @property
    def name(self) -> str:
        return self[0]

    @property
    def encoded(self) -> bytes:
        return self[1]

    @property
    def frame(self) -> Any | None:
        return self[2]


def load_calibration_inputs(images: Path, *, cv2: Any, np: Any) -> list[CalibrationInput]:
    """Read and decode each image exactly once into an owned frame snapshot."""
    inputs: list[CalibrationInput] = []
    for path in sorted(
        candidate
        for candidate in images.iterdir()
        if candidate.is_file() and candidate.suffix.lower() in {".jpg", ".jpeg", ".png"}
    ):
        encoded = path.read_bytes()
        decoded = cv2.imdecode(np.frombuffer(encoded, dtype=np.uint8), cv2.IMREAD_COLOR)
        frame = None if decoded is None else np.array(decoded, copy=True)
        if frame is not None:
            frame.setflags(write=False)
        inputs.append(CalibrationInput(path.name, encoded, frame))
    return inputs


def solve_calibration(
    inputs: list[CalibrationInput],
    columns: int,
    rows: int,
    square_size_mm: float,
    *,
    cv2: Any,
    np: Any,
) -> tuple[Any, Any, tuple[int, int], float]:
    """Apply the established checkerboard solve used by ``scripts/calibrate_camera.py``."""
    if columns < 2 or rows < 2 or square_size_mm <= 0:
        raise ValueError("checkerboard dimensions and square size must be positive")
    object_template = np.zeros((rows * columns, 3), np.float32)
    object_template[:, :2] = np.mgrid[0:columns, 0:rows].T.reshape(-1, 2)
    object_template *= square_size_mm / 1000.0
    object_points: list[Any] = []
    image_points: list[Any] = []
    image_size: tuple[int, int] | None = None
    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.001)

    for image in inputs:
        frame = image.frame
        if frame is None:
            continue
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        size = (gray.shape[1], gray.shape[0])
        if image_size is None:
            image_size = size
        elif image_size != size:
            raise ValueError("all calibration images must have identical dimensions")
        found, corners = cv2.findChessboardCorners(gray, (columns, rows))
        if not found:
            continue
        refined = cv2.cornerSubPix(gray, corners, (11, 11), (-1, -1), criteria)
        object_points.append(object_template.copy())
        image_points.append(refined)

    if image_size is None or len(image_points) < 10:
        raise ValueError(
            f"at least 10 valid checkerboard views are required; detected {len(image_points)}"
        )
    rms, matrix, distortion, _, _ = cv2.calibrateCamera(
        object_points, image_points, image_size, None, None
    )
    return (matrix, distortion.reshape(-1), image_size, float(rms))


def source_image_set_digest(inputs: list[CalibrationInput]) -> str:
    """Digest the ordered bytes from the exact image snapshot passed to the solver."""
    digest = sha256()
    for image in inputs:
        digest.update(image.name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(image.encoded)
        digest.update(b"\0")
    return digest.hexdigest()


def source_image_set_digest_from_directory(images: Path) -> str:
    """Compatibility helper for diagnostics; calibration itself never rereads this path."""
    digest = sha256()
    for path in sorted(
        candidate
        for candidate in images.iterdir()
        if candidate.is_file() and candidate.suffix.lower() in {".jpg", ".jpeg", ".png"}
    ):
        digest.update(path.name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def write_bundle_calibration(
    output: Path,
    calibration: Any,
    *,
    camera_kind: str,
    camera_device: str,
    stabilization: str,
    lens_notes: str,
    focus_notes: str,
    mount_notes: str,
    checkerboard_columns: int,
    checkerboard_rows: int,
    square_size_mm: float,
    source_images_sha256: str,
) -> str:
    """Write compatible calibration fields plus traceable bundle-specific metadata."""
    import yaml

    from pothole_runtime.calibration_identity import calibration_identity

    if output.exists():
        raise FileExistsError(f"refusing to overwrite existing calibration: {output}")
    mapping = calibration.to_mapping()
    mapping.update(
        {
            "camera_kind": camera_kind,
            "camera_device": camera_device,
            "capture_resolution": [calibration.image_width, calibration.image_height],
            "stabilization": stabilization,
            "lens_notes": lens_notes,
            "focus_notes": focus_notes,
            "mount_notes": mount_notes,
            "checkerboard_columns": checkerboard_columns,
            "checkerboard_rows": checkerboard_rows,
            "square_size_mm": square_size_mm,
            "source_images_sha256": source_images_sha256,
        }
    )
    calibration_id = calibration_identity(mapping)
    mapping["calibration_id"] = calibration_id
    output.parent.mkdir(parents=True, exist_ok=True)
    temp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="x", encoding="utf-8", dir=output.parent, prefix=f".{output.name}.", delete=False
        ) as calibration_file:
            temp_name = calibration_file.name
            yaml.safe_dump(mapping, calibration_file, sort_keys=False)
            calibration_file.flush()
            os.fsync(calibration_file.fileno())
        os.link(temp_name, output)
    finally:
        if temp_name is not None:
            try:
                os.unlink(temp_name)
            except FileNotFoundError:
                pass
    return calibration_id


def main() -> int:
    args = build_parser().parse_args()
    if args.output.exists():
        raise SystemExit(f"refusing to overwrite existing calibration: {args.output}")
    try:
        config = load_camera_config(args.camera_config)
        cv2 = importlib.import_module("cv2")
        np = importlib.import_module("numpy")
        inputs = load_calibration_inputs(args.images, cv2=cv2, np=np)
        source_images_sha256 = source_image_set_digest(inputs)
        matrix, distortion, image_size, rms = solve_calibration(
            inputs, args.columns, args.rows, args.square_size_mm, cv2=cv2, np=np
        )
        if image_size != config.capture_size:
            raise ValueError(
                "calibration image size must match selected camera config: "
                f"expected {config.capture_size}, got {image_size}"
            )
        from pothole_analysis.calibration import CameraCalibration

        calibration = CameraCalibration(
            image_width=image_size[0],
            image_height=image_size[1],
            camera_matrix=matrix,
            distortion_coefficients=distortion,
            reprojection_error=rms,
            height_m=args.camera_height_m,
            pitch_deg=args.pitch_deg,
            roll_deg=args.roll_deg,
            yaw_deg=args.yaw_deg,
            calibrated=True,
            timestamp=datetime.now(timezone.utc).isoformat(),
            config_version=1,
        )
        calibration_id = write_bundle_calibration(
            args.output,
            calibration,
            camera_kind=config.kind,
            camera_device=config.device,
            stabilization=args.stabilization,
            lens_notes=args.lens_notes,
            focus_notes=args.focus_notes,
            mount_notes=args.mount_notes,
            checkerboard_columns=args.columns,
            checkerboard_rows=args.rows,
            square_size_mm=args.square_size_mm,
            source_images_sha256=source_images_sha256,
        )
    except (OSError, ValueError, FileExistsError) as exc:
        raise SystemExit(str(exc)) from exc
    print(f"saved calibration to {args.output}")
    print(f"RMS reprojection error: {rms:.4f} pixels")
    print(f"calibration ID: {calibration_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
