"""Per-run limits and connection provenance; USD enforcement is reserved for M1."""

from decimal import Decimal
from typing import Literal

from pydantic import Field

from threadhaven_contracts.common import Contract

type ConnectionLabel = Literal["local", "plan", "free-tier", "paid-api"]
type BudgetLimit = Literal["tokens", "steps", "wall_seconds", "cost_usd"]


class RunBudget(Contract):
    max_total_tokens: int = Field(default=60_000, ge=1_000)
    max_steps: int = Field(default=12, ge=1)
    max_wall_seconds: int = Field(default=600, ge=10)
    max_cost_usd: Decimal | None = None
