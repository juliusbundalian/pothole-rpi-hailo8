#!/usr/bin/env python3
"""Validate the pinned Hailo Pi Python runtime and system OpenCV contract."""

from __future__ import annotations

import argparse
from importlib import import_module
from importlib.metadata import PackageNotFoundError, version
from importlib.util import find_spec
from pathlib import Path
from typing import Any, Callable


PIP_OPENCV_DISTRIBUTIONS = (
    "opencv-python",
    "opencv-python-headless",
    "opencv-contrib-python",
    "opencv-contrib-python-headless",
)
SYSTEM_CV2_ROOT = Path("/usr/lib/python3/dist-packages").resolve()
EXACT_VERSIONS = {
    "certifi": "2026.7.22", "charset-normalizer": "3.4.9", "contourpy": "1.3.3",
    "cycler": "0.12.1", "filelock": "3.20.3", "fonttools": "4.63.0",
    "fsspec": "2026.7.0", "idna": "3.18", "Jinja2": "3.1.6",
    "kiwisolver": "1.5.0", "MarkupSafe": "3.0.3", "matplotlib": "3.10.7",
    "mpmath": "1.3.0", "networkx": "3.6.1", "numpy": "2.2.6",
    "nvidia-ml-py": "13.580.82", "packaging": "26.2", "pillow": "11.3.0",
    "polars": "1.33.1", "psutil": "7.0.0", "PyYAML": "6.0.2",
    "pyparsing": "3.3.2", "python-dateutil": "2.9.0.post0", "requests": "2.32.5",
    "setuptools": "83.0.0", "six": "1.17.0", "sympy": "1.14.0",
    "torch": "2.8.0", "torchvision": "0.23.0", "typing-extensions": "4.16.0",
    "ultralytics-thop": "2.1.6", "urllib3": "2.7.0", "ultralytics": "8.4.115",
}
REQUIRED_MODULES = (
    "filelock", "matplotlib", "numpy", "packaging", "PIL", "polars", "psutil",
    "pynvml", "requests", "thop", "torch", "torchvision", "ultralytics", "yaml",
    "ultralytics.utils.ops",
)


def assert_no_pip_opencv(distribution_version: Callable[[str], str] = version) -> None:
    for distribution in PIP_OPENCV_DISTRIBUTIONS:
        try:
            distribution_version(distribution)
        except PackageNotFoundError:
            continue
        raise RuntimeError(f"pip-installed OpenCV distribution found: {distribution}")


def validate_cv2_origin(origin: object) -> None:
    if not isinstance(origin, str) or not origin:
        raise RuntimeError("cv2 must have a system dist-packages origin")
    resolved = Path(origin).resolve()
    if not resolved.is_relative_to(SYSTEM_CV2_ROOT):
        raise RuntimeError(f"cv2 must come from system dist-packages, got {resolved}")


def inspect_cv2_spec(*, required: bool) -> None:
    spec = find_spec("cv2")
    if spec is None:
        if required:
            raise RuntimeError("system OpenCV is not installed")
        return
    validate_cv2_origin(getattr(spec, "origin", None))


def validate_system_cv2(
    cv2: Any,
    version_parser: Callable[[str], Any],
    invalid_version: type[Exception],
) -> None:
    validate_cv2_origin(getattr(cv2, "__file__", None))
    try:
        parsed = version_parser(str(getattr(cv2, "__version__", "")))
    except invalid_version as exc:
        raise RuntimeError("system OpenCV did not report a valid version") from exc
    if parsed < version_parser("4.6.0"):
        raise RuntimeError(f"system OpenCV must be at least 4.6.0, got {parsed}")
    if parsed == version_parser("4.13.0.90"):
        raise RuntimeError("system OpenCV version 4.13.0.90 is excluded")
    if not all(callable(getattr(cv2, name, None)) for name in ("VideoCapture", "imdecode", "findChessboardCorners")):
        raise RuntimeError("system OpenCV is missing a required capture/calibration API")


def verify_preinstall_cv2(
    distribution_version: Callable[[str], str] = version,
) -> None:
    assert_no_pip_opencv(distribution_version)
    inspect_cv2_spec(required=False)


def assert_exact_versions(distribution_version: Callable[[str], str] = version) -> None:
    wrong: dict[str, tuple[str, str]] = {}
    for name, expected in EXACT_VERSIONS.items():
        try:
            actual = distribution_version(name)
        except PackageNotFoundError:
            actual = "<missing>"
        if actual != expected:
            wrong[name] = (expected, actual)
    if wrong:
        raise RuntimeError(f"unexpected runtime package versions: {wrong}")


def import_required_modules(module_importer: Callable[[str], Any] = import_module) -> dict[str, Any]:
    return {name: module_importer(name) for name in REQUIRED_MODULES}


def validate_torchvision_ops(torch: Any, torchvision: Any) -> None:
    extension = getattr(torchvision, "extension", None)
    has_ops = getattr(extension, "_has_ops", None)
    if not callable(has_ops) or has_ops() is not True:
        raise RuntimeError("torchvision compiled ops are unavailable")
    boxes = torch.tensor([[0.0, 0.0, 2.0, 2.0], [0.1, 0.1, 2.1, 2.1], [3.0, 3.0, 4.0, 4.0]], dtype=torch.float32)
    scores = torch.tensor([0.9, 0.8, 0.7], dtype=torch.float32)
    kept = torchvision.ops.nms(boxes, scores, 0.5)
    values = kept.tolist() if hasattr(kept, "tolist") else list(kept)
    if values != [0, 2]:
        raise RuntimeError(f"torchvision NMS returned an invalid result: {values}")


def verify_postinstall() -> None:
    assert_no_pip_opencv()
    inspect_cv2_spec(required=True)
    assert_exact_versions()
    packaging_version = import_module("packaging.version")
    cv2 = import_module("cv2")
    validate_system_cv2(cv2, packaging_version.Version, packaging_version.InvalidVersion)
    modules = import_required_modules()
    validate_torchvision_ops(modules["torch"], modules["torchvision"])
    print(f"OpenCV: {cv2.__version__} (system python3-opencv)")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preinstall", action="store_true", help="validate an existing venv before apt")
    args = parser.parse_args()
    if args.preinstall:
        verify_preinstall_cv2()
    else:
        verify_postinstall()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
