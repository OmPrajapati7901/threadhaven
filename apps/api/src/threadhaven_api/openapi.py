"""Deterministic OpenAPI export: `python -m threadhaven_api.openapi > schemas/openapi.json`."""

import json
import sys
from typing import Any

from threadhaven_api.main import create_app


def export_openapi() -> dict[str, Any]:
    """Return the OpenAPI document of a freshly built app."""
    return create_app().openapi()


if __name__ == "__main__":
    sys.stdout.write(json.dumps(export_openapi(), indent=2, sort_keys=True) + "\n")
