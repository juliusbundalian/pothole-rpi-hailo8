"""Validation and safe installation for compiled Hailo-8 model sets."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tempfile
from typing import Any
from zipfile import BadZipFile, ZipFile, ZipInfo

import yaml


_SHA256 = re.compile(r"[0-9a-f]{64}\Z")

SEGMENTATION_EXPORT_DIRECTORY = "segmentation_hailo_model"
DEPTH_EXPORT_DIRECTORY = "depth_hailo_model"
_PLATFORM_DEFAULT_DATASETS = {
    "segmentation": "coco128-seg.yaml",
    "depth": "depth8.yaml",
}

_V1_ROOT_FIELDS = {
    "schema_version",
    "model_set_id",
    "target",
    "imgsz",
    "segmentation",
    "depth",
    "toolchain",
    "calibration",
}
_V2_ROOT_FIELDS = {
    "schema_version",
    "model_set_id",
    "target",
    "imgsz",
    "release_status",
    "segmentation",
    "depth",
    "toolchain",
}
_V1_SEGMENTATION_FIELDS = {
    "task",
    "classes",
    "source_sha256",
    "hef",
    "hef_sha256",
    "metadata",
}
_V1_DEPTH_FIELDS = {"task", "source_sha256", "hef", "hef_sha256", "metadata"}
_V2_SEGMENTATION_FIELDS = _V1_SEGMENTATION_FIELDS | {"calibration"}
_V2_DEPTH_FIELDS = _V1_DEPTH_FIELDS | {"calibration"}


class _UniqueKeySafeLoader(yaml.SafeLoader):
    """Safe YAML loader that refuses ambiguous duplicate mapping keys."""


def _construct_unique_mapping(
    loader: _UniqueKeySafeLoader, node: yaml.MappingNode, deep: bool = False
) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            duplicate = key in mapping
        except TypeError as exc:
            raise ModelManifestError("metadata mapping keys must be scalar") from exc
        if duplicate:
            raise ModelManifestError(f"duplicate metadata field: {key}")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueKeySafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_mapping,
)


class ModelManifestError(ValueError):
    """Raised when a model set does not satisfy the deployment contract."""


@dataclass(frozen=True)
class CalibrationProvenance:
    """The dataset and selection that calibrated one compiled model."""

    kind: str
    dataset: str
    count: int | None = None
    selection_sha256: str | None = None


@dataclass(frozen=True)
class ModelSet:
    """Validated locations and identities for one compiled model set."""

    model_set_id: str
    segmentation_dir: Path
    depth_dir: Path
    manifest_path: Path
    segmentation_source_sha256: str | None
    depth_source_sha256: str | None
    segmentation_hef_sha256: str
    depth_hef_sha256: str
    release_status: str = "production"
    warnings: tuple[str, ...] = ()
    segmentation_calibration: CalibrationProvenance = CalibrationProvenance(
        kind="project-dataset",
        dataset="combined-pothole-dataset",
        count=1024,
    )
    depth_calibration: CalibrationProvenance = CalibrationProvenance(
        kind="project-dataset",
        dataset="combined-pothole-dataset",
        count=1024,
    )


def sha256_file(path: Path) -> str:
    """Return the lowercase SHA-256 digest of a file."""

    checksum = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


def _mapping(value: Any, field: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ModelManifestError(f"{field} must be an object")
    return value


def _reject_unknown_fields(
    mapping: Mapping[str, Any], expected: set[str], field: str
) -> None:
    unexpected = sorted(set(mapping) - expected)
    if unexpected:
        raise ModelManifestError(
            f"unexpected field in {field}: {unexpected[0]}"
        )


def _required(mapping: Mapping[str, Any], field: str, parent: str = "manifest") -> Any:
    try:
        return mapping[field]
    except KeyError as exc:
        raise ModelManifestError(f"missing {parent} field: {field}") from exc


def _integer(value: Any, field: str) -> int:
    if type(value) is not int:
        raise ModelManifestError(f"{field} must be an integer")
    return value


def _string(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise ModelManifestError(f"{field} must be a string")
    if not value:
        raise ModelManifestError(f"{field} must be a non-empty string")
    return value


def _checksum(value: Any, field: str) -> str:
    value = _string(value, field)
    if _SHA256.fullmatch(value) is None:
        raise ModelManifestError(f"{field} must be a lowercase SHA-256")
    return value


def _optional_checksum(value: Any, field: str) -> str | None:
    if value is None:
        return None
    return _checksum(value, field)


def _safe_model_set_id(value: Any) -> str:
    value = _string(value, "model_set_id")
    if (
        value in {".", ".."}
        or "/" in value
        or "\\" in value
        or PurePosixPath(value).name != value
    ):
        raise ModelManifestError("model_set_id must be a safe path component")
    return value


def _canonical_export_directory(
    root: Path, directory: str, section: str
) -> Path:
    path = root / directory
    if path.is_symlink():
        raise ModelManifestError(
            f"{section} export directory must not be a symlink"
        )
    if not path.is_dir():
        raise ModelManifestError(
            f"{section} export directory must be a real directory"
        )
    return path


def _declared_file(root: Path, value: Any, field: str, directory: str) -> Path:
    value = _string(value, field)
    relative = PurePosixPath(value)
    if (
        "\\" in value
        or relative.is_absolute()
        or value != relative.as_posix()
        or any(part in {"", ".", ".."} for part in relative.parts)
        or not relative.parts
        or relative.parts[0] != directory
    ):
        raise ModelManifestError(f"{field} must be a contained relative POSIX path")

    path = root.joinpath(*relative.parts)
    try:
        path.resolve(strict=True).relative_to(root.resolve(strict=True))
    except FileNotFoundError as exc:
        raise ModelManifestError(f"{field} does not exist: {value}") from exc
    except ValueError as exc:
        raise ModelManifestError(f"{field} escapes model set: {value}") from exc
    except (OSError, RuntimeError) as exc:
        raise ModelManifestError(f"{field} could not be resolved: {value}") from exc
    if path.is_symlink():
        raise ModelManifestError(f"{field} artifact must not be a symlink")
    if not path.is_file():
        raise ModelManifestError(f"{field} does not exist as a file: {value}")
    return path


def _load_manifest(path: Path) -> Mapping[str, Any]:
    def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ModelManifestError(f"duplicate manifest field: {key}")
            result[key] = value
        return result

    try:
        value = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=reject_duplicate_keys,
        )
    except OSError as exc:
        raise ModelManifestError(f"could not read model manifest: {path}") from exc
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ModelManifestError(f"could not parse model manifest: {path}") from exc
    return _mapping(value, "manifest")


def _load_export_metadata(path: Path, section: str) -> Mapping[str, Any]:
    try:
        value = yaml.load(
            path.read_text(encoding="utf-8"), Loader=_UniqueKeySafeLoader
        )
    except OSError as exc:
        raise ModelManifestError(
            f"could not read {section} metadata YAML: {path}"
        ) from exc
    except (UnicodeError, yaml.YAMLError) as exc:
        raise ModelManifestError(
            f"could not parse {section} metadata YAML: {path}"
        ) from exc
    if not isinstance(value, Mapping):
        raise ModelManifestError(
            f"{section} metadata YAML must contain a mapping"
        )
    return value


def _validate_export_artifacts(
    hef_path: Path,
    metadata_path: Path,
    expected_directory: Path,
    section: str,
) -> Mapping[str, Any]:
    if hef_path.suffix != ".hef":
        raise ModelManifestError(f"{section} HEF must end in .hef")
    if os.path.samefile(hef_path, metadata_path):
        raise ModelManifestError(f"{section} HEF and metadata must be distinct")
    if hef_path.parent != metadata_path.parent:
        raise ModelManifestError(
            f"{section} HEF and metadata must be in the same export directory"
        )
    if hef_path.parent != expected_directory:
        raise ModelManifestError(
            f"{section} artifacts must be in the canonical export directory"
        )
    canonical_metadata = expected_directory / "metadata.yaml"
    if metadata_path != canonical_metadata:
        raise ModelManifestError(
            f"{section} metadata must be exactly "
            f"{expected_directory.name}/metadata.yaml"
        )
    hefs: list[Path] = []
    try:
        for path in expected_directory.rglob("*"):
            if path.suffix.lower() != ".hef":
                continue
            if path.is_symlink():
                raise ModelManifestError(
                    f"{section} export HEF must not be a symlink: {path}"
                )
            if path.is_file():
                hefs.append(path)
    except OSError as exc:
        raise ModelManifestError(
            f"could not inspect {section} export directory: {expected_directory}"
        ) from exc
    if len(hefs) != 1 or hefs[0] != hef_path:
        raise ModelManifestError(
            f"{section} export directory must contain exactly one HEF, "
            "the manifest-declared artifact"
        )

    metadata = _load_export_metadata(metadata_path, section)
    task = _string(metadata.get("task"), f"{section} metadata task")
    expected_task = "segment" if section == "segmentation" else "depth"
    if task != expected_task:
        raise ModelManifestError(
            f"{section} metadata task must be {expected_task}"
        )
    if section == "segmentation":
        names = metadata.get("names")
        if not isinstance(names, Mapping) or len(names) != 1:
            raise ModelManifestError(
                'segmentation metadata names must be exactly {0: "pothole"}'
            )
        name_key, name_value = next(iter(names.items()))
        if type(name_key) is not int or name_key != 0 or name_value != "pothole":
            raise ModelManifestError(
                'segmentation metadata names must be exactly {0: "pothole"}'
            )
    return metadata


def _validate_platform_metadata(
    metadata: Mapping[str, Any], section: str, calibration: CalibrationProvenance
) -> None:
    if section == "depth":
        names = metadata.get("names")
        if not isinstance(names, Mapping) or len(names) != 1:
            raise ModelManifestError(
                'depth metadata names must be exactly {0: "depth"}'
            )
        name_key, name_value = next(iter(names.items()))
        if type(name_key) is not int or name_key != 0 or name_value != "depth":
            raise ModelManifestError(
                'depth metadata names must be exactly {0: "depth"}'
            )
    if metadata.get("hailo_arch") != "hailo8":
        raise ModelManifestError(f"{section} metadata hailo_arch must be hailo8")
    if metadata.get("imgsz") != [640, 640]:
        raise ModelManifestError(f"{section} metadata imgsz must be [640, 640]")
    args = _mapping(metadata.get("args"), f"{section} metadata args")
    quantize = _integer(
        args.get("quantize"), f"{section} metadata args.quantize"
    )
    if quantize != 8:
        raise ModelManifestError(
            f"{section} metadata args.quantize must be 8"
        )
    dataset = _string(args.get("data"), f"{section} metadata args.data")
    if dataset != calibration.dataset:
        raise ModelManifestError(
            f"{section} calibration dataset must match metadata"
        )
    if calibration.kind == "platform-default":
        expected_dataset = _PLATFORM_DEFAULT_DATASETS[section]
        if calibration.dataset != expected_dataset:
            raise ModelManifestError(
                f"{section}.calibration dataset must be {expected_dataset}"
            )


def _v2_calibration(
    value: Any, section: str
) -> CalibrationProvenance:
    calibration = _mapping(value, f"{section}.calibration")
    kind = _string(
        _required(calibration, "kind", f"{section}.calibration"),
        f"{section}.calibration.kind",
    )
    dataset = _string(
        _required(calibration, "dataset", f"{section}.calibration"),
        f"{section}.calibration.dataset",
    )
    if kind == "platform-default":
        _reject_unknown_fields(
            calibration, {"kind", "dataset"}, f"{section}.calibration"
        )
        return CalibrationProvenance(kind=kind, dataset=dataset)
    if kind == "project-dataset":
        _reject_unknown_fields(
            calibration,
            {"kind", "dataset", "count", "selection_sha256"},
            f"{section}.calibration",
        )
        if dataset != "pothole-seg-combined":
            raise ModelManifestError(
                f"{section}.calibration dataset must be pothole-seg-combined"
            )
        count = _integer(
            _required(calibration, "count", f"{section}.calibration"),
            f"{section}.calibration count",
        )
        if count != 1024:
            raise ModelManifestError(
                f"{section}.calibration count must be 1024"
            )
        selection_sha256 = _checksum(
            _required(calibration, "selection_sha256", f"{section}.calibration"),
            f"{section}.calibration.selection_sha256",
        )
        return CalibrationProvenance(
            kind=kind,
            dataset=dataset,
            count=count,
            selection_sha256=selection_sha256,
        )
    raise ModelManifestError(
        f"{section}.calibration kind must be platform-default or project-dataset"
    )


def load_and_validate_model_set(root: Path) -> ModelSet:
    """Validate a complete Hailo-8 model set before exposing its paths."""

    root = Path(root)
    manifest_path = root / "manifest.json"
    try:
        manifest_path.resolve(strict=True).relative_to(root.resolve(strict=True))
    except FileNotFoundError as exc:
        raise ModelManifestError(f"could not read model manifest: {manifest_path}") from exc
    except ValueError as exc:
        raise ModelManifestError("manifest escapes model set") from exc
    manifest = _load_manifest(manifest_path)

    schema_version = _integer(
        _required(manifest, "schema_version"), "schema_version"
    )
    if schema_version not in {1, 2}:
        raise ModelManifestError("schema_version must be 1 or 2")
    _reject_unknown_fields(
        manifest,
        _V1_ROOT_FIELDS if schema_version == 1 else _V2_ROOT_FIELDS,
        "manifest",
    )
    model_set_id = _safe_model_set_id(_required(manifest, "model_set_id"))

    target = _string(_required(manifest, "target"), "target")
    if target != "hailo8":
        raise ModelManifestError("target must be hailo8")
    imgsz = _integer(_required(manifest, "imgsz"), "imgsz")
    if imgsz != 640:
        raise ModelManifestError("imgsz must be 640")

    if schema_version == 1:
        release_status = "production"
    else:
        release_status = _string(
            _required(manifest, "release_status"), "release_status"
        )
        if release_status not in {"trial", "production"}:
            raise ModelManifestError(
                "release_status must be trial or production"
            )

    segmentation = _mapping(
        _required(manifest, "segmentation"), "segmentation"
    )
    _reject_unknown_fields(
        segmentation,
        _V1_SEGMENTATION_FIELDS
        if schema_version == 1
        else _V2_SEGMENTATION_FIELDS,
        "segmentation",
    )
    segmentation_task = _string(
        _required(segmentation, "task", "segmentation"), "segmentation.task"
    )
    if segmentation_task != "segment":
        raise ModelManifestError("segmentation task must be segment")
    classes = _mapping(
        _required(segmentation, "classes", "segmentation"),
        "segmentation.classes",
    )
    if dict(classes) != {"0": "pothole"}:
        raise ModelManifestError(
            'segmentation classes must be exactly {"0": "pothole"}'
        )
    segmentation_source_sha256 = (
        _checksum(
            _required(segmentation, "source_sha256", "segmentation"),
            "segmentation.source_sha256",
        )
        if schema_version == 1
        else _optional_checksum(
            _required(segmentation, "source_sha256", "segmentation"),
            "segmentation.source_sha256",
        )
    )
    segmentation_hef_sha256 = _checksum(
        _required(segmentation, "hef_sha256", "segmentation"),
        "segmentation.hef_sha256",
    )
    segmentation_directory = _canonical_export_directory(
        root, SEGMENTATION_EXPORT_DIRECTORY, "segmentation"
    )
    segmentation_hef = _declared_file(
        root,
        _required(segmentation, "hef", "segmentation"),
        "segmentation.hef",
        SEGMENTATION_EXPORT_DIRECTORY,
    )
    segmentation_metadata = _declared_file(
        root,
        _required(segmentation, "metadata", "segmentation"),
        "segmentation.metadata",
        SEGMENTATION_EXPORT_DIRECTORY,
    )
    segmentation_export_metadata = _validate_export_artifacts(
        segmentation_hef,
        segmentation_metadata,
        segmentation_directory,
        "segmentation",
    )

    depth = _mapping(_required(manifest, "depth"), "depth")
    _reject_unknown_fields(
        depth,
        _V1_DEPTH_FIELDS if schema_version == 1 else _V2_DEPTH_FIELDS,
        "depth",
    )
    depth_task = _string(_required(depth, "task", "depth"), "depth.task")
    if depth_task != "depth":
        raise ModelManifestError("depth task must be depth")
    depth_source_sha256 = (
        _checksum(
            _required(depth, "source_sha256", "depth"), "depth.source_sha256"
        )
        if schema_version == 1
        else _optional_checksum(
            _required(depth, "source_sha256", "depth"), "depth.source_sha256"
        )
    )
    depth_hef_sha256 = _checksum(
        _required(depth, "hef_sha256", "depth"), "depth.hef_sha256"
    )
    depth_directory = _canonical_export_directory(
        root, DEPTH_EXPORT_DIRECTORY, "depth"
    )
    depth_hef = _declared_file(
        root,
        _required(depth, "hef", "depth"),
        "depth.hef",
        DEPTH_EXPORT_DIRECTORY,
    )
    depth_metadata = _declared_file(
        root,
        _required(depth, "metadata", "depth"),
        "depth.metadata",
        DEPTH_EXPORT_DIRECTORY,
    )
    depth_export_metadata = _validate_export_artifacts(
        depth_hef,
        depth_metadata,
        depth_directory,
        "depth",
    )

    toolchain = _mapping(_required(manifest, "toolchain"), "toolchain")
    _reject_unknown_fields(toolchain, {"ultralytics", "dfc"}, "toolchain")
    _string(
        _required(toolchain, "ultralytics", "toolchain"),
        "toolchain.ultralytics",
    )
    _string(_required(toolchain, "dfc", "toolchain"), "toolchain.dfc")

    if schema_version == 1:
        calibration = _mapping(_required(manifest, "calibration"), "calibration")
        _reject_unknown_fields(
            calibration, {"count", "selection_sha256"}, "calibration"
        )
        calibration_count = _integer(
            _required(calibration, "count", "calibration"), "calibration count"
        )
        if calibration_count != 1024:
            raise ModelManifestError("calibration count must be 1024")
        calibration_selection_sha256 = _checksum(
            _required(calibration, "selection_sha256", "calibration"),
            "calibration.selection_sha256",
        )
        segmentation_calibration = CalibrationProvenance(
            kind="project-dataset",
            dataset="combined-pothole-dataset",
            count=calibration_count,
            selection_sha256=calibration_selection_sha256,
        )
        depth_calibration = segmentation_calibration
        warnings: tuple[str, ...] = ()
    else:
        segmentation_calibration = _v2_calibration(
            _required(segmentation, "calibration", "segmentation"), "segmentation"
        )
        depth_calibration = _v2_calibration(
            _required(depth, "calibration", "depth"), "depth"
        )
        _validate_platform_metadata(
            segmentation_export_metadata, "segmentation", segmentation_calibration
        )
        _validate_platform_metadata(
            depth_export_metadata, "depth", depth_calibration
        )
        if (
            segmentation_calibration.kind == "platform-default"
            and release_status != "trial"
        ):
            raise ModelManifestError(
                "platform-default segmentation calibration must use trial "
                "release status"
            )
        warnings = (
            ("segmentation_platform_default_calibration",)
            if segmentation_calibration.kind == "platform-default"
            else ()
        )

    for label, path, expected in (
        ("segmentation HEF", segmentation_hef, segmentation_hef_sha256),
        ("depth HEF", depth_hef, depth_hef_sha256),
    ):
        if sha256_file(path) != expected:
            raise ModelManifestError(f"{label} checksum mismatch")

    return ModelSet(
        model_set_id=model_set_id,
        segmentation_dir=segmentation_directory,
        depth_dir=depth_directory,
        manifest_path=manifest_path,
        segmentation_source_sha256=segmentation_source_sha256,
        depth_source_sha256=depth_source_sha256,
        segmentation_hef_sha256=segmentation_hef_sha256,
        depth_hef_sha256=depth_hef_sha256,
        release_status=release_status,
        warnings=warnings,
        segmentation_calibration=segmentation_calibration,
        depth_calibration=depth_calibration,
    )


def _safe_archive_member(info: ZipInfo) -> PurePosixPath:
    name = info.filename
    relative = PurePosixPath(name.rstrip("/"))
    unix_mode = info.external_attr >> 16
    if info.create_system == 3 and stat.S_ISLNK(unix_mode):
        raise ModelManifestError(f"archive member is a symlink: {name}")
    if (
        not name
        or "\\" in name
        or relative.is_absolute()
        or any(part in {"", ".", ".."} for part in relative.parts)
        or not relative.parts
    ):
        raise ModelManifestError(f"unsafe archive member: {name}")
    return relative


def _extract_archive(archive_path: Path, staging: Path) -> None:
    try:
        with ZipFile(archive_path) as archive:
            members: list[tuple[ZipInfo, PurePosixPath]] = []
            seen: set[PurePosixPath] = set()
            for info in archive.infolist():
                relative = _safe_archive_member(info)
                if relative in seen:
                    raise ModelManifestError(
                        f"duplicate archive member: {info.filename}"
                    )
                seen.add(relative)
                members.append((info, relative))

            for info, relative in members:
                destination = staging.joinpath(*relative.parts)
                if info.is_dir():
                    destination.mkdir(parents=True, exist_ok=True)
                    continue
                destination.parent.mkdir(parents=True, exist_ok=True)
                if destination.exists():
                    raise ModelManifestError(
                        f"archive member would overwrite a file: {info.filename}"
                    )
                with archive.open(info) as source, destination.open("xb") as output:
                    shutil.copyfileobj(source, output)
    except (BadZipFile, OSError) as exc:
        if isinstance(exc, ModelManifestError):
            raise
        raise ModelManifestError(f"could not extract model archive: {archive_path}") from exc


def install_model_archive(archive: Path, destination_root: Path) -> Path:
    """Safely extract, validate, and atomically install a versioned model set."""

    archive = Path(archive)
    destination_root = Path(destination_root)
    destination_root.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".install-", dir=destination_root))
    try:
        _extract_archive(archive, staging)
        model_set = load_and_validate_model_set(staging)
        destination = destination_root / model_set.model_set_id
        lock_path = destination_root / f".{model_set.model_set_id}.install.lock"
        try:
            lock_fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError as exc:
            raise FileExistsError(
                f"model set installation already in progress: {destination}"
            ) from exc
        try:
            if os.path.lexists(destination):
                raise FileExistsError(f"model set already installed: {destination}")
            os.rename(staging, destination)
            return destination
        finally:
            os.close(lock_fd)
            lock_path.unlink(missing_ok=True)
    finally:
        if staging.exists():
            shutil.rmtree(staging)


def validate_segmentation_checkpoint(
    path: Path, yolo_factory: Callable[..., object]
) -> dict[str, object]:
    """Validate a source checkpoint and return its source manifest fields."""

    path = Path(path)
    if not path.is_file():
        raise ModelManifestError(f"segmentation checkpoint does not exist: {path}")
    try:
        model = yolo_factory(str(path), task="segment")
    except Exception as exc:
        raise ModelManifestError(f"could not load segmentation checkpoint: {path}") from exc
    if getattr(model, "task", None) != "segment":
        raise ModelManifestError("segmentation checkpoint task must be segment")
    if getattr(model, "names", None) != {0: "pothole"}:
        raise ModelManifestError(
            'segmentation checkpoint classes must be exactly {0: "pothole"}'
        )
    return {
        "task": "segment",
        "classes": {"0": "pothole"},
        "source_sha256": sha256_file(path),
    }
