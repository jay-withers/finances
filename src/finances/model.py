"""The document: everything the household tracks, in one JSON object.

Shaped around what the spreadsheet actually did, with one deliberate change.
The `Savings` sheet held a grid of month-end *balances* that were retyped each
month, so it recorded what a pot was worth and never why it moved. Here a pot
owns a ledger and its balance is derived — nothing stores a balance, so nothing
can disagree about one.

**Every amount is integer pence.** See money.py for why.

Ids are short random strings rather than sequential integers, because two
browser tabs writing concurrently would otherwise both pick the same next
integer and the ETag retry in store.py would silently merge them into one id
used twice.
"""

from __future__ import annotations

import json
import secrets
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, field_validator

EntryKind = Literal["payday", "deposit", "spend", "opening", "adjustment"]

# What a pot's top-up is for, in insights (a money-out line's category says it
# instead; `Line.category` keeps the purpose lines had before categories).
Purpose = Literal["bills", "savings", "spends", "debt"]
PURPOSES: tuple[Purpose, ...] = ("bills", "savings", "spends", "debt")

# What a money-out line is spent on: the household-budget headings it is
# grouped under on In / Out and in the digest. Separate from `Purpose`, which
# says what the money is *for* in insights (a mortgage is housing and a debt).
# The order is the one a budget usually reads in; `CATEGORY_LABELS` names them.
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

# Words in a line's name that suggest its category, checked in this order, so
# "Pet Insurance" is insurance, "Mortgage Overpay" savings and "Kids savings"
# savings. Only a fallback: a chosen category always wins.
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


# The monthly transfer whose amount is "whatever is left" rather than a figure.
# Modelled as None rather than 0 so that a genuine £0 transfer stays possible.
REMAINDER = None


def new_id() -> str:
    """A short, collision-proof id. 8 hex characters is 4 bytes of entropy."""
    return secrets.token_hex(4)


class Line(BaseModel):
    """One recurring money-in or money-out commitment.

    `active` rather than deletion, so a cancelled subscription stops counting
    toward the monthly total without erasing the fact that it existed.
    """

    id: str = Field(default_factory=new_id)
    name: str
    amount_pence: int = 0
    active: bool = True
    note: str = ""
    # What a money-out line was for, before categories: bills, savings,
    # spends or debt. No longer chosen for a line (its category says it), but
    # still read and written. Read: an old line's debt or savings purpose is
    # its fallback category (`guessed_category`). Written: `set_group` keeps it
    # and `debt` in step with the category, so a rollback to a release from
    # before `group` still reads a debt as a debt and savings as savings.
    category: Purpose | None = None
    debt: bool = False
    # A money-in line only: True when it doesn't land where the payday
    # transfers go out from, so its amount stays out of the remainder step
    # (`calc.payday_remainder`). Switched on the payday page and remembered;
    # means nothing on money out. "On" is stored as None, not False, because
    # appkit's round trip lets a release from before this field drop an empty
    # value but not a False: a rollback stays safe until a source is switched
    # off. Read `funds_payday`, write `set_funds_payday`. A stored `false`
    # reads as None for the same reason, so it is never written back.
    skips_payday: Literal[True] | None = None

    @field_validator("skips_payday", mode="before")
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

    # What a money-out line is spent on (`Category`). Named `group` because
    # `category` above already holds the purpose. None until someone picks
    # one: `spent_on` then guesses from the name, and nothing stores the guess.
    group: Category | None = None

    def set_group(self, group: Category | None) -> None:
        """Choose a category, or None to go back to the guess. A chosen one
        also writes the purpose an older release reads. Going back to the
        guess clears a purpose a choice wrote (or the guess would fall back
        on it and keep the choice), but leaves one from before categories,
        which is what the guess is meant to fall back on."""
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
        """What `spent_on` is while nothing is chosen: the name's suggestion,
        else the stored purpose where it names a category too, else other."""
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
    """One step of the payday transfer routine — the old `Monthly` sheet.

    `amount_pence = None` means "the remainder", which is how the last step
    works: everything not already moved stays where the salary landed.
    """

    id: str = Field(default_factory=new_id)
    label: str
    amount_pence: int | None = None
    note: str = ""
    # Set on the step that moves the savings total, so it tracks the pots
    # instead of being a figure someone has to remember to retype. This is the
    # drift the spreadsheet had: `Outgoings!G:H` said 897 while `Savings!B`
    # said 925.
    tracks_pots: bool = False


class Pot(BaseModel):
    """A savings pot, topped up monthly and spent down as needed."""

    id: str = Field(default_factory=new_id)
    name: str
    monthly_pence: int = 0
    # The general `Savings` pot has no monthly contribution and was excluded
    # from the spreadsheet's own 925 total, so it is excluded here too.
    counts_toward_payday: bool = True
    archived: bool = False
    # What the pot's monthly top-up is for, in insights. `bills` puts money by
    # for a known bill (a card cleared in full each month, lessons paid for
    # termly), `debt` pays a debt down, `spends` is money to spend.
    # None on a pot saved before it existed: the two flags then decide, as
    # they did (debt first, neither is savings). The flags are still written,
    # kept in step by `set_purpose`, so a rollback to a release from before
    # `category` reads bills and debt as before (and spends as savings).
    category: Purpose | None = None
    debt: bool = False
    bills: bool = False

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


class PaydayRun(BaseModel):
    """A record that payday was processed for a given month.

    Exists so the Today page can say "not yet run for September" — which the
    spreadsheet could only express as an empty column that looked identical to
    a month that genuinely had nothing in it.
    """

    id: str = Field(default_factory=new_id)
    month: str  # YYYY-MM
    run_on: date
    entry_ids: list[str] = Field(default_factory=list)


class Renewal(BaseModel):
    """Something with an expiry date worth being reminded about.

    `rolling` covers the two Lebara SIMs, which the spreadsheet gave an
    obviously-fake 2001 date because it had nowhere to say "monthly, no end
    date". A rolling renewal is never due and never nags.
    """

    id: str = Field(default_factory=new_id)
    kind: str
    company: str = ""
    expires_on: date | None = None
    rolling: bool = False
    # None means "use settings().default_notice_days". A mortgage wants longer
    # notice than a SIM.
    notice_days: int | None = None
    comment: str = ""


class WealthAccount(BaseModel):
    """A pension or investment, valued periodically rather than continuously."""

    id: str = Field(default_factory=new_id)
    company: str
    notes: str = ""
    # Most of a household's pensions are frozen former-employer pots; this is
    # what lets the wealth page put the one still growing by contribution
    # first, not just by whichever happened to be updated most recently.
    still_contributing: bool = False
    # A defined-benefit pension (Army, State) states its retirement figure
    # outright; a defined-contribution one does not, so `calc.py` estimates it
    # by compounding this account's latest valuation forward to this year —
    # see `calc.projected_retirement_value`.
    target_retirement_year: int | None = None
    # A ratio, not a percentage: 0.05 is 5%. When set, `calc.projected_retirement_value`
    # compounds this instead of the latest snapshot's own `year_growth`. The
    # observed rate is worked out from the raw change in the pot's value, which
    # for a `still_contributing` account is inflated by new money going in, not
    # just market return — this is the household's way of saying "assume X%
    # growth" instead of trusting that blend.
    assumed_growth_rate: float | None = None
    # False for the Army and State pensions: there is exactly one of each,
    # they don't move providers, and there's nothing about them a household
    # would ever rename or delete. They still take new valuations — that's
    # how their yearly projection gets updated — just not account edits.
    editable: bool = True


class WealthSnapshot(BaseModel):
    """One valuation of one account, on one date.

    A list of these rather than a single current figure per account: the whole
    point of the quarterly ritual is the trend, and the spreadsheet threw away
    every previous reading.
    """

    id: str = Field(default_factory=new_id)
    account_id: str
    as_of: date
    current_pence: int | None = None
    yearly_projection_pence: int | None = None
    # A ratio, not a percentage: 0.2903 is 29.03%. Computed by
    # `calc.annualised_growth` against the account's history when this one is
    # recorded — see there for what makes it None.
    year_growth: float | None = None


class Document(BaseModel):
    """Everything, as held in the blob.

    `schema_version` is written but not yet branched on. It exists so that the
    first incompatible change has somewhere to look, rather than having to infer
    the shape from which keys are present.
    """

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
    #
    # Linear scans on purpose. These lists are tens of items, not thousands, and
    # an index would be another thing to keep consistent across a mutation.

    def pot(self, pot_id: str) -> Pot | None:
        return next((p for p in self.pots if p.id == pot_id), None)

    def entries_for(self, pot_id: str) -> list[PotEntry]:
        """A pot's ledger, newest first — the order it is read in."""
        entries = [e for e in self.pot_entries if e.pot_id == pot_id]
        return sorted(entries, key=lambda e: (e.on, e.id), reverse=True)

    def account(self, account_id: str) -> WealthAccount | None:
        return next((a for a in self.wealth_accounts if a.id == account_id), None)

    def snapshots_for(self, account_id: str) -> list[WealthSnapshot]:
        """An account's valuations, newest first. Of two on one day, the one
        recorded last, which is how a mistyped one is corrected."""
        snapshots = [s for s in self.wealth_snapshots if s.account_id == account_id]
        return sorted(snapshots[::-1], key=lambda s: s.as_of, reverse=True)

    def latest_snapshot(self, account_id: str) -> WealthSnapshot | None:
        return next(iter(self.snapshots_for(account_id)), None)

    def payday_run_for(self, month: str) -> PaydayRun | None:
        """The run for a `YYYY-MM` month, if there was one."""
        return next((r for r in self.payday_runs if r.month == month), None)

    # --- serialisation --------------------------------------------------------

    def to_json(self) -> str:
        """The document as stored. Indented because it is read by people too:
        `finances show` pipes it to a terminal, and blob versioning diffs are
        only useful line by line."""
        return self.model_dump_json(indent=2)

    @classmethod
    def from_json(cls, raw: str) -> Document:
        return cls.model_validate(json.loads(raw))
