"""Strict HTTP request validation schemas for the operator API."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,60}$")]
MinorAmount = Annotated[int, Field(strict=True, ge=1, le=10**12)]
Revision = Annotated[int, Field(strict=True, ge=1, le=10**8)]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Approval(Body):
    revision: Revision
    amount_minor: MinorAmount
    currency: Literal["RUB"]


class PolicyPreview(Body):
    mode: Literal["assisted", "shadow", "monitor"]
    limit_minor: MinorAmount


class PolicyChange(PolicyPreview):
    expected_version: Annotated[int, Field(strict=True, ge=1)] | None = None


class ImportRow(Body):
    entity_id: Identifier
    title: Annotated[str, Field(min_length=1, max_length=120)]
    stage: Identifier
    amount_minor: MinorAmount
    currency: Literal["RUB"]
    due_at: datetime
    earliest_payment_at: datetime | None = None
    revision: Revision

    @field_validator("due_at", "earliest_payment_at")
    @classmethod
    def timezone_required(cls, dt: datetime | None) -> datetime | None:
        if dt is not None and dt.tzinfo is None:
            raise ValueError("Нужен часовой пояс")
        return dt


class BusinessImport(Body):
    rows: Annotated[list[ImportRow], Field(min_length=1, max_length=200)]

    @model_validator(mode="after")
    def distinct_stages(self) -> "BusinessImport":
        if len({(r.entity_id, r.stage) for r in self.rows}) != len(self.rows):
            raise ValueError("Этап обязательства повторяется внутри импорта")
        return self


class NewProfile(Body):
    id: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{2,31}$")]
    name: Annotated[str, Field(min_length=2, max_length=60)]
    business_type: Literal["studio", "workshop"]
