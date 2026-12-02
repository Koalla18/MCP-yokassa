"""Exact integer minor-unit monetary value objects. No floating-point arithmetic."""

from dataclasses import dataclass
import re
from typing import Annotated

from pydantic import Field, StrictInt

MAX_SAFE_MINOR = 9_007_199_254_740_991
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")

Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
Minor = Annotated[StrictInt, Field(ge=0, le=MAX_SAFE_MINOR)]


@dataclass(frozen=True, slots=True)
class Money:
    """Immutable monetary amount in exact integer minor units with strict currency safety."""

    amount_minor: int
    currency: str

    def __post_init__(self) -> None:
        if type(self.amount_minor) is not int or not 0 <= self.amount_minor <= MAX_SAFE_MINOR:
            raise ValueError("amount_minor must be a non-negative representable integer")
        if not isinstance(self.currency, str) or not CURRENCY_RE.fullmatch(self.currency):
            raise ValueError("currency must be an uppercase 3-letter ISO code")

    def _check_currency(self, other: "Money") -> None:
        if not isinstance(other, Money):
            raise TypeError("Money can only be combined with Money")
        if self.currency != other.currency:
            raise ValueError(f"cannot combine different currencies: {self.currency} vs {other.currency}")

    def __add__(self, other: "Money") -> "Money":
        self._check_currency(other)
        return Money(self.amount_minor + other.amount_minor, self.currency)

    def __sub__(self, other: "Money") -> "Money":
        self._check_currency(other)
        if other.amount_minor > self.amount_minor:
            raise ValueError("Money subtraction cannot produce a negative amount")
        return Money(self.amount_minor - other.amount_minor, self.currency)

    def __lt__(self, other: "Money") -> bool:
        self._check_currency(other)
        return self.amount_minor < other.amount_minor

    def __le__(self, other: "Money") -> bool:
        self._check_currency(other)
        return self.amount_minor <= other.amount_minor

    def __gt__(self, other: "Money") -> bool:
        self._check_currency(other)
        return self.amount_minor > other.amount_minor

    def __ge__(self, other: "Money") -> bool:
        self._check_currency(other)
        return self.amount_minor >= other.amount_minor

    @classmethod
    def zero(cls, currency: str) -> "Money":
        return cls(0, currency)


@dataclass(frozen=True, slots=True)
class FinancialBalance:
    """Derived obligation balance preventing negative residuals and separating overpayment."""

    due: Money
    paid: Money

    def __post_init__(self) -> None:
        if self.due.currency != self.paid.currency:
            raise ValueError(f"balance currency mismatch: {self.due.currency} vs {self.paid.currency}")

    @property
    def currency(self) -> str:
        return self.due.currency

    @property
    def outstanding(self) -> Money:
        return Money(max(0, self.due.amount_minor - self.paid.amount_minor), self.currency)

    @property
    def overpaid(self) -> Money:
        return Money(max(0, self.paid.amount_minor - self.due.amount_minor), self.currency)

    @property
    def is_settled(self) -> bool:
        return self.paid.amount_minor == self.due.amount_minor

    @property
    def is_overpaid(self) -> bool:
        return self.paid.amount_minor > self.due.amount_minor
