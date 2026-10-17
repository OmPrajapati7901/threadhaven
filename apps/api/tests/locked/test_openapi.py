"""Locked tests for P0-03: the OpenAPI export documents the health route and is byte-stable."""

import json
import subprocess
import sys
from typing import Any

import pytest

from threadhaven_api.openapi import export_openapi


@pytest.fixture(scope="module")
def spec() -> dict[str, Any]:
    return export_openapi()


def test_the_health_path_exists(spec: dict[str, Any]) -> None:
    assert "/api/v1/health" in spec["paths"]


def test_the_health_operation_id_is_get_health(spec: dict[str, Any]) -> None:
    assert spec["paths"]["/api/v1/health"]["get"]["operationId"] == "getHealth"


def test_the_health_response_schema_is_published(spec: dict[str, Any]) -> None:
    assert "HealthResponse" in spec["components"]["schemas"]
    response = spec["paths"]["/api/v1/health"]["get"]["responses"]["200"]
    schema = response["content"]["application/json"]["schema"]
    assert schema == {"$ref": "#/components/schemas/HealthResponse"}


def test_two_exports_serialise_to_identical_bytes() -> None:
    first = json.dumps(export_openapi(), indent=2, sort_keys=True)
    second = json.dumps(export_openapi(), indent=2, sort_keys=True)

    assert first == second


def test_the_export_command_prints_the_sorted_document() -> None:
    runs = [
        subprocess.run(
            [sys.executable, "-m", "threadhaven_api.openapi"],
            capture_output=True,
            check=True,
            text=True,
        ).stdout
        for _ in range(2)
    ]

    assert runs[0] == runs[1]
    assert runs[0] == json.dumps(export_openapi(), indent=2, sort_keys=True) + "\n"
