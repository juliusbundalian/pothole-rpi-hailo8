"""Own one scheduled Hailo VDevice shared by two Ultralytics backends.

Ultralytics 8.4.115 creates its Hailo ``VDevice`` inside the first prediction.
During that controlled, single-threaded initialization only, this module swaps
the Hailo factory for a borrowing context manager.  Ultralytics still owns and
closes its activation and stream stack; this manager retains device ownership.
"""

from __future__ import annotations

from contextlib import contextmanager
from importlib import import_module, metadata
from threading import Lock
from typing import Any, Iterator


PINNED_ULTRALYTICS_VERSION = "8.4.115"
SHARED_HAILO_GROUP_ID = "SHARED"


class _BorrowedVDevice:
    def __init__(self, device: Any) -> None:
        self._device = device

    def __enter__(self) -> Any:
        return self._device

    def __exit__(self, *args: object) -> None:
        return None


class SharedHailoDeviceManager:
    """Own and lend one round-robin Hailo VDevice without transferring ownership."""

    def __init__(self, hailo_module: Any, device: Any) -> None:
        self._hailo_module = hailo_module
        self.device = device
        self._borrow_lock = Lock()
        self._closed = False

    @classmethod
    def open(
        cls,
        *,
        hailo_module: Any | None = None,
        ultralytics_version: str | None = None,
    ) -> "SharedHailoDeviceManager":
        version = ultralytics_version
        if version is None:
            try:
                version = metadata.version("ultralytics")
            except metadata.PackageNotFoundError as exc:
                raise RuntimeError("Ultralytics is required for shared Hailo setup") from exc
        if version != PINNED_ULTRALYTICS_VERSION:
            raise RuntimeError(
                "shared Hailo setup requires Ultralytics "
                f"{PINNED_ULTRALYTICS_VERSION}; detected {version}"
            )

        module = hailo_module
        if module is None:
            try:
                module = import_module("hailo_platform")
            except ImportError as exc:
                raise RuntimeError("hailo_platform is required for shared Hailo setup") from exc

        vdevice_factory = getattr(module, "VDevice", None)
        create_params = getattr(vdevice_factory, "create_params", None)
        if not callable(vdevice_factory) or not callable(create_params):
            raise RuntimeError("hailo_platform VDevice.create_params is required")
        if not callable(getattr(vdevice_factory, "release", None)):
            raise RuntimeError("hailo_platform VDevice.release is required")
        algorithms = getattr(module, "HailoSchedulingAlgorithm", None)
        round_robin = getattr(algorithms, "ROUND_ROBIN", None)
        if round_robin is None:
            raise RuntimeError("hailo_platform HailoSchedulingAlgorithm.ROUND_ROBIN is required")

        params = create_params()
        for field in ("scheduling_algorithm", "group_id"):
            if not hasattr(params, field):
                raise RuntimeError(f"hailo_platform VDevice params require {field}")
        try:
            params.scheduling_algorithm = round_robin
            params.group_id = SHARED_HAILO_GROUP_ID
        except (AttributeError, TypeError, ValueError) as exc:
            raise RuntimeError("could not configure shared Hailo VDevice params") from exc
        if (
            params.scheduling_algorithm != round_robin
            or params.group_id != SHARED_HAILO_GROUP_ID
        ):
            raise RuntimeError("hailo_platform rejected shared Hailo VDevice params")

        try:
            device = vdevice_factory(params)
        except Exception as exc:
            raise RuntimeError("could not create shared Hailo VDevice") from exc
        if not callable(getattr(device, "release", None)):
            raise RuntimeError("shared Hailo VDevice must expose release()")
        return cls(module, device)

    @contextmanager
    def borrow_for_ultralytics(self) -> Iterator[None]:
        """Temporarily make lazy Ultralytics construction borrow this device."""

        if self._closed:
            raise RuntimeError("shared Hailo VDevice is closed")
        if not self._borrow_lock.acquire(blocking=False):
            raise RuntimeError("shared Hailo VDevice warmup must be single-threaded")
        original_factory = self._hailo_module.VDevice

        def borrowed_factory(*args: object, **kwargs: object) -> _BorrowedVDevice:
            if args or kwargs:
                raise RuntimeError("Ultralytics shared VDevice integration changed")
            return _BorrowedVDevice(self.device)

        self._hailo_module.VDevice = borrowed_factory
        try:
            yield
        finally:
            try:
                self._hailo_module.VDevice = original_factory
            finally:
                self._borrow_lock.release()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.device.release()


def open_shared_hailo_device() -> SharedHailoDeviceManager:
    """Production dependency seam that keeps hardware imports lazy."""

    return SharedHailoDeviceManager.open()


__all__ = [
    "PINNED_ULTRALYTICS_VERSION",
    "SHARED_HAILO_GROUP_ID",
    "SharedHailoDeviceManager",
    "open_shared_hailo_device",
]
