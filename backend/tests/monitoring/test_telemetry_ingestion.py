"""Ingestion of telemetry from a monitored application.

The properties defended here are the ones that make a stored trace trustworthy:
events keep the order the application recorded them in, two conversations never
merge, a retry does not duplicate a step, and nothing privileged can be smuggled
in through metadata.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from aftermath.api.app import create_app
from aftermath.monitoring.events import TelemetryEvent, TraceStatus
from aftermath.monitoring.repository import (
    MonitoredTraceNotFoundError,
    MonitoredTraceRepository,
)
from aftermath.persistence.artifacts import ArtifactStore
from aftermath.persistence.db import connect, initialize

APP = "vireon-support"
START = datetime(2026, 8, 30, 12, 0, 0, tzinfo=UTC)


def event(
    sequence: int,
    event_type: str,
    *,
    trace_id: str = "TRC-TEST",
    status: str = "OK",
    session: str | None = "CASE-1",
    **fields,
) -> dict:
    return {
        "event_id": f"EVT-{trace_id}-{sequence}",
        "trace_id": trace_id,
        "timestamp": (START + timedelta(seconds=sequence)).isoformat(),
        "sequence_number": sequence,
        "event_type": event_type,
        "application_id": APP,
        "status": status,
        "session_id": session,
        **fields,
    }


@pytest.fixture()
def repository(tmp_path: Path) -> MonitoredTraceRepository:
    connection = connect(tmp_path / "test.db")
    initialize(connection)
    return MonitoredTraceRepository(connection, ArtifactStore(tmp_path / "artifacts"))


def run_events(trace_id: str = "TRC-TEST") -> list[TelemetryEvent]:
    """The event shape a real support run produces."""
    raw = [
        event(0, "RUN_STARTED", trace_id=trace_id, status="STARTED"),
        event(1, "USER_MESSAGE", trace_id=trace_id, metadata={"text": "Where is my laptop order?"}),
        event(2, "MODEL_REQUEST", trace_id=trace_id, status="STARTED",
              model_provider="gemini", model_name="gemini-3.7-flash"),
        event(3, "MODEL_RESPONSE", trace_id=trace_id, model_provider="gemini",
              model_name="gemini-3.7-flash", duration_ms=1810,
              metadata={"tool_calls": ["list_customer_orders"]}),
        event(4, "TOOL_CALL", trace_id=trace_id, status="STARTED",
              tool_name="list_customer_orders", tool_arguments={"limit": 10}),
        event(5, "TOOL_RESULT", trace_id=trace_id, tool_name="list_customer_orders",
              tool_result={"orders": [{"order_code": "VIR-3AKHPN"}]}, duration_ms=24),
        event(6, "AGENT_RESPONSE", trace_id=trace_id, metadata={"text": "It was delivered."}),
        event(7, "RUN_COMPLETED", trace_id=trace_id, duration_ms=10050),
    ]
    return [TelemetryEvent.model_validate(item) for item in raw]


# ---------------------------------------------------------------- repository


def test_ingest_stores_a_trace_and_its_events(repository: MonitoredTraceRepository) -> None:
    summary = repository.ingest(run_events())

    assert summary["accepted"] == 8
    assert summary["traces"] == ["TRC-TEST"]

    stored = repository.get("TRC-TEST")
    assert stored["trace"]["application_id"] == APP
    assert stored["trace"]["event_count"] == 8
    assert stored["trace"]["status"] == TraceStatus.COMPLETED
    assert stored["trace"]["duration_ms"] == 10050
    assert len(stored["events"]) == 8


def test_events_are_returned_in_recorded_order_however_they_arrive(
    repository: MonitoredTraceRepository,
) -> None:
    shuffled = list(reversed(run_events()))
    repository.ingest(shuffled)

    sequences = [item["sequence_number"] for item in repository.get("TRC-TEST")["events"]]
    assert sequences == sorted(sequences), "ordering is the application's claim, and must be preserved"
    assert sequences == list(range(8))


def test_the_user_message_and_tool_calls_survive_the_round_trip(
    repository: MonitoredTraceRepository,
) -> None:
    repository.ingest(run_events())
    events = repository.get("TRC-TEST")["events"]

    user_message = next(e for e in events if e["event_type"] == "USER_MESSAGE")
    assert user_message["metadata"]["text"] == "Where is my laptop order?"

    call = next(e for e in events if e["event_type"] == "TOOL_CALL")
    result = next(e for e in events if e["event_type"] == "TOOL_RESULT")
    assert call["tool_name"] == "list_customer_orders"
    assert call["tool_arguments"] == {"limit": 10}
    assert result["tool_result"]["orders"][0]["order_code"] == "VIR-3AKHPN"
    assert result["duration_ms"] == 24

    model = next(e for e in events if e["event_type"] == "MODEL_RESPONSE")
    assert model["model_provider"] == "gemini"
    assert model["model_name"] == "gemini-3.7-flash"


def test_two_conversations_do_not_mix(repository: MonitoredTraceRepository) -> None:
    repository.ingest(run_events("TRC-A"))
    repository.ingest(run_events("TRC-B"))

    first = repository.get("TRC-A")
    second = repository.get("TRC-B")
    assert {e["trace_id"] for e in first["events"]} == {"TRC-A"}
    assert {e["trace_id"] for e in second["events"]} == {"TRC-B"}
    assert first["trace"]["event_count"] == 8
    assert second["trace"]["event_count"] == 8
    assert len(repository.list_traces()) == 2


def test_a_retried_batch_does_not_duplicate_steps(repository: MonitoredTraceRepository) -> None:
    repository.ingest(run_events())
    again = repository.ingest(run_events())

    assert again["accepted"] == 0
    assert again["duplicates"] == 8
    assert repository.get("TRC-TEST")["trace"]["event_count"] == 8


def test_a_trace_is_open_until_the_run_completes(repository: MonitoredTraceRepository) -> None:
    repository.ingest(run_events()[:4])
    assert repository.get("TRC-TEST")["trace"]["status"] == TraceStatus.OPEN
    assert repository.get("TRC-TEST")["trace"]["artifact_path"] is None

    repository.ingest(run_events()[4:])
    trace = repository.get("TRC-TEST")["trace"]
    assert trace["status"] == TraceStatus.COMPLETED
    assert trace["artifact_path"] is not None
    assert Path(trace["artifact_path"]).exists(), "a finished run is written once as evidence"


def test_a_failed_run_is_recorded_as_failed(repository: MonitoredTraceRepository) -> None:
    events = run_events()[:2]
    events.append(TelemetryEvent.model_validate(
        event(2, "ERROR", status="ERROR", error="Gemini request failed after 3 attempts")
    ))
    events.append(TelemetryEvent.model_validate(
        event(3, "RUN_COMPLETED", status="ERROR", duration_ms=900)
    ))
    repository.ingest(events)

    assert repository.get("TRC-TEST")["trace"]["status"] == TraceStatus.FAILED


def test_an_unknown_trace_raises(repository: MonitoredTraceRepository) -> None:
    with pytest.raises(MonitoredTraceNotFoundError):
        repository.get("TRC-NOPE")


# -------------------------------------------------------------------- schema


def test_privileged_fields_are_refused() -> None:
    """Monitoring observes an application; it is never handed the answer."""
    for payload in (
        {"metadata": {"true_cause": "s0003"}},
        {"metadata": {"nested": {"ground_truth": "wrong_amount"}}},
        {"tool_result": {"injected_fault": "stale_price"}},
        {"metadata": {"expected_failure": True}},
    ):
        with pytest.raises(ValidationError):
            TelemetryEvent.model_validate(event(0, "TOOL_RESULT", **payload))


def test_malformed_events_are_refused() -> None:
    with pytest.raises(ValidationError):
        TelemetryEvent.model_validate(event(0, "NOT_A_REAL_EVENT_TYPE"))
    with pytest.raises(ValidationError):
        TelemetryEvent.model_validate(event(-1, "USER_MESSAGE"))
    with pytest.raises(ValidationError):
        bad = event(0, "USER_MESSAGE")
        del bad["trace_id"]
        TelemetryEvent.model_validate(bad)
    with pytest.raises(ValidationError):
        TelemetryEvent.model_validate({**event(0, "USER_MESSAGE"), "unexpected_field": "x"})


# ----------------------------------------------------------------------- API


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """A client whose ingestion writes to a temp database, never the real one.

    `get_settings` builds fresh settings per call, so pointing the environment at
    a temp path is enough — the route picks it up on its next request.
    """
    monkeypatch.setenv("AFTERMATH_DB_URL", f"sqlite:///{tmp_path / 'api.db'}")
    monkeypatch.setenv("AFTERMATH_ARTIFACT_DIR", str(tmp_path / "artifacts"))
    return TestClient(create_app())


def test_the_endpoint_accepts_a_real_batch(client: TestClient) -> None:
    batch = {"application_id": APP, "events": [e.model_dump(mode="json") for e in run_events()]}
    response = client.post("/api/telemetry/events", json=batch)

    assert response.status_code == 202
    assert response.json()["accepted"] == 8

    listing = client.get("/api/telemetry/traces").json()
    assert listing["count"] == 1
    assert listing["traces"][0]["trace_id"] == "TRC-TEST"

    detail = client.get("/api/telemetry/traces/TRC-TEST").json()
    assert [e["event_type"] for e in detail["events"]][:2] == ["RUN_STARTED", "USER_MESSAGE"]


def test_the_endpoint_rejects_malformed_telemetry(client: TestClient) -> None:
    assert client.post("/api/telemetry/events", json={"events": []}).status_code == 422
    assert client.post(
        "/api/telemetry/events",
        json={"application_id": APP, "events": [event(0, "NONSENSE")]},
    ).status_code == 422
    assert client.post(
        "/api/telemetry/events",
        json={"application_id": APP, "events": [event(0, "TOOL_RESULT", metadata={"true_cause": "s1"})]},
    ).status_code == 422


def test_a_batch_may_not_claim_another_application(client: TestClient) -> None:
    response = client.post(
        "/api/telemetry/events",
        json={"application_id": "someone-else", "events": [event(0, "USER_MESSAGE")]},
    )
    assert response.status_code == 422


def test_an_unknown_trace_is_a_404(client: TestClient) -> None:
    assert client.get("/api/telemetry/traces/TRC-MISSING").status_code == 404
