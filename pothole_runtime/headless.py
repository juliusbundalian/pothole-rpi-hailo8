"""Operational headless RoadWatch entrypoint with GPS, ledger, and uploader."""

from __future__ import annotations

from dataclasses import replace
import os
import sys
from typing import Any, Callable, Mapping

from . import app
from .connection import ApiConnectionConfig
from .event_ledger import EventLedger
from .event_pipeline import EventPipelineConfig, RoadWatchEventPipeline
from .gps import FixedTestLocationProvider, GpsFixBuffer, NeoM8NReader
from .uploader import RoadWatchUploader, UploaderWorker


FIXED_TEST_CONFIRMATION = "SAN_LORENZO_RUIZ_TEST_ONLY"


def build_location_resources(
    environment: Mapping[str, str],
    *,
    serial_factory: Callable[..., Any] | None = None,
) -> tuple[Any, NeoM8NReader | None, Any | None]:
    source = environment.get("ROADWATCH_LOCATION_SOURCE", "gps").strip().lower()
    if source == "fixed_test":
        confirmation = environment.get("ROADWATCH_FIXED_LOCATION_CONFIRM", "")
        if confirmation != FIXED_TEST_CONFIRMATION:
            raise ValueError(
                "fixed test location confirmation requires "
                "ROADWATCH_FIXED_LOCATION_CONFIRM="
                + FIXED_TEST_CONFIRMATION
            )
        return FixedTestLocationProvider(), None, None
    if source != "gps":
        raise ValueError("ROADWATCH_LOCATION_SOURCE must be gps or fixed_test")

    gps_port = environment.get("ROADWATCH_GPS_PORT", "/dev/serial0")
    gps_baud = int(environment.get("ROADWATCH_GPS_BAUD", "9600"))
    if serial_factory is None:
        try:
            import serial
        except ImportError as exc:
            raise RuntimeError("pyserial is required for NEO-M8N headless mode") from exc
        serial_factory = serial.Serial
    stream = serial_factory(gps_port, gps_baud, timeout=1.0)
    fixes = GpsFixBuffer()
    return fixes, NeoM8NReader(stream, fixes), stream


class HeadlessResources:
    def __init__(self) -> None:
        connection = ApiConnectionConfig.from_environment(os.environ)

        self.ledger = EventLedger(
            connection.state_dir / "events.sqlite3", connection.state_dir / "evidence"
        )
        self.ledger.recover_uploading()
        self.ledger.recover_captured()
        self.fixes, self.gps_reader, self.gps_stream = build_location_resources(os.environ)
        if self.gps_reader is None:
            print(
                "WARNING: fixed test locations are enabled; coordinates are simulated "
                "and advance once per finalized pothole event",
                file=sys.stderr,
            )
        self.pipeline = RoadWatchEventPipeline(
            self.ledger,
            self.fixes,
            EventPipelineConfig(
                model_version=os.getenv("ROADWATCH_SEGMENTATION_VERSION", "hailo-seg-v1"),
                calibration_version=os.getenv("ROADWATCH_CALIBRATION_VERSION", "field-calibration-v1"),
                depth_model_version=os.getenv("ROADWATCH_DEPTH_VERSION", "hailo-depth-v1"),
                surface_type=os.getenv("ROADWATCH_SURFACE_TYPE", "unknown"),
                track_max_gap_s=float(os.getenv("ROADWATCH_TRACK_MAX_GAP_S", "0.8")),
                single_sighting_confidence=(
                    float(os.environ["ROADWATCH_SINGLE_SIGHTING_CONFIDENCE"])
                    if os.getenv("ROADWATCH_SINGLE_SIGHTING_CONFIDENCE") else None
                ),
            ),
        )
        self.uploader_worker = UploaderWorker(RoadWatchUploader(
            self.ledger, api_url=connection.api_url, device_api_key=connection.device_api_key,
            candidate_upload_enabled=os.getenv("ROADWATCH_CANDIDATE_UPLOAD_ENABLED", "false").lower() == "true",
        ))
        self._closed = False

    def start(self) -> None:
        if self.gps_reader is not None:
            self.gps_reader.start()
        self.uploader_worker.start()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.pipeline.flush()
        finally:
            self.uploader_worker.close()
            if self.gps_reader is not None:
                self.gps_reader.close()
            if self.gps_stream is not None:
                self.gps_stream.close()
            self.ledger.close()


def main(argv: list[str] | None = None) -> int:
    arguments = list(argv if argv is not None else sys.argv[1:])
    if "-h" in arguments or "--help" in arguments:
        return app.main(arguments)
    resources: HeadlessResources | None = None
    try:
        resources = HeadlessResources()
        resources.start()
        dependencies = replace(app.AppDependencies(), event_processor=resources.pipeline)
        if "--no-preview" not in arguments and "--preview" not in arguments:
            arguments.append("--no-preview")
        if "--no-record" not in arguments and "--record" not in arguments:
            arguments.append("--no-record")
        return app.main(arguments, dependencies)
    except (RuntimeError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    finally:
        if resources is not None:
            resources.close()


if __name__ == "__main__":
    raise SystemExit(main())
