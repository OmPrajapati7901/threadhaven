"""Auth contracts: first-run setup, login and the current user."""

import uuid

from pydantic import Field

from threadhaven_contracts.common import Contract


class AuthStatus(Contract):
    setup_required: bool


class SetupRequest(Contract):
    display_name: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=12, max_length=256)


class LoginRequest(Contract):
    password: str = Field(min_length=1, max_length=256)


class Me(Contract):
    user_id: uuid.UUID
    workspace_id: uuid.UUID
    display_name: str
