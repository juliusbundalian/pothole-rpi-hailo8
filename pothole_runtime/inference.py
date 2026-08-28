"""Hailo-only model adapters and deterministic depth-cache scheduling."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
import time
from typing import Protocol

import numpy as np

from .model_manifest import (
    DEPTH_EXPORT_DIRECTORY,
    SEGMENTATION_EXPORT_DIRECTORY,
    ModelManifestError,
    ModelSet,
    load_and_validate_model_set,
)


class InferenceError(RuntimeError):
    """Raised when accelerator output cannot satisfy the runtime contract."""


@dataclass(frozen=True)
class SegmentationOutput:
    """Decoded segmentation tensors at their model-provided resolution."""

    masks: np.ndarray
    confidences: np.ndarray
    latency_ms: float


@dataclass(frozen=True)
class DepthOutput:
    """Decoded depth tensor and the frame from which it was inferred."""

    depth_m: np.ndarray
    latency_ms: float
    source_frame: int


@dataclass(frozen=True)
class FrameInference:
    """Segmentation for the current frame paired with bounded-age depth."""

    segmentation: SegmentationOutput
    depth: DepthOutput
    depth_age_frames: int


class InferenceModels(Protocol):
    """Minimal model boundary consumed by :class:`InferenceScheduler`."""

    def segment(self, frame: np.ndarray) -> SegmentationOutput:
        """Run segmentation for one frame."""

    def depth(self, frame: np.ndarray, source_frame: int) -> DepthOutput:
        """Run depth estimation for one frame."""


def _to_numpy(value: object, field: str) -> np.ndarray:
    """Convert a NumPy or torch-like tensor without importing torch."""

    try:
        tensor = value
        detach = getattr(tensor, "detach", None)
        if callable(detach):
            tensor = detach()
        cpu = getattr(tensor, "cpu", None)
        if callable(cpu):
            tensor = cpu()
        numpy_method = getattr(tensor, "numpy", None)
        array = numpy_method() if callable(numpy_method) else np.asarray(tensor)
        return np.asarray(array)
    except Exception as exc:
        raise InferenceError(f"{field} could not be converted to NumPy") from exc


def _float32_array(array: np.ndarray, field: str) -> np.ndarray:
    with np.errstate(over="ignore", under="ignore", invalid="ignore"):
        converted = np.ascontiguousarray(array, dtype=np.float32)
    if not np.all(np.isfinite(converted)):
        raise InferenceError(
            f"{field} must remain finite after float32 conversion"
        )
    return converted


def _floating_array(value: object, field: str) -> np.ndarray:
    array = _to_numpy(value, field)
    if not np.issubdtype(array.dtype, np.floating):
        raise InferenceError(f"{field} must have a floating-point dtype")
    if not np.all(np.isfinite(array)):
        raise InferenceError(f"{field} must contain only finite values")
    return _float32_array(array, field)


def _confidence_array(value: object) -> np.ndarray:
    field = "segmentation confidences"
    array = _to_numpy(value, field)
    if not np.issubdtype(array.dtype, np.floating):
        raise InferenceError(f"{field} must have a floating-point dtype")
    if array.ndim != 1:
        raise InferenceError(f"{field} must be one-dimensional")
    if not np.all(np.isfinite(array)):
        raise InferenceError(f"{field} must contain only finite values")
    if np.any((array < 0.0) | (array > 1.0)):
        raise InferenceError(f"{field} must be in [0, 1]")

    converted = _float32_array(array, field)
    if converted.ndim != 1:
        raise InferenceError(f"{field} must remain one-dimensional")
    if not np.all(np.isfinite(converted)):
        raise InferenceError(
            f"{field} must remain finite after float32 conversion"
        )
    if np.any((converted < 0.0) | (converted > 1.0)):
        raise InferenceError(
            f"{field} must remain in [0, 1] after float32 conversion"
        )
    return converted


def _segmentation_mask_array(value: object) -> np.ndarray:
    field = "segmentation masks"
    array = _to_numpy(value, field)
    if np.issubdtype(array.dtype, np.floating):
        if not np.all(np.isfinite(array)):
            raise InferenceError(f"{field} must contain only finite values")
        return _float32_array(array, field)
    binary_integer = array.dtype in {np.dtype(np.uint8), np.dtype(np.bool_)}
    if not binary_integer:
        raise InferenceError(
            f"{field} must have a floating-point or binary uint8/bool dtype"
        )
    if np.any((array != 0) & (array != 1)):
        raise InferenceError(f"{field} uint8 values must be binary")
    converted = _float32_array(array, field)
    if np.any((converted != 0.0) & (converted != 1.0)):
        raise InferenceError(
            f"{field} must remain binary after float32 conversion"
        )
    return converted


def _single_result(results: object, task: str) -> object:
    if not isinstance(results, Sequence) or isinstance(
        results, (str, bytes, bytearray)
    ):
        raise InferenceError(f"{task} inference must return a result sequence")
    if len(results) != 1:
        raise InferenceError(
            f"{task} inference must return exactly one result per frame"
        )
    return results[0]


def _required_nested(result: object, parent: str, child: str) -> object:
    container = getattr(result, parent, None)
    value = getattr(container, child, None) if container is not None else None
    if value is None:
        raise InferenceError(f"result.{parent}.{child} is required")
    return value


def _decode_segmentation(
    result: object, frame_shape: tuple[int, ...]
) -> tuple[np.ndarray, np.ndarray]:
    confidence_data = _required_nested(result, "boxes", "conf")
    confidences = _confidence_array(confidence_data)

    masks_container = getattr(result, "masks", None)
    if masks_container is None and confidences.size == 0:
        if len(frame_shape) < 2:
            raise InferenceError("segmentation input frame must be two-dimensional")
        masks = np.empty(
            (0, int(frame_shape[0]), int(frame_shape[1])), dtype=np.float32
        )
    else:
        mask_data = _required_nested(result, "masks", "data")
        masks = _segmentation_mask_array(mask_data)
        if masks.ndim != 3:
            raise InferenceError("segmentation masks must be three-dimensional")
        if masks.shape[1] < 1 or masks.shape[2] < 1:
            raise InferenceError("segmentation masks must have positive dimensions")

    if masks.shape[0] != confidences.shape[0]:
        raise InferenceError("segmentation mask and confidence count must match")
    return (
        np.ascontiguousarray(masks),
        np.ascontiguousarray(confidences),
    )


def _decode_depth(result: object) -> np.ndarray:
    depth_data = _required_nested(result, "depth", "data")
    depth = _floating_array(depth_data, "depth map")
    depth = np.squeeze(depth)
    if depth.ndim != 2:
        raise InferenceError("depth map must squeeze to two-dimensional")
    if depth.shape[0] < 1 or depth.shape[1] < 1:
        raise InferenceError("depth map must have positive dimensions")
    if np.any(depth <= 0.0):
        raise InferenceError(
            "depth map must remain positive after float32 conversion"
        )
    return np.ascontiguousarray(depth)


def _validated_export_directory(path: Path, label: str) -> Path:
    candidate = Path(path)
    if candidate.suffix.lower() == ".pt":
        raise InferenceError(f"{label} model must be a Hailo export directory")
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise InferenceError(
            f"{label} Hailo export directory does not exist: {candidate}"
        ) from exc
    if resolved.suffix.lower() == ".pt" or not resolved.is_dir():
        raise InferenceError(f"{label} model must be a Hailo export directory")
    return resolved


def _default_yolo_factory(path: str, *, task: str) -> object:
    try:
        from ultralytics import YOLO
    except ImportError as exc:
        raise InferenceError(
            "Ultralytics is required to load Hailo export directories"
        ) from exc
    return YOLO(path, task=task)


def _model_set_matches(left: ModelSet, right: ModelSet) -> bool:
    value_fields = (
        "model_set_id",
        "segmentation_source_sha256",
        "depth_source_sha256",
        "segmentation_hef_sha256",
        "depth_hef_sha256",
        "release_status",
        "warnings",
        "segmentation_calibration",
        "depth_calibration",
    )
    if any(getattr(left, field) != getattr(right, field) for field in value_fields):
        return False
    path_fields = ("segmentation_dir", "depth_dir", "manifest_path")
    return all(
        Path(getattr(left, field)).resolve()
        == Path(getattr(right, field)).resolve()
        for field in path_fields
    )


def _copy_depth_output(output: DepthOutput) -> DepthOutput:
    return DepthOutput(
        depth_m=np.array(output.depth_m, copy=True, order="C"),
        latency_ms=output.latency_ms,
        source_frame=output.source_frame,
    )


class HailoModels:
    """Ultralytics adapters bound exclusively to Hailo export directories."""

    def __init__(
        self,
        segmentation_model: object,
        depth_model: object,
        *,
        imgsz: int = 640,
        confidence: float = 0.25,
    ) -> None:
        self._segmentation_model = segmentation_model
        self._depth_model = depth_model
        self._imgsz = imgsz
        self._confidence = confidence

    @classmethod
    def load(
        cls,
        model_set: ModelSet,
        yolo_factory: Callable[..., object] | None = None,
        *,
        imgsz: int = 640,
        confidence: float = 0.25,
    ) -> "HailoModels":
        """Load the two validated export directories without a CPU option."""

        if imgsz != 640:
            raise InferenceError("Hailo models require compiled input size 640")
        if not np.isfinite(confidence) or not (0.0 < confidence <= 1.0):
            raise InferenceError("segmentation confidence must be in (0, 1]")
        segmentation_dir = _validated_export_directory(
            model_set.segmentation_dir, "segmentation"
        )
        depth_dir = _validated_export_directory(model_set.depth_dir, "depth")
        try:
            model_set_root = Path(model_set.manifest_path).parent.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise InferenceError("model-set directory does not exist") from exc
        try:
            revalidated = load_and_validate_model_set(model_set_root)
        except (ModelManifestError, OSError, RuntimeError) as exc:
            raise InferenceError("model set validation failed") from exc
        if not _model_set_matches(model_set, revalidated):
            raise InferenceError(
                "supplied model set does not match validated manifest"
            )
        if segmentation_dir != (
            model_set_root / SEGMENTATION_EXPORT_DIRECTORY
        ).resolve():
            raise InferenceError(
                "segmentation model is not the canonical export directory"
            )
        if depth_dir != (model_set_root / DEPTH_EXPORT_DIRECTORY).resolve():
            raise InferenceError("depth model is not the canonical export directory")
        segmentation_dir = revalidated.segmentation_dir.absolute()
        depth_dir = revalidated.depth_dir.absolute()
        if segmentation_dir.name != SEGMENTATION_EXPORT_DIRECTORY:
            raise InferenceError(
                "segmentation export directory name does not select Hailo"
            )
        if depth_dir.name != DEPTH_EXPORT_DIRECTORY:
            raise InferenceError("depth export directory name does not select Hailo")
        factory = _default_yolo_factory if yolo_factory is None else yolo_factory
        try:
            segmentation_model = factory(str(segmentation_dir), task="segment")
            depth_model = factory(str(depth_dir), task="depth")
        except Exception as exc:
            if isinstance(exc, InferenceError):
                raise
            raise InferenceError(
                "could not load Hailo model export directories"
            ) from exc
        if not callable(getattr(segmentation_model, "predict", None)):
            raise InferenceError(
                "segmentation model has no prediction interface"
            )
        if not callable(getattr(depth_model, "predict", None)):
            raise InferenceError("depth model has no prediction interface")
        return cls(
            segmentation_model,
            depth_model,
            imgsz=imgsz,
            confidence=confidence,
        )

    def segment(self, frame: np.ndarray) -> SegmentationOutput:
        started = time.perf_counter()
        try:
            predict = getattr(self._segmentation_model, "predict")
            results = predict(
                frame,
                imgsz=self._imgsz,
                conf=self._confidence,
                verbose=False,
            )
            result = _single_result(results, "segmentation")
            masks, confidences = _decode_segmentation(result, frame.shape)
        except InferenceError:
            raise
        except Exception as exc:
            raise InferenceError("segmentation inference failed") from exc
        latency_ms = (time.perf_counter() - started) * 1_000.0
        return SegmentationOutput(masks, confidences, latency_ms)

    def depth(self, frame: np.ndarray, source_frame: int) -> DepthOutput:
        started = time.perf_counter()
        try:
            predict = getattr(self._depth_model, "predict")
            results = predict(frame, imgsz=self._imgsz, verbose=False)
            result = _single_result(results, "depth")
            depth_m = _decode_depth(result)
        except InferenceError:
            raise
        except Exception as exc:
            raise InferenceError("depth inference failed") from exc
        latency_ms = (time.perf_counter() - started) * 1_000.0
        return DepthOutput(depth_m, latency_ms, source_frame)


class InferenceScheduler:
    """Run segmentation per frame and reuse only bounded-age depth maps."""

    def __init__(
        self,
        models: InferenceModels,
        depth_interval: int,
        max_depth_age_frames: int,
    ) -> None:
        if type(depth_interval) is not int or depth_interval < 1:
            raise ValueError("depth_interval must be at least 1")
        if type(max_depth_age_frames) is not int or max_depth_age_frames < 0:
            raise ValueError("max_depth_age_frames must be non-negative")
        self._models = models
        self._depth_interval = depth_interval
        self._max_depth_age_frames = max_depth_age_frames
        self._cached_depth: DepthOutput | None = None

    def process(self, frame: np.ndarray, frame_index: int) -> FrameInference:
        """Infer one frame, refreshing depth at zero and fixed multiples."""

        if type(frame_index) is not int or frame_index < 0:
            raise ValueError("frame_index must be a non-negative integer")

        segmentation = self._models.segment(frame)
        if frame_index % self._depth_interval == 0:
            try:
                depth = self._models.depth(frame, frame_index)
                if depth.source_frame != frame_index:
                    raise InferenceError(
                        "depth inference returned an unexpected source frame"
                    )
                self._cached_depth = _copy_depth_output(depth)
            except Exception as exc:
                if self._cached_depth is None:
                    raise InferenceError(
                        "depth inference failed and no cached depth map is available"
                    ) from exc

        cached = self._cached_depth
        if cached is None:
            raise InferenceError("no cached depth map is available")
        age = frame_index - cached.source_frame
        if age < 0:
            raise InferenceError("cached depth source frame is in the future")
        if age > self._max_depth_age_frames:
            raise InferenceError(
                f"depth map is stale: age {age} exceeds "
                f"{self._max_depth_age_frames} frames"
            )
        return FrameInference(segmentation, _copy_depth_output(cached), age)


__all__ = [
    "DepthOutput",
    "FrameInference",
    "HailoModels",
    "InferenceError",
    "InferenceScheduler",
    "SegmentationOutput",
]
