"""Persistence for monitored traces.

Follows the same pattern as `TraceRepository`: SQLite holds the index and the
ordered events while a run is in progress; once the run completes the whole
thing is written once as an immutable JSONL artifact, matching AFTERMATH's rule
that evidence is written once and never edited.

Ingestion is idempotent. A monitored application that retries a batch — or an
SDK that flushes the same event twice — must not corrupt a trace, so events are
keyed on `(trace_id, sequence_number)` and a repeat is ignored rather than
appended.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Any

from aftermath.monitoring.events import EventStatus, EventType, TelemetryEvent, TraceStatus
from aftermath.persistence.artifacts import ArtifactStore

ARTIFACT_KIND = "monitored_traces"


class MonitoredTraceNotFoundError(KeyError):
    """No monitored trace with the requested id."""


class MonitoredTraceRepository:
    """Stores telemetry events and the traces they belong to."""

    def __init__(self, connection: sqlite3.Connection, artifacts: ArtifactStore | None = None) -> None:
        self._connection = connection
        self._artifacts = artifacts

    # ---------------------------------------------------------------- ingest

    def ingest(self, events: list[TelemetryEvent]) -> dict[str, Any]:
        """Store a batch of events.

        Returns a summary naming the traces touched and how many events were
        newly stored, so a caller can tell a successful write from a duplicate.
        """
        accepted = 0
        duplicates = 0
        touched: set[str] = set()

        for event in sorted(events, key=lambda item: (item.trace_id, item.sequence_number)):
            self._ensure_trace(event)
            stored = self._insert_event(event)
            accepted += int(stored)
            duplicates += int(not stored)
            touched.add(event.trace_id)
            self._apply_lifecycle(event)

        self._connection.commit()

        for trace_id in touched:
            self._maybe_write_artifact(trace_id)

        return {
            "accepted": accepted,
            "duplicates": duplicates,
            "traces": sorted(touched),
        }

    def _ensure_trace(self, event: TelemetryEvent) -> None:
        """Create the trace row on first sight, whichever event arrives first."""
        now = datetime.now(UTC).isoformat()
        self._connection.execute(
            """
            INSERT INTO monitored_traces (
                trace_id, application_id, session_id, support_case_id,
                status, event_count, started_at, updated_at
            ) VALUES (?,?,?,?,?,0,?,?)
            ON CONFLICT(trace_id) DO UPDATE SET
                updated_at = excluded.updated_at,
                session_id = COALESCE(monitored_traces.session_id, excluded.session_id),
                support_case_id = COALESCE(
                    monitored_traces.support_case_id, excluded.support_case_id
                )
            """,
            (
                event.trace_id,
                event.application_id,
                event.session_id,
                event.support_case_id,
                TraceStatus.OPEN.value,
                event.timestamp.isoformat(),
                now,
            ),
        )

    def _insert_event(self, event: TelemetryEvent) -> bool:
        """Insert one event. Returns False when it was already stored."""
        payload = event.model_dump(mode="json")
        try:
            self._connection.execute(
                """
                INSERT INTO monitored_events (
                    event_id, trace_id, sequence_number, event_type, status,
                    ts, tool_name, model_name, duration_ms, payload
                ) VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    event.event_id,
                    event.trace_id,
                    event.sequence_number,
                    event.event_type.value,
                    event.status.value,
                    event.timestamp.isoformat(),
                    event.tool_name,
                    event.model_name,
                    event.duration_ms,
                    json.dumps(payload, ensure_ascii=False),
                ),
            )
        except sqlite3.IntegrityError:
            # Same event id, or same (trace, sequence): a retry, not a new step.
            return False

        self._connection.execute(
            "UPDATE monitored_traces SET event_count = event_count + 1, updated_at = ? "
            "WHERE trace_id = ?",
            (datetime.now(UTC).isoformat(), event.trace_id),
        )
        return True

    def _apply_lifecycle(self, event: TelemetryEvent) -> None:
        """Move the trace's status when a lifecycle event arrives."""
        if event.event_type is EventType.RUN_COMPLETED:
            status = (
                TraceStatus.FAILED if event.status is EventStatus.ERROR else TraceStatus.COMPLETED
            )
            self._connection.execute(
                "UPDATE monitored_traces SET status = ?, completed_at = ?, duration_ms = ? "
                "WHERE trace_id = ?",
                (status.value, event.timestamp.isoformat(), event.duration_ms, event.trace_id),
            )
        elif event.event_type is EventType.RUN_STARTED:
            self._connection.execute(
                "UPDATE monitored_traces SET started_at = ? WHERE trace_id = ?",
                (event.timestamp.isoformat(), event.trace_id),
            )

    def _maybe_write_artifact(self, trace_id: str) -> None:
        """Write the immutable artifact once the run is finished."""
        if self._artifacts is None:
            return
        row = self._connection.execute(
            "SELECT status, artifact_path FROM monitored_traces WHERE trace_id = ?", (trace_id,)
        ).fetchone()
        if row is None or row["artifact_path"] is not None:
            return
        if row["status"] not in (TraceStatus.COMPLETED.value, TraceStatus.FAILED.value):
            return

        trace = self.get(trace_id)
        lines = [json.dumps(trace["trace"], ensure_ascii=False)]
        lines.extend(json.dumps(event, ensure_ascii=False) for event in trace["events"])
        path = self._artifacts.write_text(ARTIFACT_KIND, f"{trace_id}.jsonl", "\n".join(lines) + "\n")
        self._connection.execute(
            "UPDATE monitored_traces SET artifact_path = ? WHERE trace_id = ?", (str(path), trace_id)
        )
        self._connection.commit()

    # ------------------------------------------------------------------ read

    def list_traces(self, limit: int = 50, application_id: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM monitored_traces"
        params: list[Any] = []
        if application_id:
            sql += " WHERE application_id = ?"
            params.append(application_id)
        sql += " ORDER BY started_at DESC, rowid DESC LIMIT ?"
        params.append(limit)
        rows = self._connection.execute(sql, params).fetchall()
        return [self._trace_row(row) for row in rows]

    def get(self, trace_id: str) -> dict[str, Any]:
        """A trace with its ordered events.

        Raises:
            MonitoredTraceNotFoundError: if the id is unknown.
        """
        row = self._connection.execute(
            "SELECT * FROM monitored_traces WHERE trace_id = ?", (trace_id,)
        ).fetchone()
        if row is None:
            raise MonitoredTraceNotFoundError(trace_id)

        events = self._connection.execute(
            "SELECT payload FROM monitored_events WHERE trace_id = ? "
            "ORDER BY sequence_number ASC",
            (trace_id,),
        ).fetchall()
        return {
            "trace": self._trace_row(row),
            "events": [json.loads(event["payload"]) for event in events],
        }

    def application_summaries(self) -> list[dict[str, Any]]:
        """One row per monitored application, counted from stored telemetry.

        "Today" is UTC midnight onwards, matching the timestamps the SDK sends.
        An application that has never reported does not appear: AFTERMATH lists
        what it has actually observed, not what it hopes to observe.
        """
        midnight = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        rows = self._connection.execute(
            """
            SELECT application_id,
                   COUNT(*) AS trace_count,
                   SUM(CASE WHEN started_at >= ? THEN 1 ELSE 0 END) AS traces_today,
                   SUM(CASE WHEN status = 'OPEN' THEN 1 ELSE 0 END) AS open_traces,
                   SUM(CASE WHEN status = 'FAILED' THEN 1 ELSE 0 END) AS failed_traces,
                   MAX(updated_at) AS last_event_at
            FROM monitored_traces
            GROUP BY application_id
            ORDER BY last_event_at DESC
            """,
            (midnight.isoformat(),),
        ).fetchall()

        summaries: list[dict[str, Any]] = []
        for row in rows:
            latest = self._connection.execute(
                "SELECT trace_id, status, event_count, started_at, duration_ms, support_case_id "
                "FROM monitored_traces WHERE application_id = ? "
                "ORDER BY started_at DESC, rowid DESC LIMIT 1",
                (row["application_id"],),
            ).fetchone()
            summaries.append(
                {
                    "application_id": row["application_id"],
                    "trace_count": row["trace_count"],
                    "traces_today": row["traces_today"] or 0,
                    "open_traces": row["open_traces"] or 0,
                    "failed_traces": row["failed_traces"] or 0,
                    "last_event_at": row["last_event_at"],
                    "latest_trace": dict(latest) if latest else None,
                }
            )
        return summaries

    @staticmethod
    def _trace_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "trace_id": row["trace_id"],
            "application_id": row["application_id"],
            "session_id": row["session_id"],
            "support_case_id": row["support_case_id"],
            "status": row["status"],
            "event_count": row["event_count"],
            "started_at": row["started_at"],
            "updated_at": row["updated_at"],
            "completed_at": row["completed_at"],
            "duration_ms": row["duration_ms"],
            "artifact_path": row["artifact_path"],
        }
