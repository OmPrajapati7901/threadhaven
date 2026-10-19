"""Deterministic OpenAPI export: `python -m threadhaven_api.openapi > schemas/openapi.json`."""

import json
import sys
from typing import Any

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi
from pydantic import TypeAdapter

from threadhaven_contracts.events import RunEvent

REF_TEMPLATE = "#/components/schemas/{model}"


def custom_openapi(app: FastAPI) -> dict[str, Any]:
    """The app's OpenAPI document plus the run event union and its models, cached on the app."""
    if app.openapi_schema is not None:
        return app.openapi_schema
    schema = get_openapi(
        title=app.title,
        version=app.version,
        openapi_version=app.openapi_version,
        description=app.description,
        routes=app.routes,
    )
    event_schema = TypeAdapter(RunEvent).json_schema(ref_template=REF_TEMPLATE)
    definitions: dict[str, Any] = event_schema.pop("$defs", {})
    components = schema.setdefault("components", {}).setdefault("schemas", {})
    components.update(definitions)
    components["RunEvent"] = event_schema
    app.openapi_schema = schema
    return schema


def export_openapi() -> dict[str, Any]:
    """Return the OpenAPI document of a freshly built app."""
    # Imported here because main.py imports this module for custom_openapi.
    from threadhaven_api.main import create_app

    return create_app().openapi()


if __name__ == "__main__":
    sys.stdout.write(json.dumps(export_openapi(), indent=2, sort_keys=True) + "\n")
