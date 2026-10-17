"""Locked tests for P0-03: public contracts reject unknown fields and are immutable."""

import pytest
from pydantic import ValidationError

from threadhaven_contracts import Contract, HealthResponse


def test_health_response_is_a_contract() -> None:
    assert issubclass(HealthResponse, Contract)


def test_health_response_rejects_an_unknown_field() -> None:
    with pytest.raises(ValidationError):
        HealthResponse.model_validate({"status": "ok", "version": "1.0.0", "extra": True})


def test_health_response_rejects_a_status_other_than_ok() -> None:
    with pytest.raises(ValidationError):
        HealthResponse.model_validate({"status": "down", "version": "1.0.0"})


def test_health_response_cannot_be_mutated() -> None:
    response = HealthResponse(status="ok", version="1.0.0")

    with pytest.raises(ValidationError):
        response.version = "2.0.0"  # pyright: ignore[reportAttributeAccessIssue]
