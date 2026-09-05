"""Non-blocking queue consumer for idempotent RoadWatch multipart uploads."""

from __future__ import annotations

from dataclasses import dataclass
import random
import re
import threading
import time
from typing import Any, Callable

from .api_contract import (
    PermanentEventError,
    bounded_retry_after,
    detection_id_from_success,
    multipart_form,
    validate_event_for_upload,
)
from .event_ledger import EventLedger, PendingEvent


MAX_PUBLIC_ERROR_LENGTH = 500
_CREDENTIAL_TEXT = re.compile(
    r"(?:x-device-api-key|api[_ -]?key|authorization|bearer\s|credential|token|secret)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class UploadResult:
    action: str
    client_event_id: str | None = None
    status_code: int | None = None
    detail: str | None = None


class RoadWatchUploader:
    def __init__(
        self,
        ledger: EventLedger,
        *,
        api_url: str,
        device_api_key: str,
        session: Any | None = None,
        clock: Callable[[], float] = time.time,
        jitter: Callable[[float, float], float] = random.uniform,
        timeout: tuple[float, float] = (5.0, 20.0),
        candidate_upload_enabled: bool = False,
    ) -> None:
        if not api_url.startswith(("http://", "https://")):
            raise ValueError("api_url must be HTTP(S)")
        if not device_api_key.strip():
            raise ValueError("device_api_key is required")
        if session is None:
            import requests
            session = requests.Session()
        self._ledger = ledger
        self._endpoint = api_url.rstrip("/") + "/detections"
        self._candidate_endpoint = api_url.rstrip("/") + "/candidates"
        self.candidate_upload_enabled = candidate_upload_enabled
        self._key = device_api_key
        self._session = session
        self._clock = clock
        self._jitter = jitter
        self._timeout = timeout
        self.authentication_paused = False

    def run_once(self) -> UploadResult:
        if self.authentication_paused:
            return UploadResult("auth_paused")
        event = self._ledger.claim_due(self._clock(), include_candidates=self.candidate_upload_enabled)
        if event is None:
            return UploadResult("idle")
        try:
            validate_event_for_upload(event)
        except PermanentEventError as exc:
            detail = str(exc)
            self._ledger.mark_review(event.client_event_id, detail)
            return UploadResult("review", event.client_event_id, detail=detail)
        try:
            response = self._post(event)
        except Exception as exc:
            return self._retry(event, f"network error: {type(exc).__name__}")
        status = int(response.status_code)
        if status in {200, 201}:
            try:
                detection_id = detection_id_from_success(status, response.json())
            except (KeyError, TypeError, ValueError) as exc:
                return self._retry(event, f"invalid success response: {type(exc).__name__}")
            self._ledger.mark_delivered(event.client_event_id, detection_id)
            return UploadResult("delivered", event.client_event_id, status)
        if status == 401:
            self.authentication_paused = True
            self._ledger.schedule_retry(event.client_event_id, next_retry_at=self._clock(), error="device authentication failed")
            return UploadResult("auth_paused", event.client_event_id, status)
        detail = self._http_error(status, response)
        if status == 429:
            delay = bounded_retry_after(response.headers.get("Retry-After"))
            return self._retry(event, detail, status, delay=delay)
        if status >= 500:
            return self._retry(event, detail, status)
        self._ledger.mark_review(event.client_event_id, detail)
        return UploadResult("review", event.client_event_id, status, detail)

    def _post(self, event: PendingEvent) -> Any:
        form = multipart_form(event)
        with event.evidence_path.open("rb") as evidence:
            return self._session.post(
                self._candidate_endpoint if event.payload.get("event_kind") == "candidate" else self._endpoint,
                headers={"X-Device-API-Key": self._key},
                data=form,
                files={"image": (event.evidence_path.name, evidence, "image/jpeg")},
                timeout=self._timeout,
            )

    def _http_error(self, status: int, response: Any) -> str:
        prefix = f"HTTP {status}: "
        try:
            body = response.json()
            detail = str(body.get("detail", "request rejected"))
        except (TypeError, ValueError, AttributeError):
            detail = "request rejected"
        if self._key:
            detail = detail.replace(self._key, "[REDACTED]")
        if _CREDENTIAL_TEXT.search(detail):
            detail = "request rejected"
        remaining = MAX_PUBLIC_ERROR_LENGTH - len(prefix)
        return prefix + detail[:remaining]

    def _retry(
        self,
        event: PendingEvent,
        detail: str,
        status_code: int | None = None,
        *,
        delay: float | None = None,
    ) -> UploadResult:
        if delay is None:
            base = min(300.0, 2.0 ** min(event.retry_count, 8))
            delay = self._jitter(base, base * 1.25)
        self._ledger.schedule_retry(event.client_event_id, next_retry_at=self._clock() + delay, error=detail)
        return UploadResult("retry", event.client_event_id, status_code, detail)


class UploaderWorker:
    """Low-rate background consumer that never blocks camera inference."""

    def __init__(self, uploader: RoadWatchUploader, *, poll_interval_s: float = 1.0) -> None:
        self.uploader = uploader
        self.poll_interval_s = poll_interval_s
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="roadwatch-uploader", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            result = self.uploader.run_once()
            if result.action in {"idle", "auth_paused"}:
                self._stop.wait(self.poll_interval_s)

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)


__all__ = ["RoadWatchUploader", "UploaderWorker", "UploadResult"]
