from dataclasses import dataclass, field
from typing import Protocol


@dataclass(slots=True)
class EnrichInput:
    index: int
    source: str
    title: str
    text: str


@dataclass(slots=True)
class Verdict:
    index: int
    importance: int
    summary: str
    summary_uz: str = ""
    tags: list[str] = field(default_factory=list)
    entities: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ResearchSource:
    source: str
    title: str
    text: str
    published: str = ""


@dataclass(slots=True)
class ResearchInput:
    headline: str
    entities: list[str]
    coverage: list[ResearchSource]
    background: list[ResearchSource]


@dataclass(slots=True)
class ResearchResult:
    body: str
    body_uz: str = ""


@dataclass(slots=True)
class PairInput:
    index: int
    left_title: str
    right_title: str


@dataclass(slots=True)
class PairVerdict:
    index: int
    same_event: bool
    reason: str = ""


@dataclass(slots=True)
class WatchInput:
    index: int
    title: str
    text: str
    price: str = ""


@dataclass(slots=True)
class WatchVerdict:
    index: int
    verdict: str  # yes | maybe | no
    reason: str = ""


@dataclass(slots=True)
class WatchDraft:
    toml: str
    note: str = ""


class LLMProvider(Protocol):
    """Free tiers change their terms; providers get swapped. Keep that a config edit."""

    model: str

    def classify_batch(self, items: list[EnrichInput]) -> list[Verdict]:
        """One verdict per item, matched back by index.

        May return fewer verdicts than items — callers must not assume alignment
        by position.
        """
        ...

    def judge_pairs(self, pairs: list[PairInput]) -> list[PairVerdict]:
        """Did these two headlines report the same event, or two different ones?

        Same index contract as classify_batch: match by index, never by position.
        """
        ...

    def research(self, payload: ResearchInput) -> ResearchResult:
        """Write up one story in depth, from its coverage and its run-up."""
        ...

    def judge_watch(self, prompt: str, items: list[WatchInput]) -> list[WatchVerdict]:
        """Does each element match the admin's prompt? Matched back by index, like classify_batch."""
        ...

    def draft_watch(self, prompt: str) -> WatchDraft:
        """A watch config in TOML from the admin's words (/new); the caller validates it."""
        ...
