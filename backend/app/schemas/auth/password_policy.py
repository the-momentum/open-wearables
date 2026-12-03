from pydantic import BaseModel, Field


class PasswordPolicy(BaseModel):
    """What a new developer password must meet, so a client can check it before sending it."""

    min_length: int = Field(description="Fewest characters a developer password may have (MIN_PASSWORD_LENGTH)")
