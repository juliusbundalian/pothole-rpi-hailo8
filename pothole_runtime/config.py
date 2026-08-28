"""Validated, immutable configuration for the Raspberry Pi Hailo bundle."""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
from typing import Any, Mapping

import yaml


YamlMapping = Mapping[str, Any]


def _load_mapping(path: Path, label: str) -> YamlMapping:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"could not read {label} YAML: {path}") from exc
    except yaml.YAMLError as exc:
        raise ValueError(f"could not parse {label} YAML: {path}") from exc
    if not isinstance(raw, Mapping):
        raise ValueError(f"{label} YAML must contain a mapping")
    return raw


def _required(mapping: YamlMapping, name: str, label: str) -> Any:
    try:
        return mapping[name]
    except KeyError as exc:
        raise ValueError(f"missing {label} field: {name}") from exc


def _required_alias(mapping: YamlMapping, names: tuple[str, ...], label: str) -> Any:
    for name in names:
        if name in mapping:
            return mapping[name]
    raise ValueError(f"missing {label} field: {names[0]}")


def _as_int(value: Any, field: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be an integer")
    try:
        converted = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be an integer") from exc
    if isinstance(value, float) and not value.is_integer():
        raise ValueError(f"{field} must be an integer")
    return converted


def _as_float(value: Any, field: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be numeric")
    try:
        converted = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be a number") from exc
    return converted


def _as_bool(value: Any, field: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "yes", "1"}:
            return True
        if lowered in {"false", "no", "0"}:
            return False
    raise ValueError(f"{field} must be a boolean")


def _as_path(value: Any, field: str) -> Path:
    if not isinstance(value, (str, Path)) or not str(value).strip():
        raise ValueError(f"{field} must be a non-empty path")
    return Path(value)


@dataclass(frozen=True)
class CameraConfig:
    """Capture device and optional calibration configuration."""

    kind: str
    backend: str
    device: str
    width: int
    height: int
    calibration: Path | None
    calibrated: bool = False

    @property
    def capture_size(self) -> tuple[int, int]:
        return (self.width, self.height)

    @property
    def capture_width(self) -> int:
        return self.width

    @property
    def capture_height(self) -> int:
        return self.height

    @property
    def calibration_file(self) -> Path | None:
        return self.calibration

    @property
    def calibration_path(self) -> Path | None:
        return self.calibration

    @property
    def calibration_status(self) -> str:
        return "calibrated" if self.calibrated else "uncalibrated"


@dataclass(frozen=True)
class ModelConfig:
    """Compiled model set and inference scheduling parameters."""

    model_set: Path
    imgsz: int
    confidence: float
    depth_interval: int
    max_depth_age_frames: int


@dataclass(frozen=True)
class OutputConfig:
    """Structured output, optional video, and live preview settings."""

    directory: Path
    preview: bool
    jsonl: Path | None = None
    run_manifest: Path | None = None
    video: Path | None = None
    fps: float = 30.0

    @property
    def output_dir(self) -> Path:
        return self.directory


@dataclass(frozen=True)
class RuntimeConfig:
    """Complete runtime configuration loaded from two YAML documents."""

    camera: CameraConfig
    models: ModelConfig
    output: OutputConfig

    @classmethod
    def from_files(cls, runtime_path: Path, camera_path: Path) -> "RuntimeConfig":
        runtime_raw = _load_mapping(Path(runtime_path), "runtime")
        camera_path = Path(camera_path)
        camera_raw = _load_mapping(camera_path, "camera")

        camera_section = camera_raw.get("camera", camera_raw)
        if not isinstance(camera_section, Mapping):
            raise ValueError("camera field must contain a mapping")
        models_raw = _required(runtime_raw, "models", "runtime")
        output_raw = _required(runtime_raw, "output", "runtime")
        if not isinstance(models_raw, Mapping):
            raise ValueError("runtime models field must contain a mapping")
        if not isinstance(output_raw, Mapping):
            raise ValueError("runtime output field must contain a mapping")

        calibration_value = _required_alias(camera_section, ("calibration", "calibration_file"), "camera")
        calibration = None if calibration_value is None else _as_path(calibration_value, "calibration")
        if calibration is not None and not calibration.is_absolute():
            calibration = (camera_path.parent / calibration).resolve()
        calibrated = False
        if calibration is not None:
            calibration_raw = _load_mapping(calibration, "calibration")
            calibrated = _as_bool(calibration_raw.get("calibrated", False), "calibrated")
        camera = CameraConfig(
            kind=str(_required(camera_section, "kind", "camera")),
            backend=str(_required(camera_section, "backend", "camera")),
            device=str(_required(camera_section, "device", "camera")),
            width=_as_int(
                _required_alias(camera_section, ("width", "capture_width"), "camera"),
                "width",
            ),
            height=_as_int(
                _required_alias(camera_section, ("height", "capture_height"), "camera"),
                "height",
            ),
            calibration=calibration,
            calibrated=calibrated,
        )
        models = ModelConfig(
            model_set=_as_path(_required(models_raw, "model_set", "models"), "model_set"),
            imgsz=_as_int(_required(models_raw, "imgsz", "models"), "imgsz"),
            confidence=_as_float(
                _required(models_raw, "confidence", "models"), "confidence"
            ),
            depth_interval=_as_int(
                _required(models_raw, "depth_interval", "models"), "depth_interval"
            ),
            max_depth_age_frames=_as_int(
                _required(models_raw, "max_depth_age_frames", "models"),
                "max_depth_age_frames",
            ),
        )
        jsonl_value = output_raw.get("jsonl")
        manifest_value = output_raw.get("run_manifest")
        video_value = output_raw.get("video")
        try:
            output_fps = _as_float(output_raw.get("fps", 30.0), "output fps")
        except ValueError as exc:
            raise ValueError("output fps must be a positive finite number") from exc
        output = OutputConfig(
            directory=_as_path(_required(output_raw, "directory", "output"), "directory"),
            preview=_as_bool(_required(output_raw, "preview", "output"), "preview"),
            jsonl=None if jsonl_value is None else _as_path(jsonl_value, "jsonl"),
            run_manifest=(
                None
                if manifest_value is None
                else _as_path(manifest_value, "run_manifest")
            ),
            video=None if video_value is None else _as_path(video_value, "video"),
            fps=output_fps,
        )
        config = cls(camera=camera, models=models, output=output)
        config.validate()
        return config

    def validate(self) -> None:
        if self.camera.kind not in {"dji", "global-shutter"}:
            raise ValueError("camera kind must be one of: dji, global-shutter")
        required_backend = {
            "dji": "uvc",
            "global-shutter": "picamera2",
        }[self.camera.kind]
        if self.camera.backend != required_backend:
            raise ValueError(
                f"camera kind '{self.camera.kind}' requires backend "
                f"'{required_backend}'"
            )
        if self.camera.width <= 0 or self.camera.height <= 0:
            raise ValueError("camera dimensions must be positive")
        if self.models.imgsz != 640:
            raise ValueError("compiled input size must be 640")
        if self.models.depth_interval < 1:
            raise ValueError("depth_interval must be at least 1")
        if self.models.max_depth_age_frames < self.models.depth_interval:
            raise ValueError(
                "max_depth_age_frames must be at least depth_interval"
            )
        if not math.isfinite(self.models.confidence) or not (0.0 < self.models.confidence <= 1.0):
            raise ValueError("confidence must be in (0, 1]")
        if not math.isfinite(self.output.fps) or self.output.fps <= 0:
            raise ValueError("output fps must be a positive finite number")
        if self.camera.calibration is not None:
            self._validate_calibration()
        elif self.camera.calibrated:
            raise ValueError("calibrated status requires a calibration file")

    def _validate_calibration(self) -> None:
        assert self.camera.calibration is not None
        calibration_raw = _load_mapping(self.camera.calibration, "calibration")
        if not self.camera.calibrated:
            raise ValueError("calibration must declare calibrated: true")
        try:
            image_width = _as_int(_required(calibration_raw, "image_width", "calibration"), "image_width")
            image_height = _as_int(
                _required(calibration_raw, "image_height", "calibration"), "image_height"
            )
        except ValueError:
            raise
        if (image_width, image_height) != self.camera.capture_size:
            raise ValueError("calibration image size must match capture size")
