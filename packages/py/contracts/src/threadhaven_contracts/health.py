"""Health check contract."""

from typing import Literal

from threadhaven_contracts.common import Contract


class HealthResponse(Contract):
    status: Literal["ok"]
    version: str
