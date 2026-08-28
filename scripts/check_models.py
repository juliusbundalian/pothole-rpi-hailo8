#!/usr/bin/env python3
"""Parse both validated HEFs and run one Hailo prediction per model."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
import subprocess
import sys
from typing import Any

import yaml


BUNDLE_ROOT = Path(__file__).resolve().parents[1]
if str(BUNDLE_ROOT) not in sys.path:
    sys.path.insert(0, str(BUNDLE_ROOT))


CommandRunner = Callable[..., subprocess.CompletedProcess[str]]


@dataclass(frozen=True)
class ModelCheckSummary:
    model_set_id: str
    parsed_hefs: int
    predictions: int


def _single_hef(directory: Path, label: str) -> Path:
    directory = Path(directory)
    try:
        hefs: list[Path] = []
        for path in directory.rglob("*"):
            if path.suffix.lower() != ".hef":
                continue
            if path.is_symlink():
                raise ValueError(f"{label} export HEF must not be a symlink: {path}")
            if path.is_file():
                hefs.append(path)
        hefs.sort()
    except OSError as exc:
        raise ValueError(f"could not inspect {label} export directory: {directory}") from exc
    if len(hefs) != 1:
        raise ValueError(f"{label} export directory must contain exactly one HEF")
    return hefs[0]


def _parse_hef(path: Path, runner: CommandRunner, timeout: float) -> None:
    command = ["hailortcli", "parse-hef", str(path)]
    try:
        completed = runner(
            command,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"parse-hef timed out for {path} after {timeout:g}s") from exc
    except OSError as exc:
        raise RuntimeError(f"could not run hailortcli parse-hef for {path}: {exc}") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip() or "no diagnostic output"
        raise RuntimeError(
            f"parse-hef failed for {path} with exit {completed.returncode}: {detail}"
        )


def _default_yolo_factory(path: str, *, task: str) -> Any:
    try:
        from ultralytics import YOLO
    except ImportError as exc:
        raise RuntimeError("Ultralytics is required for individual model checks") from exc
    return YOLO(path, task=task)


def _synthetic_frame() -> Any:
    try:
        import numpy as np
    except ImportError as exc:  # pragma: no cover - NumPy is a bundle dependency
        raise RuntimeError("NumPy is required for individual model checks") from exc
    return np.zeros((640, 640, 3), dtype=np.uint8)


def _predict_once(model: Any, frame: Any, label: str) -> None:
    predict = getattr(model, "predict", None)
    if not callable(predict):
        raise RuntimeError(f"{label} model has no prediction interface")
    try:
        results = predict(frame, imgsz=640, verbose=False)
    except Exception as exc:
        raise RuntimeError(f"{label} individual inference failed") from exc
    if not isinstance(results, Sequence) or isinstance(results, (str, bytes)) or len(results) != 1:
        raise RuntimeError(f"{label} inference must return exactly one result")
    auto_backend = getattr(getattr(model, "predictor", None), "model", None)
    backend = getattr(auto_backend, "backend", None)
    backend_type = type(backend)
    if (
        getattr(auto_backend, "format", None) != "hailo"
        or backend_type.__name__ != "HailoBackend"
        or backend_type.__module__ != "ultralytics.nn.backends.hailo"
    ):
        raise RuntimeError(f"{label} prediction must realize the Ultralytics Hailo backend")
    _validate_result(results[0], label, frame)


def _close_hailo_model(model: Any) -> None:
    """Close the lazy Ultralytics Hailo stack before interpreter shutdown."""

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


def _as_numpy(value: Any, field: str) -> Any:
    try:
        import numpy as np

        detach = getattr(value, "detach", None)
        value = detach() if callable(detach) else value
        cpu = getattr(value, "cpu", None)
        value = cpu() if callable(cpu) else value
        numpy_method = getattr(value, "numpy", None)
        return np.asarray(numpy_method() if callable(numpy_method) else value)
    except Exception as exc:
        raise RuntimeError(f"{field} is not valid tensor data") from exc


def _validate_result(result: Any, label: str, frame: Any) -> None:
    import numpy as np

    if label == "segmentation":
        boxes = getattr(result, "boxes", None)
        confidence_data = getattr(boxes, "conf", None)
        if confidence_data is None:
            raise RuntimeError("segmentation result requires boxes.conf")
        confidences = _as_numpy(confidence_data, "segmentation boxes.conf")
        if (
            confidences.ndim != 1
            or not np.issubdtype(confidences.dtype, np.floating)
            or not np.all(np.isfinite(confidences))
            or np.any((confidences < 0.0) | (confidences > 1.0))
        ):
            raise RuntimeError("segmentation result boxes.conf must be finite 1-D probabilities")
        masks_container = getattr(result, "masks", None)
        if masks_container is None and confidences.size == 0:
            return
        masks_data = getattr(masks_container, "data", None)
        if masks_data is None:
            raise RuntimeError("segmentation result requires masks.data when detections exist")
        masks = _as_numpy(masks_data, "segmentation masks.data")
        if (
            masks.ndim != 3
            or masks.shape[0] != confidences.shape[0]
            or masks.shape[1] < 1
            or masks.shape[2] < 1
            or not np.all(np.isfinite(masks))
        ):
            raise RuntimeError("segmentation result masks must match boxes.conf")
        return

    depth_container = getattr(result, "depth", None)
    depth_data = getattr(depth_container, "data", None)
    if depth_data is None:
        raise RuntimeError("depth result requires depth.data")
    depth = np.squeeze(_as_numpy(depth_data, "depth.data"))
    if (
        depth.ndim != 2
        or depth.shape[0] < 1
        or depth.shape[1] < 1
        or not np.issubdtype(depth.dtype, np.floating)
        or not np.all(np.isfinite(depth))
        or np.any(depth <= 0.0)
    ):
        raise RuntimeError("depth result depth.data must be a positive finite 2-D map")


def _run_prediction_worker(
    export_directory: Path,
    label: str,
    runner: CommandRunner,
    timeout: float,
) -> None:
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--predict-export",
        str(export_directory),
        "--prediction-label",
        label,
    ]
    try:
        completed = runner(
            command,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"{label} individual inference timed out after {timeout:g}s"
        ) from exc
    except OSError as exc:
        raise RuntimeError(f"could not start {label} inference worker: {exc}") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip() or "no diagnostic output"
        raise RuntimeError(
            f"{label} individual inference failed with exit "
            f"{completed.returncode}: {detail}"
        )


def check_model_set(
    model_set: Any,
    *,
    runner: CommandRunner = subprocess.run,
    yolo_factory: Callable[..., Any] | None = None,
    timeout: float = 30.0,
    frame: Any | None = None,
) -> ModelCheckSummary:
    """Run ordered HEF parsing before either individual model prediction."""

    if timeout <= 0:
        raise ValueError("timeout must be positive")
    segmentation_hef = _single_hef(model_set.segmentation_dir, "segmentation")
    depth_hef = _single_hef(model_set.depth_dir, "depth")
    _parse_hef(segmentation_hef, runner, timeout)
    _parse_hef(depth_hef, runner, timeout)

    if yolo_factory is None:
        _run_prediction_worker(
            model_set.segmentation_dir, "segmentation", runner, timeout
        )
        _run_prediction_worker(model_set.depth_dir, "depth", runner, timeout)
    else:
        inference_frame = _synthetic_frame() if frame is None else frame
        try:
            segmentation_model = yolo_factory(
                str(model_set.segmentation_dir), task="segment"
            )
            depth_model = yolo_factory(str(model_set.depth_dir), task="depth")
        except Exception as exc:
            if isinstance(exc, RuntimeError):
                raise
            raise RuntimeError("could not load Hailo export directories") from exc
        _predict_once(segmentation_model, inference_frame, "segmentation")
        _predict_once(depth_model, inference_frame, "depth")
    return ModelCheckSummary(
        model_set_id=model_set.model_set_id,
        parsed_hefs=2,
        predictions=2,
    )


def _model_set_from_runtime(runtime_path: Path) -> Path:
    try:
        raw = yaml.safe_load(runtime_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"could not read runtime YAML: {runtime_path}") from exc
    except yaml.YAMLError as exc:
        raise ValueError(f"could not parse runtime YAML: {runtime_path}") from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("models"), dict):
        raise ValueError("runtime YAML must contain a models mapping")
    value = raw["models"].get("model_set")
    if not isinstance(value, str) or not value.strip():
        raise ValueError("runtime models.model_set must be a non-empty path")
    path = Path(value)
    return path if path.is_absolute() else BUNDLE_ROOT / path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("MODEL_SET", nargs="?", type=Path, help="validated model-set directory")
    parser.add_argument(
        "--runtime-config",
        type=Path,
        help="read model-set path from runtime YAML",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="timeout for each parse-hef and individual prediction (default: 30)",
    )
    parser.add_argument("--predict-export", type=Path, help=argparse.SUPPRESS)
    parser.add_argument(
        "--prediction-label",
        choices=("segmentation", "depth"),
        help=argparse.SUPPRESS,
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.predict_export is not None:
        if args.prediction_label is None:
            parser.error("--predict-export requires --prediction-label")
        model = None
        try:
            task = "segment" if args.prediction_label == "segmentation" else "depth"
            model = _default_yolo_factory(str(args.predict_export), task=task)
            _predict_once(model, _synthetic_frame(), args.prediction_label)
        except (RuntimeError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        finally:
            if model is not None:
                _close_hailo_model(model)
        print(f"prediction={args.prediction_label}")
        return 0
    if args.prediction_label is not None:
        parser.error("--prediction-label requires --predict-export")
    if args.MODEL_SET is not None and args.runtime_config is not None:
        parser.error("MODEL_SET and --runtime-config are mutually exclusive")
    if not 0 < args.timeout <= 300:
        parser.error("timeout must be in (0, 300] seconds")
    try:
        model_set_path = (
            args.MODEL_SET
            if args.MODEL_SET is not None
            else _model_set_from_runtime(
                args.runtime_config or BUNDLE_ROOT / "config" / "runtime.yaml"
            )
        )
        from pothole_runtime.model_manifest import load_and_validate_model_set

        model_set = load_and_validate_model_set(model_set_path)
        summary = check_model_set(model_set, timeout=args.timeout)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"model_set_id={summary.model_set_id}")
    print(f"parsed_hefs={summary.parsed_hefs}")
    print(f"individual_predictions={summary.predictions}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["ModelCheckSummary", "check_model_set"]
