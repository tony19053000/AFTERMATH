"""The status endpoint the console and the monitored company's admin both read.

Counted from stored telemetry, never estimated. The one number that could be
mistaken for a claim — `open_incidents` — is accompanied by a flag saying
whether detection exists at all, so a zero cannot be read as "we looked and
found nothing" when nothing is looking yet.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from aftermath.api.app import create_app
from aftermath.monitoring.events import TelemetryEvent
from aftermath.monitoring.repository import MonitoredTraceRepository
from aftermath.persistence.artifacts import ArtifactStore
from aftermath.persistence.db import connect, initialize

APP = "vireon-support"


def event(sequence: int, event_type: str, *, trace_id: str, status: str = "OK",
          when: datetime | None = None, **fields) -> TelemetryEvent:
    return TelemetryEvent.model_validate(
        {
            "event_id": f"EVT-{trace_id}-{sequence}",
            "trace_id": trace_id,
            "timestamp": (when or datetime.now(UTC)).isoformat(),
            "sequence_number": sequence,
            "event_type": event_type,
            "application_id": APP,
            "status": status,
            "support_case_id": "CASE-1",
            **fields,
        }
    )


@pytest.fixture()
def repository(tmp_path: Path) -> MonitoredTraceRepository:
    connection = connect(tmp_path / "status.db")
    initialize(connection)
    return MonitoredTraceRepository(connection, ArtifactStore(tmp_path / "artifacts"))


def test_summary_counts_only_what_was_observed(repository: MonitoredTraceRepository) -> None:
    repository.ingest([
        event(0, "RUN_STARTED", trace_id="TRC-1", status="STARTED"),
        event(1, "RUN_COMPLETED", trace_id="TRC-1", duration_ms=1200),
        event(0, "RUN_STARTED", trace_id="TRC-2", status="STARTED"),
        event(1, "RUN_COMPLETED", trace_id="TRC-2", status="ERROR", duration_ms=800),
    ])

    summaries = repository.application_summaries()
    assert len(summaries) == 1

    summary = summaries[0]
    assert summary["application_id"] == APP
    assert summary["trace_count"] == 2
    assert summary["traces_today"] == 2
    assert summary["failed_traces"] == 1
    assert summary["latest_trace"]["trace_id"] in {"TRC-1", "TRC-2"}


def test_yesterdays_runs_are_not_counted_as_today(repository: MonitoredTraceRepository) -> None:
    yesterday = datetime.now(UTC) - timedelta(days=1, hours=2)
    repository.ingest([
        event(0, "RUN_STARTED", trace_id="TRC-OLD", status="STARTED", when=yesterday),
        event(1, "RUN_COMPLETED", trace_id="TRC-OLD", when=yesterday),
        event(0, "RUN_STARTED", trace_id="TRC-NEW", status="STARTED"),
    ])

    summary = repository.application_summaries()[0]
    assert summary["trace_count"] == 2
    assert summary["traces_today"] == 1


def test_an_application_that_never_reported_does_not_appear(
    repository: MonitoredTraceRepository,
) -> None:
    assert repository.application_summaries() == []


class TestStatusEndpoint:
    @pytest.fixture()
    def client(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
        monkeypatch.setenv("AFTERMATH_DB_URL", f"sqlite:///{tmp_path / 'status_api.db'}")
        monkeypatch.setenv("AFTERMATH_ARTIFACT_DIR", str(tmp_path / "artifacts"))
        return TestClient(create_app())

    def test_status_with_nothing_monitored_is_honest_zeros(self, client: TestClient) -> None:
        body = client.get("/api/telemetry/status").json()

        assert body["applications"] == []
        assert body["monitored_application_count"] == 0
        assert body["traces_today"] == 0
        assert body["open_incidents"] == 0

    def test_open_incidents_is_zero_and_says_detection_is_not_built(
        self, client: TestClient
    ) -> None:
        """A zero must not imply a detector looked and found nothing."""
        body = client.get("/api/telemetry/status").json()

        assert body["open_incidents"] == 0
        assert body["incident_detection_available"] is False

    def test_status_reflects_ingested_telemetry(self, client: TestClient) -> None:
        batch = {
            "application_id": APP,
            "events": [
                event(0, "RUN_STARTED", trace_id="TRC-A", status="STARTED").model_dump(mode="json"),
                event(1, "USER_MESSAGE", trace_id="TRC-A").model_dump(mode="json"),
                event(2, "RUN_COMPLETED", trace_id="TRC-A", duration_ms=900).model_dump(mode="json"),
            ],
        }
        assert client.post("/api/telemetry/events", json=batch).status_code == 202

        body = client.get("/api/telemetry/status").json()
        assert body["monitored_application_count"] == 1
        assert body["trace_count"] == 1
        assert body["applications"][0]["latest_trace"]["trace_id"] == "TRC-A"
        assert body["applications"][0]["latest_trace"]["support_case_id"] == "CASE-1"
