"""Crash-safe local queue for pothole evidence and API delivery."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
import re
from pathlib import Path
import sqlite3
import tempfile
import threading
from typing import Mapping
from uuid import uuid4


@dataclass(frozen=True)
class PendingEvent:
    client_event_id: str
    scene_id: str
    state: str
    payload: dict[str, object]
    evidence_path: Path
    evidence_sha256: str
    retry_count: int


class EventLedger:
    STATES = {"captured", "ready", "uploading", "delivered", "review"}

    def __init__(self, database_path: Path, evidence_directory: Path) -> None:
        self.database_path = Path(database_path)
        self.evidence_directory = Path(evidence_directory)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self.evidence_directory.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.database_path, timeout=10.0, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.execute(
            """CREATE TABLE IF NOT EXISTS events (
                client_event_id TEXT PRIMARY KEY,
                scene_id TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('captured','ready','uploading','delivered','review')),
                payload_json TEXT NOT NULL,
                evidence_path TEXT NOT NULL,
                evidence_sha256 TEXT NOT NULL,
                retry_count INTEGER NOT NULL DEFAULT 0,
                next_retry_at REAL NOT NULL DEFAULT 0,
                last_error TEXT,
                server_detection_id TEXT,
                created_at TEXT NOT NULL,
                acknowledged_at TEXT
            )"""
        )
        self._db.execute("CREATE INDEX IF NOT EXISTS ix_events_due ON events(state, next_retry_at, created_at)")
        self._db.execute("""CREATE TABLE IF NOT EXISTS event_audit (
            id INTEGER PRIMARY KEY, client_event_id TEXT NOT NULL,
            action TEXT NOT NULL, recorded_at TEXT NOT NULL, detail TEXT
        )""")
        self._db.commit()

    def _audit(self, event_id: str, action: str, detail: str = "") -> None:
        self._db.execute("INSERT INTO event_audit(client_event_id,action,recorded_at,detail) VALUES(?,?,?,?)",
                         (event_id, action, datetime.now(timezone.utc).isoformat(), detail))

    def record_sightings(self, sightings: list[tuple[str, Mapping[str, object]]]) -> None:
        if not sightings:
            return
        with self._lock:
            for event_id, detail in sightings:
                self._audit(event_id, "sighting", json.dumps(dict(detail), allow_nan=False))
            self._db.commit()

    def recover_captured(self) -> int:
        """Freeze unfinished evidence for review after an interrupted process."""
        with self._lock:
            rows = self._db.execute("SELECT client_event_id,payload_json FROM events WHERE state='captured'").fetchall()
            for row in rows:
                payload = json.loads(row["payload_json"])
                payload.update(event_kind="candidate", detection_status="needs_review",
                               review_reason="interrupted_before_finalization")
                self._db.execute("UPDATE events SET state='ready',payload_json=? WHERE client_event_id=?",
                                 (json.dumps(payload, allow_nan=False), row["client_event_id"]))
                self._audit(row["client_event_id"], "recovered_candidate")
            self._db.commit()
            return len(rows)

    def _sync_evidence_directory(self) -> None:
        descriptor = os.open(self.evidence_directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def recover_uploading(self) -> int:
        with self._lock:
            cursor = self._db.execute("UPDATE events SET state='ready' WHERE state='uploading'")
            self._db.commit()
            return cursor.rowcount

    def capture(self, payload: Mapping[str, object], evidence_jpeg: bytes, *, state: str = "ready") -> PendingEvent:
        client_event_id = str(payload.get("client_event_id", "")).strip()
        scene_id = str(payload.get("scene_id", "")).strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]+", client_event_id) or not scene_id:
            raise ValueError("client_event_id and scene_id are required")
        if not evidence_jpeg:
            raise ValueError("evidence JPEG must not be empty")
        if state not in {"captured", "ready", "review"}:
            raise ValueError("new events must start captured, ready or review")
        canonical = json.dumps(dict(payload), separators=(",", ":"), sort_keys=True, allow_nan=False)
        digest = hashlib.sha256(evidence_jpeg).hexdigest()
        final_path = self.evidence_directory / f"{client_event_id}.jpg"
        if final_path.exists() or final_path.is_symlink():
            raise FileExistsError(f"evidence already exists: {final_path}")
        descriptor, temporary_name = tempfile.mkstemp(prefix=f".{client_event_id}.", suffix=".partial", dir=self.evidence_directory)
        temporary_path = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(evidence_jpeg)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary_path, final_path)
            self._sync_evidence_directory()
            try:
                with self._lock:
                    self._db.execute(
                        "INSERT INTO events(client_event_id,scene_id,state,payload_json,evidence_path,evidence_sha256,created_at) VALUES(?,?,?,?,?,?,?)",
                        (client_event_id, scene_id, state, canonical, str(final_path), digest, datetime.now(timezone.utc).isoformat()),
                    )
                    self._audit(client_event_id, "captured", state)
                    self._db.commit()
            except BaseException:
                with self._lock:
                    self._db.rollback()
                final_path.unlink(missing_ok=True)
                raise
        finally:
            temporary_path.unlink(missing_ok=True)
        return self.get(client_event_id)

    def update_captured(self, client_event_id: str, payload: Mapping[str, object],
                        evidence_jpeg: bytes | None = None) -> PendingEvent:
        """Select better evidence before queueing; retain previous versions locally."""
        canonical = json.dumps(dict(payload), separators=(",", ":"), sort_keys=True, allow_nan=False)
        with self._lock:
            event = self.get(client_event_id)
            if event.state != "captured":
                raise RuntimeError("only captured events may change")
            if payload.get("client_event_id") != client_event_id or payload.get("scene_id") != event.scene_id:
                raise ValueError("event identity cannot change")
            path, digest = event.evidence_path, event.evidence_sha256
            if evidence_jpeg is not None:
                if not evidence_jpeg:
                    raise ValueError("evidence JPEG must not be empty")
                digest = hashlib.sha256(evidence_jpeg).hexdigest()
                if digest != event.evidence_sha256:
                    path = self.evidence_directory / f"{client_event_id}-{digest}.jpg"
                    # Exclusive, versioned file: a crash never corrupts the selected JPEG.
                    if not path.exists():
                        descriptor, name = tempfile.mkstemp(prefix=".candidate-", suffix=".partial", dir=self.evidence_directory)
                        temporary = Path(name)
                        try:
                            with os.fdopen(descriptor, "wb") as stream:
                                stream.write(evidence_jpeg)
                                stream.flush()
                                os.fsync(stream.fileno())
                            os.replace(temporary, path)
                            self._sync_evidence_directory()
                        finally:
                            temporary.unlink(missing_ok=True)
                    elif path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                        raise ValueError("unsafe existing evidence revision")
            self._db.execute("UPDATE events SET payload_json=?,evidence_path=?,evidence_sha256=? WHERE client_event_id=?",
                             (canonical, str(path), digest, client_event_id))
            self._audit(client_event_id, "candidate_updated", str(payload.get("sighting_count", "")))
            self._db.commit()
            return self.get(client_event_id)

    def finalize_capture(self, client_event_id: str, payload: Mapping[str, object]) -> PendingEvent:
        with self._lock:
            self.update_captured(client_event_id, payload)
            self._db.execute("UPDATE events SET state='ready' WHERE client_event_id=? AND state='captured'", (client_event_id,))
            self._audit(client_event_id, "queued", str(payload.get("review_reason", "confirmed")))
            self._db.commit()
            return self.get(client_event_id)

    def get(self, client_event_id: str) -> PendingEvent:
        with self._lock:
            row = self._db.execute("SELECT * FROM events WHERE client_event_id=?", (client_event_id,)).fetchone()
        if row is None:
            raise KeyError(client_event_id)
        return self._event(row)

    def claim_due(self, now_epoch: float, *, include_candidates: bool = True) -> PendingEvent | None:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                row = self._db.execute(
                    "SELECT * FROM events WHERE state='ready' AND next_retry_at<=? "
                    "AND (? OR COALESCE(json_extract(payload_json,'$.event_kind'),'detection')!='candidate') "
                    "ORDER BY created_at, client_event_id LIMIT 1",
                    (now_epoch, include_candidates),
                ).fetchone()
                if row is None:
                    self._db.commit()
                    return None
                self._db.execute("UPDATE events SET state='uploading' WHERE client_event_id=?", (row["client_event_id"],))
                self._audit(row["client_event_id"], "upload_started")
                self._db.commit()
            except BaseException:
                self._db.rollback()
                raise
        return self.get(row["client_event_id"])

    def mark_delivered(self, client_event_id: str, server_detection_id: str) -> None:
        self._transition(client_event_id, "delivered", server_detection_id=server_detection_id, acknowledged_at=datetime.now(timezone.utc).isoformat())

    def mark_review(self, client_event_id: str, error: str) -> None:
        self._transition(client_event_id, "review", last_error=error[:1000])

    def schedule_retry(self, client_event_id: str, *, next_retry_at: float, error: str) -> None:
        with self._lock:
            cursor = self._db.execute(
                "UPDATE events SET state='ready', retry_count=retry_count+1, next_retry_at=?, last_error=? WHERE client_event_id=? AND state='uploading'",
                (next_retry_at, error[:1000], client_event_id),
            )
            if cursor.rowcount != 1:
                self._db.rollback()
                raise RuntimeError("event is not claimed for upload")
            self._audit(client_event_id, "upload_retry", error[:1000])
            self._db.commit()

    def prune_delivered(self, before: datetime) -> int:
        if before.tzinfo is None or before.utcoffset() is None:
            raise ValueError("retention cutoff must be timezone-aware")
        cutoff = before.astimezone(timezone.utc).isoformat()
        with self._lock:
            rows = self._db.execute(
                "SELECT client_event_id,evidence_path FROM events WHERE state='delivered' AND acknowledged_at<?",
                (cutoff,),
            ).fetchall()
            evidence_root = self.evidence_directory.resolve()
            removed: list[str] = []
            for row in rows:
                path = Path(row["evidence_path"])
                try:
                    if path.parent.resolve() != evidence_root:
                        continue
                    path.unlink(missing_ok=True)
                except OSError:
                    continue
                removed.append(row["client_event_id"])
            if removed:
                placeholders = ",".join("?" for _ in removed)
                self._db.execute(f"DELETE FROM events WHERE client_event_id IN ({placeholders})", removed)
            self._db.commit()
            return len(removed)

    def _transition(self, client_event_id: str, state: str, **values: object) -> None:
        if state not in self.STATES:
            raise ValueError("invalid event state")
        assignments = ["state=?", *[f"{name}=?" for name in values]]
        parameters = [state, *values.values(), client_event_id]
        with self._lock:
            cursor = self._db.execute(
                f"UPDATE events SET {','.join(assignments)} WHERE client_event_id=? AND state='uploading'",
                parameters,
            )
            if cursor.rowcount != 1:
                self._db.rollback()
                raise RuntimeError("event is not claimed for upload")
            self._audit(client_event_id, state, str(values.get("last_error", "")))
            self._db.commit()

    @staticmethod
    def _event(row: sqlite3.Row) -> PendingEvent:
        return PendingEvent(
            client_event_id=row["client_event_id"], scene_id=row["scene_id"], state=row["state"],
            payload=json.loads(row["payload_json"]), evidence_path=Path(row["evidence_path"]),
            evidence_sha256=row["evidence_sha256"], retry_count=row["retry_count"],
        )

    def close(self) -> None:
        with self._lock:
            self._db.close()


def new_event_identity() -> tuple[str, str]:
    return str(uuid4()), str(uuid4())


__all__ = ["EventLedger", "PendingEvent", "new_event_identity"]
