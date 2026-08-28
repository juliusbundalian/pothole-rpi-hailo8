"""Camera adapters for the Raspberry Pi Hailo runtime.

Hardware-specific packages are deliberately imported only when a camera is
created without an injected dependency.  This keeps configuration tools and
tests usable on development hosts without camera software installed.
"""

from __future__ import annotations

from dataclasses import dataclass
import importlib
from typing import Any, Callable, Protocol

import numpy as np

from .config import CameraConfig


class CameraSource(Protocol):
    """A started camera source that supplies BGR ``uint8`` frames."""

    def start(self) -> None: ...

    def read(self) -> np.ndarray: ...

    def close(self) -> None: ...


@dataclass(frozen=True)
class CameraDependencies:
    """Optional hardware dependencies, supplied directly by tests or callers."""

    cv2_module: Any | None = None
    picamera2_factory: Callable[..., Any] | None = None


def _validate_frame(frame: Any, config: CameraConfig) -> np.ndarray:
    expected_shape = (config.height, config.width, 3)
    if not isinstance(frame, np.ndarray) or frame.dtype != np.uint8 or frame.shape != expected_shape:
        actual_shape = getattr(frame, "shape", None)
        actual_dtype = getattr(frame, "dtype", None)
        raise ValueError(
            "camera frame must be BGR uint8 with shape "
            f"{expected_shape}; got shape={actual_shape}, dtype={actual_dtype}"
        )
    return frame


class DjiUvcCamera:
    """Explicit UVC capture adapter for a DJI Action camera."""

    def __init__(self, config: CameraConfig, cv2_module: Any) -> None:
        self._config = config
        self._cv2 = cv2_module
        self._capture: Any | None = None
        self._pending_frame: np.ndarray | None = None

    def start(self) -> None:
        if self._capture is not None:
            return
        capture = self._cv2.VideoCapture(self._config.device)
        self._capture = capture
        try:
            if not capture.isOpened():
                raise RuntimeError(
                    f"could not open configured DJI UVC camera: {self._config.device}"
                )
            capture.set(self._cv2.CAP_PROP_FRAME_WIDTH, self._config.width)
            capture.set(self._cv2.CAP_PROP_FRAME_HEIGHT, self._config.height)
            success, frame = capture.read()
            if not success:
                raise RuntimeError(
                    f"could not read a frame from configured DJI UVC camera: {self._config.device}"
                )
            self._pending_frame = _validate_frame(frame, self._config)
        except Exception:
            self.close()
            raise

    def read(self) -> np.ndarray:
        if self._capture is None:
            raise RuntimeError("DJI UVC camera has not been started")
        if self._pending_frame is not None:
            frame = self._pending_frame
            self._pending_frame = None
            return frame
        success, frame = self._capture.read()
        if not success:
            raise RuntimeError(
                f"could not read a frame from configured DJI UVC camera: {self._config.device}"
            )
        return _validate_frame(frame, self._config)

    def close(self) -> None:
        capture, self._capture = self._capture, None
        self._pending_frame = None
        if capture is not None:
            capture.release()


class GlobalShutterCamera:
    """Picamera2 adapter for the global-shutter camera."""

    def __init__(self, config: CameraConfig, picamera2_factory: Callable[..., Any]) -> None:
        self._config = config
        self._picamera2_factory = picamera2_factory
        self._camera: Any | None = None
        self._pending_frame: np.ndarray | None = None

    def start(self) -> None:
        if self._camera is not None:
            return
        try:
            camera_index = int(self._config.device)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "global-shutter camera device must be an integer camera index"
            ) from exc
        camera = self._picamera2_factory(camera_num=camera_index)
        self._camera = camera
        try:
            configuration = camera.create_video_configuration(
                main={"size": (self._config.width, self._config.height), "format": "RGB888"}
            )
            camera.configure(configuration)
            camera.start()
            self._pending_frame = _validate_frame(camera.capture_array("main"), self._config)
        except Exception:
            self.close()
            raise

    def read(self) -> np.ndarray:
        if self._camera is None:
            raise RuntimeError("global-shutter camera has not been started")
        if self._pending_frame is not None:
            frame = self._pending_frame
            self._pending_frame = None
            return frame
        return _validate_frame(self._camera.capture_array("main"), self._config)

    def close(self) -> None:
        camera, self._camera = self._camera, None
        self._pending_frame = None
        if camera is not None:
            try:
                camera.stop()
            finally:
                camera.close()


def _load_cv2() -> Any:
    try:
        return importlib.import_module("cv2")
    except ImportError as exc:
        raise RuntimeError("OpenCV is required for DJI UVC camera capture") from exc


def _load_picamera2_factory() -> Callable[..., Any]:
    try:
        module = importlib.import_module("picamera2")
    except ImportError as exc:
        raise RuntimeError("Picamera2 is required for global-shutter camera capture") from exc
    return module.Picamera2


def create_camera(config: CameraConfig, dependencies: CameraDependencies | None = None) -> CameraSource:
    """Create the adapter for ``config`` without selecting an alternate device."""

    dependencies = dependencies or CameraDependencies()
    if config.kind == "dji":
        return DjiUvcCamera(
            config,
            dependencies.cv2_module if dependencies.cv2_module is not None else _load_cv2(),
        )
    if config.kind == "global-shutter":
        return GlobalShutterCamera(
            config,
            dependencies.picamera2_factory
            if dependencies.picamera2_factory is not None
            else _load_picamera2_factory(),
        )
    raise ValueError(f"unsupported camera kind: {config.kind}")
