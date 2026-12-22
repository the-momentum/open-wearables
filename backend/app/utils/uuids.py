from uuid import UUID


def as_uuid(value: str | None) -> UUID | None:
    """The value as a UUID, or None when it is not one."""
    try:
        return UUID(value) if value else None
    except ValueError:
        return None
