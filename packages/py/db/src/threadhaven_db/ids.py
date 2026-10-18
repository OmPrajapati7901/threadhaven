"""Primary key generation."""

import uuid


def new_id() -> uuid.UUID:
    """Time-sortable UUIDv7 (stdlib uuid.uuid7 on 3.14, else the uuid6 package; see ADR-0003)."""
    return uuid.uuid7()
