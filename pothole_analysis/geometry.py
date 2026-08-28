"""Back-projection, local road-plane fitting, and pothole geometry."""

from __future__ import annotations

from dataclasses import dataclass
import itertools
import math

import cv2
import numpy as np

from .calibration import CameraCalibration


@dataclass(frozen=True)
class MeasurementSettings:
    road_ring_pixels: int = 15
    min_mask_pixels: int = 100
    min_valid_depth_fraction: float = 0.60
    min_road_samples: int = 500
    max_plane_rms_m: float = 0.03
    mad_cutoff: float = 3.5

    def __post_init__(self) -> None:
        if self.road_ring_pixels < 1 or self.min_mask_pixels < 1 or self.min_road_samples < 3:
            raise ValueError("pixel and sample thresholds must be positive")
        if not 0 < self.min_valid_depth_fraction <= 1:
            raise ValueError("min_valid_depth_fraction must be in (0, 1]")
        if self.max_plane_rms_m <= 0 or self.mad_cutoff <= 0:
            raise ValueError("residual and outlier thresholds must be positive")


@dataclass(frozen=True)
class PlaneFit:
    normal: np.ndarray
    offset: float
    rms_residual_m: float
    inlier_count: int


@dataclass(frozen=True)
class GeometryMeasurement:
    mask_pixels: int
    surface_area_cm2: float
    equivalent_diameter_cm: float
    robust_depth_cm: float
    maximum_depth_cm: float
    valid_depth_fraction: float
    road_sample_count: int
    plane_rms_m: float


class MeasurementError(ValueError):
    """Raised when geometry cannot be estimated from the available pixels."""


def backproject(depth_m: np.ndarray, camera_matrix: np.ndarray) -> np.ndarray:
    """Back-project a dense z-depth map into camera-coordinate XYZ points."""
    depth = np.asarray(depth_m, dtype=float)
    matrix = np.asarray(camera_matrix, dtype=float)
    if depth.ndim != 2:
        raise ValueError("depth map must be two-dimensional")
    if matrix.shape != (3, 3):
        raise ValueError("camera_matrix must be 3x3")
    yy, xx = np.indices(depth.shape, dtype=float)
    x = (xx - matrix[0, 2]) * depth / matrix[0, 0]
    y = (yy - matrix[1, 2]) * depth / matrix[1, 1]
    return np.stack((x, y, depth), axis=-1)


def _svd_plane(points: np.ndarray) -> tuple[np.ndarray, float, np.ndarray]:
    centroid = points.mean(axis=0)
    _, _, vectors = np.linalg.svd(points - centroid, full_matrices=False)
    normal = vectors[-1]
    normal = normal / np.linalg.norm(normal)
    if float(np.dot(normal, centroid)) > 0:
        normal = -normal
    offset = -float(np.dot(normal, centroid))
    residuals = points @ normal + offset
    return normal, offset, residuals


def fit_plane(points_xyz: np.ndarray, mad_cutoff: float = 3.5) -> PlaneFit:
    """Fit a plane with iterative median-absolute-deviation rejection."""
    points = np.asarray(points_xyz, dtype=float)
    if points.ndim != 2 or points.shape[1] != 3:
        raise ValueError("points must have shape (N, 3)")
    points = points[np.isfinite(points).all(axis=1)]
    if len(points) < 3:
        raise MeasurementError("at least three finite road points are required")
    if len(points) <= 40:
        triplets = itertools.combinations(range(len(points)), 3)
    else:
        rng = np.random.default_rng(0)
        triplets = (rng.choice(len(points), size=3, replace=False) for _ in range(256))
    best: tuple[tuple[float, float], np.ndarray] | None = None
    for indices in triplets:
        sample = points[np.asarray(indices)]
        candidate = np.cross(sample[1] - sample[0], sample[2] - sample[0])
        norm = float(np.linalg.norm(candidate))
        if norm < 1e-12:
            continue
        candidate /= norm
        candidate_offset = -float(np.dot(candidate, sample[0]))
        absolute = np.abs(points @ candidate + candidate_offset)
        score = (float(np.median(absolute)), float(np.percentile(absolute, 75)))
        if best is None or score < best[0]:
            best = (score, absolute)
    if best is None:
        raise MeasurementError("road points do not define a plane")
    initial_residuals = best[1]
    initial_median = float(np.median(initial_residuals))
    initial_mad = float(np.median(np.abs(initial_residuals - initial_median)))
    initial_scale = max(1.4826 * initial_mad, 1e-6)
    inliers = initial_residuals <= initial_median + mad_cutoff * initial_scale
    for _ in range(4):
        normal, offset, _ = _svd_plane(points[inliers])
        all_residuals = points @ normal + offset
        active = all_residuals[inliers]
        median = float(np.median(active))
        mad = float(np.median(np.abs(active - median)))
        scale = max(1.4826 * mad, 1e-9)
        updated = np.abs(all_residuals - median) <= mad_cutoff * scale
        if updated.sum() < 3 or np.array_equal(updated, inliers):
            break
        inliers = updated
    normal, offset, residuals = _svd_plane(points[inliers])
    rms = float(np.sqrt(np.mean(residuals**2)))
    return PlaneFit(normal, offset, rms, int(inliers.sum()))


def _ray_plane_intersections(
    u: np.ndarray,
    v: np.ndarray,
    camera_matrix: np.ndarray,
    plane: PlaneFit,
) -> np.ndarray:
    rays = np.stack(
        (
            (u - camera_matrix[0, 2]) / camera_matrix[0, 0],
            (v - camera_matrix[1, 2]) / camera_matrix[1, 1],
            np.ones_like(u),
        ),
        axis=-1,
    )
    denominator = rays @ plane.normal
    scale = np.full_like(denominator, np.nan, dtype=float)
    valid = np.abs(denominator) > 1e-9
    scale[valid] = -plane.offset / denominator[valid]
    return rays * scale[..., None]


def _projected_mask_area_m2(mask: np.ndarray, camera_matrix: np.ndarray, plane: PlaneFit) -> float:
    y, x = np.nonzero(mask)
    if not len(x):
        return 0.0
    x = x.astype(float)
    y = y.astype(float)
    p00 = _ray_plane_intersections(x - 0.5, y - 0.5, camera_matrix, plane)
    p10 = _ray_plane_intersections(x + 0.5, y - 0.5, camera_matrix, plane)
    p11 = _ray_plane_intersections(x + 0.5, y + 0.5, camera_matrix, plane)
    p01 = _ray_plane_intersections(x - 0.5, y + 0.5, camera_matrix, plane)
    first = 0.5 * np.linalg.norm(np.cross(p10 - p00, p11 - p00), axis=1)
    second = 0.5 * np.linalg.norm(np.cross(p11 - p00, p01 - p00), axis=1)
    areas = first + second
    return float(np.nansum(areas[np.isfinite(areas)]))


def measure_mask(
    mask: np.ndarray,
    depth_m: np.ndarray,
    calibration: CameraCalibration,
    settings: MeasurementSettings | None = None,
) -> GeometryMeasurement:
    """Estimate planar footprint and below-road depth for one pothole mask."""
    settings = settings or MeasurementSettings()
    mask_array = np.asarray(mask, dtype=bool)
    depth = np.asarray(depth_m, dtype=float)
    if mask_array.shape != depth.shape:
        raise ValueError("mask and depth map must have identical shapes")
    mask_pixels = int(mask_array.sum())
    if mask_pixels < settings.min_mask_pixels:
        raise MeasurementError("pothole mask is below the minimum pixel area")
    valid_depth = np.isfinite(depth) & (depth > 0)
    valid_inside = mask_array & valid_depth
    valid_fraction = float(valid_inside.sum() / mask_pixels)
    if valid_fraction < settings.min_valid_depth_fraction:
        raise MeasurementError("insufficient valid depth inside pothole mask")

    kernel_size = settings.road_ring_pixels * 2 + 1
    kernel = np.ones((kernel_size, kernel_size), dtype=np.uint8)
    dilated = cv2.dilate(mask_array.astype(np.uint8), kernel, iterations=1).astype(bool)
    road_ring = dilated & ~mask_array & valid_depth
    road_sample_count = int(road_ring.sum())
    if road_sample_count < settings.min_road_samples:
        raise MeasurementError("insufficient valid road-ring depth samples")

    points = backproject(depth, calibration.camera_matrix)
    plane = fit_plane(points[road_ring], settings.mad_cutoff)
    signed_distance = points[valid_inside] @ plane.normal + plane.offset
    below_plane = np.maximum(0.0, -signed_distance)
    robust_depth_cm = float(np.percentile(below_plane, 95) * 100.0)
    maximum_depth_cm = float(np.max(below_plane) * 100.0)
    area_cm2 = _projected_mask_area_m2(mask_array, calibration.camera_matrix, plane) * 10_000.0
    equivalent_diameter_cm = 2.0 * math.sqrt(area_cm2 / math.pi)
    return GeometryMeasurement(
        mask_pixels=mask_pixels,
        surface_area_cm2=area_cm2,
        equivalent_diameter_cm=equivalent_diameter_cm,
        robust_depth_cm=robust_depth_cm,
        maximum_depth_cm=maximum_depth_cm,
        valid_depth_fraction=valid_fraction,
        road_sample_count=road_sample_count,
        plane_rms_m=plane.rms_residual_m,
    )
