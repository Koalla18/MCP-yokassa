"""Typed command and query DTOs for Application Use Cases (framework-agnostic)."""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class ApproveActionCommand:
    profile: str
    case_id: str
    revision: int
    amount_minor: int
    currency: str
    principal: str


@dataclass(frozen=True)
class RejectActionCommand:
    profile: str
    action_id: str
    principal: str


@dataclass(frozen=True)
class ExecuteActionCommand:
    profile: str
    action_id: str
    principal: str


@dataclass(frozen=True)
class UpdatePolicyCommand:
    profile: str
    mode: str
    limit_minor: int
    expected_version: int | None = None


@dataclass(frozen=True)
class ImportObligationRow:
    entity_id: str
    title: str
    stage: str
    amount_minor: int
    currency: str
    due_at: datetime
    earliest_payment_at: datetime | None
    revision: int


@dataclass(frozen=True)
class ImportBusinessDataCommand:
    profile: str
    rows: tuple[ImportObligationRow, ...]
    principal: str


@dataclass(frozen=True)
class CreateProfileCommand:
    current_profile: str
    profile_id: str
    display_name: str
    business_type: str


@dataclass(frozen=True)
class ScanResult:
    profile: str
    obligations_checked: int
    cases_found: int
