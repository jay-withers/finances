"""The document: everything the household tracks, in one JSON object.

A pot owns a ledger and its balance is derived, so nothing can disagree about
one. Every amount is integer pence. Ids are random, so two tabs can't pick the
same next one.
"""

from __future__ import annotations

import json
import secrets
from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, Field, field_validator

EntryKind = Literal["payday", "deposit", "spend", "opening", "adjustment"]

# What a pot's top-up is for, in insights.
Purpose = Literal["bills", "savings", "spends", "debt"]
PURPOSES: tuple[Purpose, ...] = ("bills", "savings", "spends", "debt")

# What a money-out line is spent on, in budget order. Separate from `Purpose`:
# a mortgage is housing and a debt.
Category = Literal[
    "housing",
    "utilities",
    "insurance",
    "transport",
    "phone_internet",
    "subscriptions",
    "groceries",
    "health",
    "children",
    "pets",
    "debt",
    "savings",
    "other",
]
CATEGORY_LABELS: dict[Category, str] = {
    "housing": "Housing",
    "utilities": "Utilities",
    "insurance": "Insurance",
    "transport": "Transport",
    "phone_internet": "Phone & internet",
    "subscriptions": "Subscriptions & TV",
    "groceries": "Groceries",
    "health": "Health & fitness",
    "children": "Children",
    "pets": "Pets",
    "debt": "Debt & credit",
    "savings": "Savings & overpayments",
    "other": "Other",
}
CATEGORIES: tuple[Category, ...] = tuple(CATEGORY_LABELS)

# Words that suggest a category, checked in order; a chosen category always wins.
_CATEGORY_WORDS: tuple[tuple[Category, frozenset[str]], ...] = (
    ("insurance", frozenset({"insurance", "ins", "assurance"})),
    ("savings", frozenset({"savings", "saving", "overpay", "overpayment", "isa", "pension"})),
    ("debt", frozenset({"cc", "credit", "loan", "finance", "klarna", "debt"})),
    (
        "housing",
        frozenset({"mortgage", "rent", "council", "boiler", "ground", "maintenance"}),
    ),
    ("utilities", frozenset({"gas", "electric", "electricity", "energy", "water", "waste"})),
    (
        "phone_internet",
        frozenset({"phone", "sim", "mobile", "broadband", "internet", "fibre", "wifi"}),
    ),
    (
        "subscriptions",
        frozenset(
            {
                "sky",
                "netflix",
                "disney",
                "spotify",
                "prime",
                "tv",
                "licence",
                "playstation",
                "xbox",
                "storage",
                "subscription",
                "streaming",
                "claude",
                "chatgpt",
                "lottery",
                "icloud",
                "youtube",
            }
        ),
    ),
    (
        "transport",
        frozenset({"car", "train", "travel", "fuel", "petrol", "parking", "bus"}),
    ),
    ("groceries", frozenset({"groceries", "grocery", "shopping", "supermarket"})),
    ("health", frozenset({"gym", "meds", "medicine", "dentist", "dental", "prescription"})),
    ("children", frozenset({"pocket", "kids", "nursery", "school", "childcare"})),
    ("pets", frozenset({"pet", "pets", "vet", "dog", "cat", "tails"})),
)


def suggest_category(name: str) -> Category | None:
    """The category a line's name suggests, or None when nothing matches."""
    # An apostrophe joins rather than splits, so "Kid's" reads as "kids".
    cleaned = name.lower().replace("'", "").replace("\u2019", "")
    words = set("".join(c if c.isalnum() else " " for c in cleaned).split())
    for category, cues in _CATEGORY_WORDS:
        if words & cues:
            return category
    return None


# None rather than 0, so a genuine £0 transfer stays possible.
REMAINDER = None


# A switch stored as None when off, never False: an older release's round trip may
# drop an empty value, but not a `false`.
OnlyTrue = Annotated[Literal[True] | None, BeforeValidator(lambda v: None if v is False else v)]


def new_id() -> str:
    """A short, collision-proof id. 8 hex characters is 4 bytes of entropy."""
    return secrets.token_hex(4)


class Line(BaseModel):
    """One recurring money-in or money-out commitment; inactive rather than deleted."""

    id: str = Field(default_factory=new_id)
    name: str
    amount_pence: int = 0
    active: bool = True
    note: str = ""
    # The pre-category purpose, still written in step with `group` so a rollback
    # reads a debt as a debt.
    category: Purpose | None = None
    debt: bool = False
    # Money in only: True when it doesn't fund the payday transfers. "On" is
    # None, never False, so an older release can drop it on a round trip. Read
    # `funds_payday`, write `set_funds_payday`.
    skips_payday: Literal[True] | None = None

    @field_validator("skips_payday", "paid_off", mode="before")
    @classmethod
    def _on_is_none(cls, value: object) -> object:
        return None if value is False else value

    @property
    def funds_payday(self) -> bool:
        return not self.skips_payday

    def set_funds_payday(self, on: bool) -> None:
        self.skips_payday = None if on else True

    @property
    def purpose(self) -> Purpose:
        if self.category is not None:
            return self.category
        return "debt" if self.debt else "bills"

    # The category (`category` already holds the purpose). None means guessed from the name.
    group: Category | None = None
    # Debt only. None when unset, so an older release can drop them.
    owed_pence: int | None = None
    ends_on: date | None = None
    # The debt pot saving to clear it.
    pot_id: str | None = None
    paid_off: Literal[True] | None = None
    # What was typed as left to pay, and when, overriding what Debt works out.
    left_pence: int | None = None
    left_on: date | None = None

    def set_group(self, group: Category | None) -> None:
        """Choose a category, or None to go back to the guess, keeping a
        pre-category purpose for the guess to fall back on."""
        if group is None:
            if self.group is not None:
                self.category, self.debt = None, False
        else:
            self.category = (
                "debt" if group == "debt" else "savings" if group == "savings" else "bills"
            )
            self.debt = group == "debt"
        self.group = group

    @property
    def guessed_category(self) -> Category:
        """What `spent_on` is while nothing is chosen: the name's suggestion, else the purpose."""
        guess = suggest_category(self.name)
        if guess is not None:
            return guess
        if self.purpose in ("debt", "savings"):
            return "debt" if self.purpose == "debt" else "savings"
        return "other"

    @property
    def spent_on(self) -> Category:
        return self.group if self.group is not None else self.guessed_category


class Transfer(BaseModel):
    """One step of the payday transfer routine; `amount_pence = None` is the remainder."""

    id: str = Field(default_factory=new_id)
    label: str
    amount_pence: int | None = None
    note: str = ""
    # Tracks the pots' total instead of a figure someone must remember to retype.
    tracks_pots: bool = False


class Pot(BaseModel):
    """A savings pot, topped up monthly and spent down as needed."""

    id: str = Field(default_factory=new_id)
    name: str
    monthly_pence: int = 0
    # The general savings pot has no monthly contribution.
    counts_toward_payday: bool = True
    archived: bool = False
    # What the top-up is for. None on an older pot: the two flags decide, and
    # are still written in step for a rollback.
    category: Purpose | None = None
    debt: bool = False
    bills: bool = False
    # Debt only, and not used while a line is linked to the pot.
    owed_pence: int | None = None
    ends_on: date | None = None
    paid_off: Literal[True] | None = None

    @field_validator("paid_off", mode="before")
    @classmethod
    def _off_is_none(cls, value: object) -> object:
        return None if value is False else value

    @property
    def purpose(self) -> Purpose:
        if self.category is not None:
            return self.category
        if self.debt:
            return "debt"
        return "bills" if self.bills else "savings"

    def set_purpose(self, purpose: Purpose) -> None:
        self.category = purpose
        self.debt = purpose == "debt"
        self.bills = purpose == "bills"


class PotEntry(BaseModel):
    """One movement in or out of a pot. Signed: spends are negative."""

    id: str = Field(default_factory=new_id)
    pot_id: str
    on: date
    amount_pence: int
    kind: EntryKind = "deposit"
    note: str = ""
    # Shared by a transfer's two sides, which are adjustments so that neither
    # reads as spending or saving, and an older release can still load them.
    transfer_id: str | None = None


class PaydayRun(BaseModel):
    """A record that payday was processed for a given month."""

    id: str = Field(default_factory=new_id)
    month: str  # YYYY-MM
    run_on: date
    entry_ids: list[str] = Field(default_factory=list)


class Renewal(BaseModel):
    """Something with an expiry date worth being reminded about; `rolling` never is."""

    id: str = Field(default_factory=new_id)
    kind: str
    company: str = ""
    expires_on: date | None = None
    rolling: bool = False
    # None means "use settings().default_notice_days".
    notice_days: int | None = None
    comment: str = ""
    # The money-out line that pays for it. Ignored once that line is gone.
    line_id: str | None = None
    archived: OnlyTrue = None


class WealthAccount(BaseModel):
    """A pension or investment, valued periodically rather than continuously."""

    id: str = Field(default_factory=new_id)
    company: str
    notes: str = ""
    # Puts the one still growing by contribution first.
    still_contributing: bool = False
    # Defined-contribution only: `calc` estimates its value at this year.
    target_retirement_year: int | None = None
    # A ratio (0.05 is 5%), compounded instead of the observed rate, which new
    # contributions inflate.
    assumed_growth_rate: float | None = None
    # False for the Army and State pensions, which still take valuations.
    editable: bool = True
    archived: OnlyTrue = None


class WealthSnapshot(BaseModel):
    """One valuation of one account, on one date; kept as a list for the trend."""

    id: str = Field(default_factory=new_id)
    account_id: str
    as_of: date
    current_pence: int | None = None
    yearly_projection_pence: int | None = None
    # A ratio, not a percentage: 0.2903 is 29.03%. See `calc.annualised_growth`.
    year_growth: float | None = None


class Document(BaseModel):
    """Everything, as held in the bucket."""

    schema_version: int = 1

    income: list[Line] = Field(default_factory=list)
    outgoings: list[Line] = Field(default_factory=list)
    transfers: list[Transfer] = Field(default_factory=list)

    pots: list[Pot] = Field(default_factory=list)
    pot_entries: list[PotEntry] = Field(default_factory=list)
    payday_runs: list[PaydayRun] = Field(default_factory=list)

    renewals: list[Renewal] = Field(default_factory=list)

    wealth_accounts: list[WealthAccount] = Field(default_factory=list)
    wealth_snapshots: list[WealthSnapshot] = Field(default_factory=list)

    # --- lookups --------------------------------------------------------------

    def pot(self, pot_id: str) -> Pot | None:
        return next((p for p in self.pots if p.id == pot_id), None)

    def entries_for(self, pot_id: str) -> list[PotEntry]:
        """A pot's ledger, newest first — the order it is read in."""
        entries = [e for e in self.pot_entries if e.pot_id == pot_id]
        return sorted(entries, key=lambda e: (e.on, e.id), reverse=True)

    def account(self, account_id: str) -> WealthAccount | None:
        return next((a for a in self.wealth_accounts if a.id == account_id), None)

    def snapshots_for(self, account_id: str) -> list[WealthSnapshot]:
        """An account's valuations, newest first; of two on one day, the later-recorded."""
        snapshots = [s for s in self.wealth_snapshots if s.account_id == account_id]
        return sorted(snapshots[::-1], key=lambda s: s.as_of, reverse=True)

    def latest_snapshot(self, account_id: str) -> WealthSnapshot | None:
        return next(iter(self.snapshots_for(account_id)), None)

    def payday_run_for(self, month: str) -> PaydayRun | None:
        """The run for a `YYYY-MM` month, if there was one."""
        return next((r for r in self.payday_runs if r.month == month), None)

    # --- serialisation --------------------------------------------------------

    def to_json(self) -> str:
        """The document as stored, indented for people and line-by-line version diffs."""
        return self.model_dump_json(indent=2)

    @classmethod
    def from_json(cls, raw: str) -> Document:
        return cls.model_validate(json.loads(raw))
