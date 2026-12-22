"""Groq as the fallback provider.

Groq speaks the OpenAI chat-completions dialect, so this needs no SDK of its own —
httpx (already a dependency) posts to the compatibility endpoint. It reuses the
same prompts and the same output dataclasses as the Gemini provider, so a caller
cannot tell which one answered.

One difference from Gemini matters: Groq's JSON mode guarantees valid JSON but
enforces no schema, so the exact envelope has to be spelled out in the prompt
rather than handed over as a response_format schema. That is the `_ENVELOPE_*`
suffixes below.
"""

import logging
from typing import Literal

import httpx
from pydantic import BaseModel, Field

from ogoh.llm.base import (
    EnrichInput,
    PairInput,
    PairVerdict,
    ResearchInput,
    ResearchResult,
    Verdict,
    WatchDraft,
    WatchInput,
    WatchVerdict,
)
from ogoh.llm.prompts import (
    DRAFT_SYSTEM_INSTRUCTION,
    PAIR_SYSTEM_INSTRUCTION,
    RESEARCH_SYSTEM_INSTRUCTION,
    SYSTEM_INSTRUCTION,
    WATCH_SYSTEM_INSTRUCTION,
    build_classify_prompt,
    build_pair_prompt,
    build_research_prompt,
    build_watch_prompt,
)

log = logging.getLogger(__name__)

_ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"
_TIMEOUT = 120.0

_ENVELOPE_CLASSIFY = (
    '\n\nReturn one JSON object, no prose around it, of the form: '
    '{"verdicts": [{"index": <int>, "importance": <int 0-10>, "summary": <str>, '
    '"summary_uz": <str>, "tags": [<str>], "entities": [<str>]}]}'
)
_ENVELOPE_PAIRS = (
    '\n\nReturn one JSON object, no prose around it, of the form: '
    '{"verdicts": [{"index": <int>, "same_event": <bool>, "reason": <str>}]}'
)
_ENVELOPE_WATCH = (
    '\n\nReturn one JSON object, no prose around it, of the form: '
    '{"verdicts": [{"index": <int>, "verdict": "yes"|"maybe"|"no", "reason": <str>}]}'
)
_ENVELOPE_DRAFT = (
    '\n\nReturn one JSON object, no prose around it, of the form: '
    '{"toml": <str>, "note": <str>}'
)
_ENVELOPE_RESEARCH = (
    '\n\nReturn one JSON object, no prose around it, of the form: '
    '{"body": <str>, "body_uz": <str>}'
)


class _Verdict(BaseModel):
    index: int
    importance: int = Field(ge=0, le=10)
    summary: str
    summary_uz: str = ""
    tags: list[str] = Field(default_factory=list)
    entities: list[str] = Field(default_factory=list)


class _Batch(BaseModel):
    verdicts: list[_Verdict]


class _PairVerdict(BaseModel):
    index: int
    same_event: bool
    reason: str = ""


class _PairBatch(BaseModel):
    verdicts: list[_PairVerdict]


class _WatchVerdict(BaseModel):
    index: int
    verdict: Literal["yes", "maybe", "no"]
    reason: str = ""


class _WatchBatch(BaseModel):
    verdicts: list[_WatchVerdict]


class _Draft(BaseModel):
    toml: str
    note: str = ""


class _Research(BaseModel):
    body: str
    body_uz: str = ""


class GroqProvider:
    def __init__(
        self, api_key: str, model: str, client: httpx.Client | None = None, endpoint: str = _ENDPOINT
    ) -> None:
        # Any OpenAI-compatible chat-completions endpoint (OpenRouter, DeepSeek, ...), Groq by default.
        self.model = model
        self._api_key = api_key
        self._endpoint = endpoint
        # An injectable client is what makes this testable without a network: a
        # test hands in an httpx.Client wired to a MockTransport.
        self._client = client or httpx.Client(timeout=_TIMEOUT)

    def _complete(self, system: str, prompt: str, temperature: float) -> str:
        response = self._client.post(
            self._endpoint,
            headers={"Authorization": f"Bearer {self._api_key}"},
            json={
                "model": self.model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
                "temperature": temperature,
                "response_format": {"type": "json_object"},
            },
        )
        response.raise_for_status()
        return response.json()["choices"][0]["message"]["content"]

    def classify_batch(self, items: list[EnrichInput]) -> list[Verdict]:
        if not items:
            return []
        raw = self._complete(
            SYSTEM_INSTRUCTION, build_classify_prompt(items) + _ENVELOPE_CLASSIFY, 0.1
        )
        batch = _Batch.model_validate_json(raw)
        return [
            Verdict(
                index=verdict.index,
                importance=verdict.importance,
                summary=verdict.summary.strip(),
                summary_uz=verdict.summary_uz.strip(),
                tags=verdict.tags,
                entities=verdict.entities,
            )
            for verdict in batch.verdicts
        ]

    def judge_pairs(self, pairs: list[PairInput]) -> list[PairVerdict]:
        if not pairs:
            return []
        raw = self._complete(
            PAIR_SYSTEM_INSTRUCTION, build_pair_prompt(pairs) + _ENVELOPE_PAIRS, 0.0
        )
        batch = _PairBatch.model_validate_json(raw)
        return [
            PairVerdict(index=v.index, same_event=v.same_event, reason=v.reason.strip())
            for v in batch.verdicts
        ]

    def research(self, payload: ResearchInput) -> ResearchResult:
        raw = self._complete(
            RESEARCH_SYSTEM_INSTRUCTION, build_research_prompt(payload) + _ENVELOPE_RESEARCH, 0.2
        )
        result = _Research.model_validate_json(raw)
        return ResearchResult(body=result.body.strip(), body_uz=result.body_uz.strip())

    def judge_watch(self, prompt: str, items: list[WatchInput]) -> list[WatchVerdict]:
        if not items:
            return []
        raw = self._complete(
            WATCH_SYSTEM_INSTRUCTION, build_watch_prompt(prompt, items) + _ENVELOPE_WATCH, 0.0
        )
        batch = _WatchBatch.model_validate_json(raw)
        return [WatchVerdict(v.index, v.verdict, v.reason.strip()) for v in batch.verdicts]

    def draft_watch(self, prompt: str) -> WatchDraft:
        raw = self._complete(DRAFT_SYSTEM_INSTRUCTION, prompt + _ENVELOPE_DRAFT, 0.2)
        draft = _Draft.model_validate_json(raw)
        return WatchDraft(draft.toml, draft.note.strip())
