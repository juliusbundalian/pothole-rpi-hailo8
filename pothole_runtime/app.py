"""Compose and run the live, Hailo-only pothole measurement pipeline.

Hardware and OpenCV integrations live behind small default adapters.  Merely
importing this module (including for ``--help``) therefore does not import
Picamera2, OpenCV, Ultralytics, or Hailo libraries.
"""

from __future__ import annotations

import argparse
from collections import deque
from contextlib import ExitStack
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from importlib import metadata as importlib_metadata
from pathlib import Path
import platform
import subprocess
import sys
import time
from typing import Any, Callable


BUNDLE_ROOT = Path(__file__).resolve().parents[1]
if __package__ in {None, ""}:
    if str(BUNDLE_ROOT) not in sys.path:
        sys.path.insert(0, str(BUNDLE_ROOT))
    __package__ = "pothole_runtime"

from .config import CameraConfig, ModelConfig, OutputConfig, RuntimeConfig
from .diagnostics import FrameTimings


DEFAULT_RUNTIME_CONFIG = BUNDLE_ROOT / "config" / "runtime.yaml"
DEFAULT_CAMERA_CONFIGS = {
    "dji": BUNDLE_ROOT / "config" / "dji-action4.sample.yaml",
    "global-shutter": BUNDLE_ROOT / "config" / "global-shutter.sample.yaml",
}


def _report_warning(message: str) -> None:
    print(f"WARNING: {message}", file=sys.stderr)


def _load_model_set(path: Path) -> Any:
    from .model_manifest import load_and_validate_model_set

    return load_and_validate_model_set(path)


def _load_models(model_set: Any, config: ModelConfig) -> Any:
    from .inference import HailoModels

    loaded: list[Any] = []

    def tracking_yolo_factory(path: str, *, task: str) -> Any:
        try:
            from ultralytics import YOLO
        except ImportError as exc:
            raise RuntimeError("Ultralytics is required to load Hailo models") from exc
        model = YOLO(path, task=task)
        loaded.append(model)
        return model

    try:
        return HailoModels.load(
            model_set,
            yolo_factory=tracking_yolo_factory,
            imgsz=config.imgsz,
            confidence=config.confidence,
        )
    except BaseException:
        for model in reversed(loaded):
            try:
                _close_ultralytics_model(model)
            except BaseException:
                pass
        raise


def _close_ultralytics_model(model: Any) -> None:
    """Close the Hailo backend ExitStack created lazily by Ultralytics."""

    predictor = getattr(model, "predictor", None)
    auto_backend = getattr(predictor, "model", None)
    hailo_backend = getattr(auto_backend, "backend", None)
    stack = getattr(hailo_backend, "_stack", None)
    close = getattr(stack, "close", None)
    if callable(close):
        close()
        try:
            hailo_backend._stack = None
        except (AttributeError, TypeError):
            pass


def _close_models(models: Any) -> None:
    """Release an injected model owner or both production Hailo backends."""

    close = getattr(models, "close", None)
    if callable(close):
        close()
        return
    first_error: BaseException | None = None
    for attribute in ("_depth_model", "_segmentation_model"):
        model = getattr(models, attribute, None)
        if model is None:
            continue
        try:
            _close_ultralytics_model(model)
        except BaseException as exc:
            first_error = first_error or exc
    if first_error is not None:
        raise first_error


def _make_scheduler(models: Any, config: ModelConfig) -> Any:
    from .inference import InferenceScheduler

    return InferenceScheduler(
        models,
        depth_interval=config.depth_interval,
        max_depth_age_frames=config.max_depth_age_frames,
    )


def _prepare_models(models: Any, config: ModelConfig, device_manager: Any) -> None:
    """Initialize both lazy Hailo backends before camera acquisition."""

    try:
        import numpy as np
    except ImportError as exc:  # pragma: no cover - NumPy is a runtime dependency
        raise RuntimeError("NumPy is required to prepare Hailo models") from exc
    frame = np.zeros((config.imgsz, config.imgsz, 3), dtype=np.uint8)
    with device_manager.borrow_for_ultralytics():
        models.segment(frame)
    with device_manager.borrow_for_ultralytics():
        models.depth(frame, 0)


def _open_hailo_device() -> Any:
    from .hailo_device import open_shared_hailo_device

    return open_shared_hailo_device()


def _open_outputs(config: OutputConfig, metadata: dict[str, object]) -> Any:
    from .output import RunOutputs

    return RunOutputs.open(config, metadata)


def _create_camera(config: CameraConfig) -> Any:
    from .cameras import create_camera

    return create_camera(config)


def _load_calibration(path: Path, config: CameraConfig) -> tuple[Any, str]:
    from .calibration_loader import load_calibration_snapshot

    return load_calibration_snapshot(path, config)


def _undistort_frame(frame: Any, calibration: Any) -> Any:
    try:
        import cv2
    except ImportError as exc:  # pragma: no cover - exercised on the Pi host
        raise RuntimeError("OpenCV is required for calibrated capture") from exc
    return cv2.undistort(
        frame,
        calibration.camera_matrix,
        calibration.distortion_coefficients,
    )


def _measure_frame(inference: Any, calibration: Any, frame_shape: tuple[int, int]) -> list[Any]:
    from .measurement import measure_frame

    return measure_frame(inference, calibration, frame_shape)


def _annotate_frame(
    frame: Any,
    inference: Any,
    measurements: list[Any],
    rolling_fps: float,
) -> Any:
    from .output import annotate_frame

    return annotate_frame(
        frame,
        inference,
        measurements,
        rolling_fps=rolling_fps,
    )


def _measurement_record(measurement: Any, **provenance: Any) -> dict[str, object]:
    from .measurement import measurement_record

    return measurement_record(measurement, **provenance)


def _read_key() -> int:
    try:
        import cv2
    except ImportError as exc:  # pragma: no cover - exercised on the Pi host
        raise RuntimeError("OpenCV is required for live preview") from exc
    return int(cv2.waitKey(1))


def _distribution_version(*names: str) -> str:
    for name in names:
        try:
            return importlib_metadata.version(name)
        except importlib_metadata.PackageNotFoundError:
            continue
    return "unavailable"


def _bounded_version(command: list[str], timeout: float = 5.0) -> str:
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return f"unavailable (timed out after {timeout:g}s)"
    except OSError as exc:
        return f"unavailable ({exc})"
    output = (completed.stdout or completed.stderr).strip()
    if completed.returncode != 0:
        detail = output.splitlines()[0][:200] if output else "no output"
        return f"unavailable (exit {completed.returncode}: {detail})"
    return output.splitlines()[0][:200] if output else "unknown"


def _module_version(module: str) -> str:
    code = (
        "import importlib; "
        f"module = importlib.import_module({module!r}); "
        "print(getattr(module, '__version__', 'unknown'))"
    )
    return _bounded_version([sys.executable, "-c", code])


def _operating_system_metadata() -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        text = Path("/etc/os-release").read_text(encoding="utf-8")
    except OSError:
        text = ""
    for raw_line in text.splitlines():
        if "=" not in raw_line or raw_line.lstrip().startswith("#"):
            continue
        key, value = raw_line.split("=", 1)
        if key in {"PRETTY_NAME", "VERSION_ID", "VERSION_CODENAME"}:
            values[key.lower()] = value.strip().strip("\"'")
    return {
        "system": platform.system(),
        "release": platform.release(),
        "machine": platform.machine(),
        **values,
    }


def _collect_provenance(config: RuntimeConfig) -> dict[str, object]:
    camera_module = "cv2" if config.camera.kind == "dji" else "picamera2"
    return {
        "operating_system": _operating_system_metadata(),
        "runtime_versions": {
            "python": platform.python_version(),
            "hailort": _bounded_version(["hailortcli", "--version"]),
            "ultralytics": _distribution_version("ultralytics"),
            "numpy": _distribution_version("numpy"),
            "pyyaml": _distribution_version("PyYAML"),
        },
        "camera_runtime": {
            "backend": config.camera.backend,
            "module": camera_module,
            "version": _module_version(camera_module),
        },
    }


@dataclass
class AppDependencies:
    """Injectable boundaries for host tests and hardware-specific runtime work."""

    model_set_loader: Callable[[Path], Any] = _load_model_set
    model_loader: Callable[[Any, ModelConfig], Any] = _load_models
    model_preparer: Callable[[Any, ModelConfig, Any], None] = _prepare_models
    hailo_device_factory: Callable[[], Any] = _open_hailo_device
    scheduler_factory: Callable[[Any, ModelConfig], Any] = _make_scheduler
    outputs_factory: Callable[[OutputConfig, dict[str, object]], Any] = _open_outputs
    camera_factory: Callable[[CameraConfig], Any] = _create_camera
    calibration_loader: Callable[[Path, CameraConfig], tuple[Any, str]] = _load_calibration
    undistort_frame: Callable[[Any, Any], Any] = _undistort_frame
    measure_frame: Callable[[Any, Any, tuple[int, int]], list[Any]] = _measure_frame
    annotate_frame: Callable[[Any, Any, list[Any], float], Any] = _annotate_frame
    measurement_record: Callable[..., dict[str, object]] = _measurement_record
    model_closer: Callable[[Any], None] = _close_models
    warning_reporter: Callable[[str], None] = _report_warning
    provenance_collector: Callable[[RuntimeConfig], dict[str, object]] = _collect_provenance
    read_key: Callable[[], int] = _read_key
    perf_counter: Callable[[], float] = time.perf_counter
    event_processor: Any | None = None
    max_frames: int = 0


@dataclass(frozen=True)
class RunSummary:
    """Bounded run result using averages from the final rolling window."""

    frames: int
    segmentation_latency_ms: float
    depth_latency_ms: float
    frame_latency_ms: float
    rolling_fps: float
    interrupted: bool = False

    @property
    def average_segmentation_latency_ms(self) -> float:
        return self.segmentation_latency_ms

    @property
    def average_depth_latency_ms(self) -> float:
        return self.depth_latency_ms

    @property
    def average_frame_latency_ms(self) -> float:
        return self.frame_latency_ms


class _RollingMetrics:
    def __init__(self, window: int = 30) -> None:
        self._timestamps: deque[float] = deque(maxlen=window + 1)
        self._segmentation_ms: deque[float] = deque(maxlen=window)
        self._depth_ms: deque[float] = deque(maxlen=window)
        self._frame_ms: deque[float] = deque(maxlen=window)

    def update_fps(self, now: float) -> float:
        self._timestamps.append(now)
        if len(self._timestamps) < 2:
            return 0.0
        elapsed = self._timestamps[-1] - self._timestamps[0]
        if elapsed <= 0.0:
            return 0.0
        return (len(self._timestamps) - 1) / elapsed

    def add_latencies(self, inference: Any, frame_ms: float) -> None:
        self._segmentation_ms.append(float(inference.segmentation.latency_ms))
        self._depth_ms.append(float(inference.depth.latency_ms))
        self._frame_ms.append(float(frame_ms))

    @staticmethod
    def _average(values: deque[float]) -> float:
        return 0.0 if not values else sum(values) / len(values)

    def summary(self, frames: int, interrupted: bool) -> RunSummary:
        fps = 0.0
        if len(self._timestamps) >= 2:
            elapsed = self._timestamps[-1] - self._timestamps[0]
            if elapsed > 0.0:
                fps = (len(self._timestamps) - 1) / elapsed
        return RunSummary(
            frames=frames,
            segmentation_latency_ms=self._average(self._segmentation_ms),
            depth_latency_ms=self._average(self._depth_ms),
            frame_latency_ms=self._average(self._frame_ms),
            rolling_fps=fps,
            interrupted=interrupted,
        )


def _camera_identity(config: CameraConfig) -> str:
    return (
        f"{config.kind}:{config.backend}:{config.device}:"
        f"{config.width}x{config.height}"
    )


def _load_configured_calibration(
    config: CameraConfig, dependencies: AppDependencies
) -> tuple[Any | None, str | None]:
    path = config.calibration
    if path is None:
        return None, None
    calibration, calibration_id = dependencies.calibration_loader(path, config)
    if getattr(calibration, "calibrated", None) is not True:
        raise ValueError("calibration must declare calibrated: true")
    if getattr(calibration, "image_size", None) != config.capture_size:
        raise ValueError("calibration image size must match capture size")
    return calibration, calibration_id


def _calibration_mapping(value: Any) -> dict[str, object]:
    return {
        "kind": value.kind,
        "dataset": value.dataset,
        "count": value.count,
        "selection_sha256": value.selection_sha256,
    }


def _run_metadata(
    config: RuntimeConfig,
    model_set: Any,
    calibration_id: str | None,
    environment: dict[str, object],
    max_frames: int,
) -> dict[str, object]:
    camera_identity = _camera_identity(config.camera)
    return {
        "schema_version": 1,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "camera": camera_identity,
        "camera_kind": config.camera.kind,
        "camera_backend": config.camera.backend,
        "camera_device": config.camera.device,
        "capture_width": config.camera.width,
        "capture_height": config.camera.height,
        "calibration_id": calibration_id,
        "calibration_status": "calibrated" if calibration_id is not None else "uncalibrated",
        "calibration_path": (
            str(config.camera.calibration) if config.camera.calibration is not None else None
        ),
        "model_set_id": model_set.model_set_id,
        "model_manifest": str(model_set.manifest_path),
        "segmentation_export": str(model_set.segmentation_dir),
        "depth_export": str(model_set.depth_dir),
        "segmentation_source_sha256": model_set.segmentation_source_sha256,
        "depth_source_sha256": model_set.depth_source_sha256,
        "segmentation_hef_sha256": model_set.segmentation_hef_sha256,
        "depth_hef_sha256": model_set.depth_hef_sha256,
        "model_release_status": model_set.release_status,
        "model_warnings": list(model_set.warnings),
        "model_calibration": {
            "segmentation": _calibration_mapping(model_set.segmentation_calibration),
            "depth": _calibration_mapping(model_set.depth_calibration),
        },
        "imgsz": config.models.imgsz,
        "confidence": config.models.confidence,
        "depth_interval": config.models.depth_interval,
        "max_depth_age_frames": config.models.max_depth_age_frames,
        "environment": environment,
        "effective_config": {
            "camera": {
                "kind": config.camera.kind,
                "backend": config.camera.backend,
                "device": config.camera.device,
                "width": config.camera.width,
                "height": config.camera.height,
                "calibration": (
                    str(config.camera.calibration)
                    if config.camera.calibration is not None
                    else None
                ),
                "calibrated": config.camera.calibrated,
            },
            "models": {
                "model_set": str(config.models.model_set),
                "imgsz": config.models.imgsz,
                "confidence": config.models.confidence,
                "depth_interval": config.models.depth_interval,
                "max_depth_age_frames": config.models.max_depth_age_frames,
            },
            "output": {
                "directory": str(config.output.directory),
                "preview": config.output.preview,
                "jsonl": str(config.output.jsonl) if config.output.jsonl is not None else None,
                "run_manifest": (
                    str(config.output.run_manifest)
                    if config.output.run_manifest is not None
                    else None
                ),
                "video": str(config.output.video) if config.output.video is not None else None,
                "fps": config.output.fps,
            },
            "max_frames": max_frames,
        },
    }


def _register_close(stack: ExitStack, resource: Any, label: str) -> None:
    close = getattr(resource, "close", None)
    if not callable(close):
        raise TypeError(f"{label} must expose close()")
    stack.callback(close)


def run(config: RuntimeConfig, dependencies: AppDependencies) -> RunSummary:
    """Run capture until a bound, exit key, or Ctrl+C is reached.

    Validation and model loading happen before output or camera acquisition.
    Every acquired closeable is registered immediately and unwinds in strict
    reverse acquisition order on normal exit, error, or keyboard interrupt.
    """

    config.validate()
    if type(dependencies.max_frames) is not int or dependencies.max_frames < 0:
        raise ValueError("max_frames must be a non-negative integer")

    model_set = dependencies.model_set_loader(config.models.model_set)
    for warning in model_set.warnings:
        dependencies.warning_reporter(f"model set {model_set.model_set_id}: {warning}")
    calibration, calibration_id = _load_configured_calibration(
        config.camera, dependencies
    )
    environment = dependencies.provenance_collector(config)
    metadata = _run_metadata(
        config,
        model_set,
        calibration_id,
        environment,
        dependencies.max_frames,
    )
    camera_identity = _camera_identity(config.camera)
    metrics = _RollingMetrics()
    frames = 0
    interrupted = False

    try:
        with ExitStack() as stack:
            models = dependencies.model_loader(model_set, config.models)
            with ExitStack() as model_guard:
                model_guard.callback(dependencies.model_closer, models)
                device_manager = dependencies.hailo_device_factory()
                _register_close(stack, device_manager, "shared Hailo device")
                stack.callback(dependencies.model_closer, models)
                model_guard.pop_all()
            dependencies.model_preparer(models, config.models, device_manager)
            scheduler = dependencies.scheduler_factory(models, config.models)

            camera = dependencies.camera_factory(config.camera)
            _register_close(stack, camera, "camera")
            camera.start()

            outputs = dependencies.outputs_factory(config.output, metadata)
            _register_close(stack, outputs, "outputs")
            timing_path = (config.output.jsonl or config.output.directory / "run.jsonl").with_suffix(".timings.jsonl")
            timings = stack.enter_context(FrameTimings(timing_path))

            while dependencies.max_frames == 0 or frames < dependencies.max_frames:
                frame_started = dependencies.perf_counter()
                frame = camera.read()
                if calibration is not None:
                    frame = dependencies.undistort_frame(frame, calibration)
                captured_at = dependencies.perf_counter()
                inference = scheduler.process(frame, frames)
                inferred_at = dependencies.perf_counter()
                measurements = dependencies.measure_frame(
                    inference,
                    calibration,
                    (config.camera.height, config.camera.width),
                )
                measured_at = dependencies.perf_counter()
                rolling_fps = metrics.update_fps(dependencies.perf_counter())
                annotated = dependencies.annotate_frame(
                    frame,
                    inference,
                    measurements,
                    rolling_fps,
                )
                records = [
                    dependencies.measurement_record(
                        measurement,
                        frame_index=frames,
                        camera_identity=camera_identity,
                        calibration_id=calibration_id,
                        model_set=model_set,
                        inference=inference,
                    )
                    for measurement in measurements
                ]
                annotated_at = dependencies.perf_counter()
                if dependencies.event_processor is not None:
                    dependencies.event_processor.process_frame(
                        frame_index=frames,
                        frame_monotonic=frame_started,
                        annotated_frame=annotated,
                        masks=inference.segmentation.masks,
                        measurements=measurements,
                    )
                persisted_at = dependencies.perf_counter()
                outputs.write_frame(frames, annotated, records)
                frame_finished = dependencies.perf_counter()
                timings.write({
                    "frame_index": frames, "timestamp": datetime.now(timezone.utc).isoformat(),
                    "frame_monotonic": frame_started, "observation_count": len(measurements),
                    "capture_ms": (captured_at - frame_started) * 1000,
                    "inference_ms": (inferred_at - captured_at) * 1000,
                    "measurement_ms": (measured_at - inferred_at) * 1000,
                    "annotation_output_ms": ((annotated_at - measured_at) + (frame_finished - persisted_at)) * 1000,
                    "event_persistence_ms": (persisted_at - annotated_at) * 1000,
                    "total_processing_ms": (frame_finished - frame_started) * 1000,
                    "segmentation_ms": inference.segmentation.latency_ms,
                    "depth_ms": inference.depth.latency_ms if inference.depth_age_frames == 0 else 0.0,
                })
                metrics.add_latencies(
                    inference,
                    max(0.0, (frame_finished - frame_started) * 1_000.0),
                )
                frames += 1

                if config.output.preview:
                    key = dependencies.read_key() & 0xFF
                    if key in {ord("q"), ord("Q"), 27}:
                        break
    except KeyboardInterrupt:
        interrupted = True

    return metrics.summary(frames, interrupted)


def _non_negative_int(value: str) -> int:
    try:
        converted = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if converted < 0:
        raise argparse.ArgumentTypeError("must be non-negative")
    return converted


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--camera",
        choices=tuple(DEFAULT_CAMERA_CONFIGS),
        default="global-shutter",
        help="sample camera configuration to use unless --camera-config is supplied",
    )
    parser.add_argument(
        "--runtime-config",
        type=Path,
        default=DEFAULT_RUNTIME_CONFIG,
        help="runtime YAML path",
    )
    parser.add_argument(
        "--camera-config",
        type=Path,
        help="explicit camera YAML path (overrides --camera sample selection)",
    )
    parser.add_argument("--model-set", type=Path, help="validated model-set directory")
    recording = parser.add_mutually_exclusive_group()
    recording.add_argument("--record", type=Path, help="new annotated video path")
    recording.add_argument(
        "--no-record",
        action="store_true",
        help="disable video recording configured by runtime YAML",
    )
    parser.add_argument("--jsonl", type=Path, help="new JSONL output path")
    parser.add_argument("--run-manifest", type=Path, help="new run manifest path")
    parser.add_argument(
        "--max-frames",
        type=_non_negative_int,
        default=0,
        help="frame bound; zero runs until stopped",
    )
    preview_options = parser.add_mutually_exclusive_group()
    preview_options.add_argument("--preview", action="store_true", help="enable the live OpenCV preview")
    preview_options.add_argument(
        "--no-preview",
        action="store_true",
        help="disable the live OpenCV preview",
    )
    return parser


def config_from_args(args: argparse.Namespace) -> RuntimeConfig:
    """Load YAML and apply only typed immutable CLI replacements."""

    camera_path = args.camera_config or DEFAULT_CAMERA_CONFIGS[args.camera]
    config = RuntimeConfig.from_files(args.runtime_config, camera_path)
    models = config.models
    if args.model_set is not None:
        models = replace(models, model_set=args.model_set)

    output_changes: dict[str, object] = {}
    if args.no_record:
        output_changes["video"] = None
    elif args.record is not None:
        output_changes["video"] = args.record
    if args.jsonl is not None:
        output_changes["jsonl"] = args.jsonl
    if args.run_manifest is not None:
        output_changes["run_manifest"] = args.run_manifest
    if args.no_preview:
        output_changes["preview"] = False
    elif args.preview:
        output_changes["preview"] = True
    output = replace(config.output, **output_changes)
    effective = replace(config, models=models, output=output)
    effective.validate()
    return effective


def main(
    argv: list[str] | None = None,
    dependencies: AppDependencies | None = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        config = config_from_args(args)
        effective_dependencies = replace(
            dependencies or AppDependencies(), max_frames=args.max_frames
        )
        summary = run(config, effective_dependencies)
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(
        f"frames={summary.frames} "
        f"segmentation_ms={summary.segmentation_latency_ms:.2f} "
        f"depth_ms={summary.depth_latency_ms:.2f} "
        f"frame_ms={summary.frame_latency_ms:.2f} "
        f"fps={summary.rolling_fps:.2f}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "AppDependencies",
    "RunSummary",
    "build_parser",
    "config_from_args",
    "main",
    "run",
]
