"""Strict structured files, optional video, and live frame annotation."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
import math
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any, TextIO
from uuid import uuid4

import numpy as np

from .config import OutputConfig
from .inference import FrameInference

if TYPE_CHECKING:
    from pothole_analysis.measurement import PotholeMeasurement


_RUN_PROVENANCE_FIELDS = (
    "camera",
    "calibration_id",
    "model_set_id",
    "segmentation_source_sha256",
    "depth_source_sha256",
    "segmentation_hef_sha256",
    "depth_hef_sha256",
)
_RECORD_PROVENANCE_FIELDS = (
    *_RUN_PROVENANCE_FIELDS,
    "depth_source_frame",
)


def _opencv(cv2_module: object | None = None) -> Any:
    if cv2_module is not None:
        return cv2_module
    try:
        import cv2
    except ImportError as exc:  # pragma: no cover - exercised on the Pi host
        raise RuntimeError("OpenCV is required for preview or video output") from exc
    return cv2


def _path_exists(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def _refuse_existing(path: Path, label: str) -> None:
    if _path_exists(path):
        raise FileExistsError(f"refusing to overwrite existing {label}: {path}")


def _strict_json(value: object) -> str:
    return json.dumps(value, separators=(",", ":"), allow_nan=False)


FileIdentity = tuple[int, int]


def _stat_identity(stat_result: os.stat_result) -> FileIdentity:
    return (stat_result.st_dev, stat_result.st_ino)


def _path_identity(path: Path) -> FileIdentity:
    return _stat_identity(path.lstat())


def _stream_identity(stream: TextIO) -> FileIdentity:
    return _stat_identity(os.fstat(stream.fileno()))


def _unlink_if_owned(path: Path, identity: FileIdentity) -> None:
    try:
        current = path.lstat()
    except FileNotFoundError:
        return
    if _stat_identity(current) != identity:
        return
    if path.is_dir() and not path.is_symlink():
        return
    path.unlink()


class RunOutputs:
    """Own one run's exclusively-created structured and visual outputs."""

    def __init__(
        self,
        *,
        jsonl_path: Path,
        manifest_path: Path,
        jsonl_stream: TextIO,
        run_metadata: Mapping[str, object],
        video_path: Path | None,
        fps: float,
        preview: bool,
        cv2_module: object | None,
        owned_paths: Mapping[Path, FileIdentity],
    ) -> None:
        self.jsonl_path = jsonl_path
        self.manifest_path = manifest_path
        self.video_path = video_path
        self._jsonl_stream = jsonl_stream
        self._run_metadata = dict(run_metadata)
        self._fps = fps
        self._preview = preview
        self._cv2 = cv2_module
        self._video_writer: object | None = None
        self._video_frame_shape: tuple[int, int] | None = None
        self._video_work_path: Path | None = None
        self._owned_paths = dict(owned_paths)
        self._failed = False
        self._closed = False

    @classmethod
    def open(
        cls,
        config: OutputConfig,
        run_metadata: dict[str, object],
        *,
        cv2_module: object | None = None,
    ) -> "RunOutputs":
        """Create JSONL and manifest paths without replacing any artifact."""

        if "depth_source_frame" in run_metadata:
            raise ValueError("run metadata must not contain depth_source_frame")
        directory = Path(config.directory)
        jsonl_path = config.jsonl or directory / "run.jsonl"
        manifest_path = config.run_manifest or directory / "run-manifest.json"
        video_path = config.video
        if jsonl_path == manifest_path:
            raise ValueError("JSONL and run manifest paths must be distinct")

        _refuse_existing(jsonl_path, "JSONL output")
        _refuse_existing(manifest_path, "run manifest")
        if video_path is not None:
            if video_path in {jsonl_path, manifest_path}:
                raise ValueError("video path must be distinct from structured outputs")
            _refuse_existing(video_path, "video output")

        artifact_paths = [jsonl_path, manifest_path]
        if video_path is not None:
            artifact_paths.append(video_path)
        for parent in {path.parent for path in artifact_paths}:
            parent.mkdir(parents=True, exist_ok=True)

        manifest_json = _strict_json(run_metadata) + "\n"
        preview = bool(config.preview)
        resolved_cv2 = (
            _opencv(cv2_module) if preview or video_path is not None else cv2_module
        )
        fps_value = float(config.fps)
        if not math.isfinite(fps_value) or fps_value <= 0:
            raise ValueError("output FPS must be a positive finite number")

        jsonl_stream: TextIO | None = None
        manifest_stream: TextIO | None = None
        owned_paths: dict[Path, FileIdentity] = {}
        try:
            jsonl_stream = jsonl_path.open("x", encoding="utf-8")
            owned_paths[jsonl_path] = _stream_identity(jsonl_stream)
            manifest_stream = manifest_path.open("x", encoding="utf-8")
            owned_paths[manifest_path] = _stream_identity(manifest_stream)
            manifest_stream.write(manifest_json)
            manifest_stream.close()
            manifest_stream = None
        except BaseException:
            if manifest_stream is not None:
                try:
                    manifest_stream.close()
                except BaseException:
                    pass
            if jsonl_stream is not None:
                try:
                    jsonl_stream.close()
                except BaseException:
                    pass
            for path, identity in owned_paths.items():
                try:
                    _unlink_if_owned(path, identity)
                except OSError:
                    pass
            raise

        assert jsonl_stream is not None
        return cls(
            jsonl_path=jsonl_path,
            manifest_path=manifest_path,
            jsonl_stream=jsonl_stream,
            run_metadata=run_metadata,
            video_path=video_path,
            fps=fps_value,
            preview=preview,
            cv2_module=resolved_cv2,
            owned_paths=owned_paths,
        )

    def _remember_owned(self, path: Path) -> None:
        try:
            current = _path_identity(path)
        except FileNotFoundError:
            return
        previous = self._owned_paths.get(path)
        if previous is not None and previous != current:
            raise RuntimeError(f"owned output identity changed: {path}")
        self._owned_paths[path] = current

    def _new_video_work_path(self) -> Path:
        assert self.video_path is not None
        suffix = self.video_path.suffix
        stem = self.video_path.name[: -len(suffix)] if suffix else self.video_path.name
        return self.video_path.with_name(
            f".{stem}.{uuid4().hex}.partial{suffix}"
        )

    def _open_video_writer(self, frame: np.ndarray) -> object:
        assert self.video_path is not None
        assert self._cv2 is not None
        _refuse_existing(self.video_path, "video output")
        work_path = self._new_video_work_path()
        _refuse_existing(work_path, "temporary video output")
        self._video_work_path = work_path
        height, width = frame.shape[:2]
        suffix = self.video_path.suffix.lower()
        codec = "mp4v" if suffix in {".mp4", ".m4v"} else "MJPG"
        fourcc = self._cv2.VideoWriter_fourcc(*codec)
        try:
            writer = self._cv2.VideoWriter(
                str(work_path), fourcc, self._fps, (width, height)
            )
        except BaseException:
            self._remember_owned(work_path)
            raise
        self._video_writer = writer
        self._remember_owned(work_path)
        opened = getattr(writer, "isOpened", None)
        if not callable(opened) or not opened():
            raise RuntimeError(f"could not open video writer: {self.video_path}")
        self._video_frame_shape = (height, width)
        return writer

    def _publish_video(self) -> None:
        if self._video_work_path is None:
            return
        work_path = self._video_work_path
        identity = self._owned_paths.get(work_path)
        if identity is None:
            return
        try:
            if _path_identity(work_path) != identity:
                raise RuntimeError("temporary video output ownership changed")
        except FileNotFoundError:
            return
        assert self.video_path is not None
        try:
            os.link(work_path, self.video_path)
        except FileExistsError as exc:
            raise FileExistsError(
                f"refusing to overwrite existing video output: {self.video_path}"
            ) from exc
        self._owned_paths[self.video_path] = identity
        _unlink_if_owned(work_path, identity)
        self._owned_paths.pop(work_path, None)
        self._video_work_path = None

    def _close_resources(self, *, publish_video: bool) -> BaseException | None:
        first_error: BaseException | None = None
        try:
            self._jsonl_stream.close()
        except BaseException as exc:  # pragma: no cover - operating-system failure
            first_error = exc
        if self._video_writer is not None:
            try:
                self._video_writer.release()
            except BaseException as exc:  # pragma: no cover - backend failure
                first_error = first_error or exc
            self._video_writer = None
        if publish_video and first_error is None:
            try:
                self._publish_video()
            except BaseException as exc:
                first_error = exc
        if self._preview and self._cv2 is not None:
            try:
                self._cv2.destroyAllWindows()
            except BaseException as exc:  # pragma: no cover - backend failure
                first_error = first_error or exc
        return first_error

    def _remove_owned_artifacts(self) -> None:
        for path, identity in list(self._owned_paths.items()):
            try:
                _unlink_if_owned(path, identity)
            except OSError:
                pass
        self._owned_paths.clear()

    def _fail(self) -> None:
        self._failed = True
        self._closed = True
        self._close_resources(publish_video=False)
        self._remove_owned_artifacts()

    def _validate_frame(self, frame: np.ndarray) -> None:
        if (
            frame.dtype != np.uint8
            or frame.ndim != 3
            or frame.shape[0] < 1
            or frame.shape[1] < 1
            or frame.shape[2] != 3
        ):
            raise ValueError("annotated frame must be a nonempty uint8 HxWx3 image")
        if (
            self._video_frame_shape is not None
            and frame.shape[:2] != self._video_frame_shape
        ):
            raise ValueError("video frame dimensions changed after writer opened")

    def _serialize_records(
        self, frame_index: int, records: list[dict[str, object]]
    ) -> list[str]:
        serialized: list[str] = []
        for record in records:
            payload = dict(record)
            payload["frame_index"] = frame_index
            for field in _RUN_PROVENANCE_FIELDS:
                if field in self._run_metadata:
                    if field in payload and payload[field] != self._run_metadata[field]:
                        raise ValueError(f"conflicting provenance field: {field}")
                    payload[field] = self._run_metadata[field]
            for field in _RECORD_PROVENANCE_FIELDS:
                if field not in payload:
                    raise ValueError(f"missing provenance field: {field}")
            serialized.append(_strict_json(payload))
        return serialized

    def write_frame(
        self,
        frame_index: int,
        annotated: np.ndarray,
        records: list[dict[str, object]],
    ) -> None:
        """Write one annotated frame and its strict one-record-per-line JSON."""

        if self._failed:
            raise RuntimeError("run outputs failed and cannot accept more frames")
        if self._closed:
            raise RuntimeError("run outputs are closed")
        frame = np.asarray(annotated)
        try:
            self._validate_frame(frame)
            serialized = self._serialize_records(frame_index, records)
            writer = self._video_writer
            if self.video_path is not None and writer is None:
                writer = self._open_video_writer(frame)
            if writer is not None:
                try:
                    writer.write(frame)
                except BaseException:
                    if self._video_work_path is not None:
                        try:
                            self._remember_owned(self._video_work_path)
                        except BaseException:
                            pass
                    raise
                else:
                    if self._video_work_path is not None:
                        self._remember_owned(self._video_work_path)
            if self._preview:
                assert self._cv2 is not None
                self._cv2.imshow("Pothole Hailo-8", frame)
            if serialized:
                self._jsonl_stream.write("\n".join(serialized) + "\n")
                self._jsonl_stream.flush()
        except BaseException:
            self._fail()
            raise

    def close(self) -> None:
        """Idempotently release every resource owned by this run."""

        if self._closed:
            return
        self._closed = True
        first_error = self._close_resources(publish_video=True)
        if first_error is not None:
            self._failed = True
            self._remove_owned_artifacts()
            raise first_error

    def __enter__(self) -> "RunOutputs":
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()


def annotate_frame(
    frame: np.ndarray,
    inference: FrameInference,
    measurements: Sequence[PotholeMeasurement],
    *,
    rolling_fps: float,
    cv2_module: object | None = None,
) -> np.ndarray:
    """Overlay detections, available measurements, warnings, and runtime timing."""

    cv2 = _opencv(cv2_module)
    source = np.asarray(frame)
    if source.ndim != 3 or source.shape[2] != 3:
        raise ValueError("frame must be a BGR color image")
    annotated = np.array(source, copy=True)
    height, width = annotated.shape[:2]
    masks = np.asarray(inference.segmentation.masks)
    if masks.ndim != 3:
        raise ValueError("segmentation masks must have shape (N, H, W)")
    mask_count = int(masks.shape[0])
    if len(measurements) != mask_count:
        raise ValueError("annotation requires exactly one measurement per mask")
    measurements_by_id: dict[int, PotholeMeasurement] = {}
    for measurement in measurements:
        pothole_id = measurement.pothole_id
        if type(pothole_id) is not int or not 0 <= pothole_id < mask_count:
            raise ValueError("measurement pothole_id is out of range")
        if pothole_id in measurements_by_id:
            raise ValueError("measurement pothole_id values must be unique")
        measurements_by_id[pothole_id] = measurement

    for index in range(mask_count):
        measurement = measurements_by_id[index]
        resized = cv2.resize(
            masks[index], (width, height), interpolation=cv2.INTER_NEAREST
        )
        selected = resized > 0.5
        if np.any(selected):
            blended = annotated[selected].astype(np.float32)
            blended = blended * 0.55 + np.array([0.0, 180.0, 40.0]) * 0.45
            annotated[selected] = np.clip(blended, 0, 255).astype(annotated.dtype)

        y = 20 + index * 54
        cv2.putText(
            annotated,
            f"#{measurement.pothole_id} conf={measurement.segmentation_confidence:.2f}",
            (8, y),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.5,
            (255, 255, 255),
            1,
            cv2.LINE_AA,
        )
        if measurement.estimated_robust_depth_cm is None:
            values = f"mask={measurement.mask_area_pixels}px metrics=unavailable"
        else:
            values = (
                f"area={measurement.estimated_surface_area_cm2:.1f}cm2 "
                f"diam={measurement.estimated_equivalent_diameter_cm:.1f}cm "
                f"depth={measurement.estimated_robust_depth_cm:.1f}cm"
            )
        cv2.putText(
            annotated,
            values,
            (8, y + 17),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.45,
            (255, 255, 255),
            1,
            cv2.LINE_AA,
        )
        warning_text = ",".join(measurement.warnings) or "OK"
        cv2.putText(
            annotated,
            warning_text,
            (8, y + 34),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.42,
            (0, 180, 255) if measurement.warnings else (0, 255, 0),
            1,
            cv2.LINE_AA,
        )

    diagnostics = (
        f"seg={inference.segmentation.latency_ms:.2f}ms "
        f"depth={inference.depth.latency_ms:.2f}ms "
        f"age={inference.depth_age_frames} FPS={rolling_fps:.2f}"
    )
    cv2.putText(
        annotated,
        diagnostics,
        (8, max(16, height - 10)),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.5,
        (255, 255, 0),
        1,
        cv2.LINE_AA,
    )
    return annotated


__all__ = ["RunOutputs", "annotate_frame"]
