"""Operational headless RoadWatch entrypoint with GPS, ledger, and uploader."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import os
import sys

from . import app
from .connection import ApiConnectionConfig
from .event_ledger import EventLedger
from .event_pipeline import EventPipelineConfig, RoadWatchEventPipeline
from .gps import GpsFixBuffer, NeoM8NReader
from .uploader import RoadWatchUploader, UploaderWorker


class HeadlessResources:
    def __init__(self) -> None:
        connection = ApiConnectionConfig.from_environment(os.environ)
        gps_port = os.getenv("ROADWATCH_GPS_PORT", "/dev/serial0")
        gps_baud = int(os.getenv("ROADWATCH_GPS_BAUD", "9600"))
        try:
            import serial
        except ImportError as exc:
            raise RuntimeError("pyserial is required for NEO-M8N headless mode") from exc

        self.ledger = EventLedger(
            connection.state_dir / "events.sqlite3", connection.state_dir / "evidence"
        )
        self.ledger.recover_uploading()
        self.ledger.prune_delivered(datetime.now(timezone.utc) - timedelta(days=3))
        self.gps_stream = serial.Serial(gps_port, gps_baud, timeout=1.0)
        self.fixes = GpsFixBuffer()
        self.gps_reader = NeoM8NReader(self.gps_stream, self.fixes)
        self.pipeline = RoadWatchEventPipeline(
            self.ledger,
            self.fixes,
            EventPipelineConfig(
                model_version=os.getenv("ROADWATCH_SEGMENTATION_VERSION", "hailo-seg-v1"),
                calibration_version=os.getenv("ROADWATCH_CALIBRATION_VERSION", "field-calibration-v1"),
                depth_model_version=os.getenv("ROADWATCH_DEPTH_VERSION", "hailo-depth-v1"),
                surface_type=os.getenv("ROADWATCH_SURFACE_TYPE", "unknown"),
            ),
        )
        self.uploader_worker = UploaderWorker(RoadWatchUploader(
            self.ledger, api_url=connection.api_url, device_api_key=connection.device_api_key,
        ))
        self._closed = False

    def start(self) -> None:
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
            self.gps_reader.close()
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
        if "--no-preview" not in arguments:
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
