"""Staging-only idempotency smoke check for the RoadWatch detections API."""

from __future__ import annotations

import base64
import binascii
import hashlib
import time
from typing import Callable, Mapping
from urllib.parse import urlsplit
from uuid import UUID, uuid5

from .api_contract import detection_id_from_success
from .connection import ApiConnectionConfig


SMOKE_NAMESPACE = UUID("44444444-4444-4444-8444-444444444444")
_TIMEOUT = (5.0, 20.0)


def _evidence_from_fixture(fixture: Mapping[str, object]) -> bytes:
    encoded = fixture.get("evidence_base64")
    if not isinstance(encoded, str):
        raise ValueError("fixture evidence_base64 must be a string")
    try:
        evidence = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("fixture evidence_base64 must be valid base64") from exc
    raw_form = fixture.get("form")
    if not isinstance(raw_form, Mapping):
        raise ValueError("fixture form must be an object")
    checksum = raw_form.get("evidence_sha256")
    if not isinstance(checksum, str) or hashlib.sha256(evidence).hexdigest() != checksum:
        raise ValueError("fixture evidence checksum mismatch")
    if not evidence.startswith(b"\xff\xd8\xff"):
        raise ValueError("fixture evidence must be JPEG")
    return evidence


def _form_from_fixture(
    fixture: Mapping[str, object], client_event_id: str, scene_id: str, evidence: bytes
) -> dict[str, str]:
    raw_form = fixture.get("form")
    if not isinstance(raw_form, Mapping):
        raise ValueError("fixture form must be an object")
    form = {str(name): str(value) for name, value in raw_form.items()}
    form["client_event_id"] = client_event_id
    form["scene_id"] = scene_id
    return form


def run_staging_smoke(
    config: ApiConnectionConfig,
    fixture: Mapping[str, object],
    run_id: str,
    session: object,
    *,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, object]:
    """Post the deterministic fixture twice and verify idempotent acknowledgement."""
    if config.environment != "staging":
        raise ValueError("staging smoke is permitted only in staging")

    started_at = clock()
    client_event_id = str(uuid5(SMOKE_NAMESPACE, f"pi-connection-v1:{run_id}:event"))
    scene_id = str(uuid5(SMOKE_NAMESPACE, f"pi-connection-v1:{run_id}:scene"))
    evidence = _evidence_from_fixture(fixture)
    form = _form_from_fixture(fixture, client_event_id, scene_id, evidence)
    endpoint = config.api_url.rstrip("/") + "/detections"
    request = {
        "headers": {"X-Device-API-Key": config.device_api_key},
        "data": form,
        "files": {"image": ("staging-smoke.jpg", evidence, "image/jpeg")},
        "timeout": _TIMEOUT,
    }

    first = session.post(endpoint, **request)
    first_status = int(first.status_code)
    first_id = detection_id_from_success(first_status, first.json())
    second = session.post(endpoint, **request)
    second_status = int(second.status_code)
    second_id = detection_id_from_success(second_status, second.json())
    if first_id != second_id:
        raise ValueError("staging smoke responses must use the same detection ID")

    return {
        "ok": True,
        "endpoint_host": urlsplit(config.api_url).hostname,
        "client_event_id": client_event_id,
        "server_detection_id": first_id,
        "status_codes": [first_status, second_status],
        "elapsed_seconds": round(max(0.0, clock() - started_at), 6),
    }


__all__ = ["SMOKE_NAMESPACE", "run_staging_smoke"]
