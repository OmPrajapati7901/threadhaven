"""Locked tests for P0-15: the run event union is published in the OpenAPI document."""

import json
from typing import Any

import pytest

from threadhaven_api.openapi import export_openapi

EVENT_MODELS = [
    "RunStateChanged",
    "MessageDelta",
    "MessageCompleted",
    "ToolStarted",
    "ToolCompleted",
    "UsageUpdated",
    "ErrorEvent",
    "RunCompleted",
    "StepDiscarded",
]


@pytest.fixture(scope="module")
def spec() -> dict[str, Any]:
    return export_openapi()


def test_components_contain_the_run_event_union(spec: dict[str, Any]) -> None:
    assert "RunEvent" in spec["components"]["schemas"]


@pytest.mark.parametrize("model", EVENT_MODELS)
def test_components_contain_every_event_model(spec: dict[str, Any], model: str) -> None:
    assert model in spec["components"]["schemas"]


def test_the_stream_route_200_response_references_run_event(spec: dict[str, Any]) -> None:
    response = spec["paths"]["/api/v1/runs/{run_id}/events"]["get"]["responses"]["200"]

    schema = response["content"]["text/event-stream"]["schema"]

    assert schema == {"$ref": "#/components/schemas/RunEvent"}


def test_the_export_with_events_is_still_byte_stable() -> None:
    first = json.dumps(export_openapi(), indent=2, sort_keys=True)
    second = json.dumps(export_openapi(), indent=2, sort_keys=True)

    assert first == second
