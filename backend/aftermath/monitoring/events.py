"""The telemetry event schema, as received from a monitored application.

This mirrors the SDK's contract on the wire. Two properties matter more than
convenience:

* **Nothing privileged.** A monitoring product observes an application from the
  outside; it is never handed the answer. Fields naming a true cause, an
  injected fault or an expected outcome are rejected outright rather than
  ignored, so the boundary is enforced now — before there is any fault injection
  to be tempted by (`CLAUDE.md` §3, D-002).
* **Ordering is the application's claim, not ours.** `sequence_number` is
  assigned by the SDK inside one run, so events survive batching and
  out-of-order delivery. We store it and order by it; we never renumber.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class EventType(StrEnum):
    RUN_STARTED = "RUN_STARTED"
    USER_MESSAGE = "USER_MESSAGE"
    MODEL_REQUEST = "MODEL_REQUEST"
    MODEL_RESPONSE = "MODEL_RESPONSE"
    TOOL_CALL = "TOOL_CALL"
    TOOL_RESULT = "TOOL_RESULT"
    AGENT_RESPONSE = "AGENT_RESPONSE"
    ERROR = "ERROR"
    RUN_COMPLETED = "RUN_COMPLETED"


class EventStatus(StrEnum):
    OK = "OK"
    ERROR = "ERROR"
    STARTED = "STARTED"


class TraceStatus(StrEnum):
    """Lifecycle of a monitored run, as observed."""

    OPEN = "OPEN"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


# Field names that would hand AFTERMATH an answer instead of an observation.
# Rejected wherever they appear, including nested inside metadata.
FORBIDDEN_KEYS = frozenset(
    {
        "true_cause",
        "true_causal_step",
        "expected_failure",
        "injected_fault",
        "injection",
        "ground_truth",
        "correct_step",
        "root_cause",
    }
)


def _contains_forbidden(value: Any, depth: int = 0) -> str | None:
    """Return the first privileged key found, if any."""
    if depth > 8:
        return None
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).lower() in FORBIDDEN_KEYS:
                return str(key)
            found = _contains_forbidden(item, depth + 1)
            if found:
                return found
    elif isinstance(value, (list, tuple)):
        for item in value:
            found = _contains_forbidden(item, depth + 1)
            if found:
                return found
    return None


class TelemetryEvent(BaseModel):
    """One observed step of a monitored agent run."""

    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(min_length=1, max_length=128)
    trace_id: str = Field(min_length=1, max_length=128)
    timestamp: datetime
    sequence_number: int = Field(ge=0)
    event_type: EventType
    application_id: str = Field(min_length=1, max_length=128)
    status: EventStatus

    session_id: str | None = Field(default=None, max_length=128)
    support_case_id: str | None = Field(default=None, max_length=128)

    model_provider: str | None = Field(default=None, max_length=64)
    model_name: str | None = Field(default=None, max_length=128)

    tool_name: str | None = Field(default=None, max_length=128)
    tool_arguments: Any = None
    tool_result: Any = None

    duration_ms: int | None = Field(default=None, ge=0)
    error: str | None = Field(default=None, max_length=4000)
    metadata: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _reject_privileged_fields(self) -> Self:
        """Refuse anything a real monitoring product could not have observed."""
        for section in (self.metadata, self.tool_arguments, self.tool_result):
            found = _contains_forbidden(section)
            if found:
                raise ValueError(
                    f"telemetry may not carry {found!r}: monitoring observes an "
                    "application, it is never told the answer"
                )
        return self


class TelemetryBatch(BaseModel):
    """A batch of events from one application."""

    model_config = ConfigDict(extra="forbid")

    application_id: str = Field(min_length=1, max_length=128)
    events: list[TelemetryEvent] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def _events_belong_to_this_application(self) -> Self:
        for event in self.events:
            if event.application_id != self.application_id:
                raise ValueError(
                    f"event {event.event_id!r} declares application "
                    f"{event.application_id!r} but the batch declares "
                    f"{self.application_id!r}"
                )
        return self
