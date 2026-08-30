"""Ingestion and read API for passively monitored applications.

One write endpoint and two read endpoints. The write endpoint is the only place
in AFTERMATH that accepts data from outside; everything it stores is what a
monitored application chose to report, and the schema in
`monitoring.events` decides what that is allowed to include.

Deliberately permissive about *availability* and strict about *content*: a
monitored application must be able to fail to reach us without consequence, but
malformed or privileged telemetry is refused with a 422 rather than stored.
"""

from __future__ import annotations

import os
import sqlite3
from typing import Any

from fastapi import APIRouter, Header, HTTPException

from aftermath.config import get_settings
from aftermath.monitoring.events import TelemetryBatch
from aftermath.monitoring.repository import (
    MonitoredTraceNotFoundError,
    MonitoredTraceRepository,
)
from aftermath.persistence.artifacts import ArtifactStore
from aftermath.persistence.db import connect, initialize

router = APIRouter()

# Optional shared secret. Unset means "accept local telemetry", which is the
# right default for a developer machine and is stated as such in `.env.example`.
API_KEY_ENV = "AFTERMATH_INGEST_KEY"


def _repository() -> tuple[sqlite3.Connection, MonitoredTraceRepository]:
    """Open a short-lived connection for one request.

    SQLite connections are not shareable across threads, and FastAPI serves
    requests on a threadpool, so a per-request connection is the honest option
    here rather than a module-level handle that would fail intermittently.
    """
    settings = get_settings()
    connection = connect(settings.sqlite_path())
    initialize(connection)
    return connection, MonitoredTraceRepository(connection, ArtifactStore(settings.artifact_dir))


def _check_key(provided: str | None) -> None:
    expected = os.environ.get(API_KEY_ENV)
    if expected and provided != expected:
        raise HTTPException(status_code=401, detail="invalid or missing ingest key")


@router.post("/telemetry/events", status_code=202)
def ingest_events(
    batch: TelemetryBatch,
    x_aftermath_key: str | None = Header(default=None),
) -> dict[str, Any]:
    """Accept a batch of telemetry events from a monitored application.

    Returns 202: the events are stored, but AFTERMATH makes no claim about what
    they mean. Interpretation is a later phase.
    """
    _check_key(x_aftermath_key)
    connection, repository = _repository()
    try:
        return repository.ingest(batch.events)
    finally:
        connection.close()


@router.get("/telemetry/traces")
def list_traces(limit: int = 50, application_id: str | None = None) -> dict[str, Any]:
    """Monitored runs, most recent first."""
    connection, repository = _repository()
    try:
        traces = repository.list_traces(limit=min(max(limit, 1), 200), application_id=application_id)
        return {"traces": traces, "count": len(traces)}
    finally:
        connection.close()


@router.get("/telemetry/traces/{trace_id}")
def get_trace(trace_id: str) -> dict[str, Any]:
    """One monitored run with its ordered events."""
    connection, repository = _repository()
    try:
        return repository.get(trace_id)
    except MonitoredTraceNotFoundError:
        raise HTTPException(status_code=404, detail=f"no monitored trace {trace_id}") from None
    finally:
        connection.close()


@router.get("/telemetry/status")
def monitoring_status() -> dict[str, Any]:
    """Live summary of what AFTERMATH is currently monitoring.

    Every number here is counted from stored telemetry. `open_incidents` is zero
    because incident detection over monitored traces is not built yet — it is
    reported as a real count of nothing, not as a placeholder, and the console
    says so rather than implying a detector is watching.
    """
    connection, repository = _repository()
    try:
        applications = repository.application_summaries()
    finally:
        connection.close()

    return {
        "applications": applications,
        "monitored_application_count": len(applications),
        "open_incidents": 0,
        "incident_detection_available": False,
        "traces_today": sum(app["traces_today"] for app in applications),
        "trace_count": sum(app["trace_count"] for app in applications),
    }
