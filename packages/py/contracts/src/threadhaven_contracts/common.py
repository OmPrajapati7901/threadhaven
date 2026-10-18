"""Base class shared by every public API contract."""

from pydantic import BaseModel, ConfigDict


class Contract(BaseModel):
    """Base for every public API model: unknown fields rejected, instances immutable."""

    model_config = ConfigDict(extra="forbid", frozen=True)
