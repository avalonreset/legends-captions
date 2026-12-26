"""Caption text policy and contextual correction engine.

The first policy layer is intentionally small and testable. It captures the
real revision patterns from production caption QA: ASR homophones, model-name
casing, missing function words, grammar repair, and spoken acronym timing.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import re
from typing import Iterable, Sequence


TRAILING_PUNCT = "!?;,:"
LEADING_WRAP_PUNCT = "\"'([\u201c\u2018"
TRAILING_WRAP_PUNCT = "\"')]\u201d\u2019\u2026"
ALL_TRAILING_PUNCT = TRAILING_PUNCT + TRAILING_WRAP_PUNCT
_LEADING_WRAP_PUNCT_SET = frozenset(LEADING_WRAP_PUNCT)
_ALL_TRAILING_PUNCT_SET = frozenset(ALL_TRAILING_PUNCT)
_TRAILING_END_TUPLE = tuple(ALL_TRAILING_PUNCT + ".")
SPOKEN_ACRONYMS = {"api", "css", "gpu", "html", "lora", "nfa", "seo", "ui", "ux", "vram"}
MAX_ACRONYM_LEN = max(len(a) for a in SPOKEN_ACRONYMS)


@dataclass(frozen=True)
class CaptionToken:
    text: str
    start: float | None = None
    end: float | None = None
    source_text: str | None = None
    flags: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class CorrectionDecision:
    category: str
    original: str
    replacement: str
    reason: str
    confidence: float
    span_start: int
    span_end: int


@dataclass(frozen=True)
class PolicyResult:
    tokens: tuple[CaptionToken, ...]
    decisions: tuple[CorrectionDecision, ...]

    @property
    def text(self) -> str:
        return " ".join(token.text for token in self.tokens if token.text)

    def caption_text(self, uppercase: bool = True) -> str:
        text = self.text
        return text.upper() if uppercase else text


@dataclass(frozen=True)
class PhraseRule:
    match: tuple[str, ...]
    replacement: tuple[str, ...]
    category: str
    reason: str
    confidence: float = 0.95


PHRASE_RULES: tuple[PhraseRule, ...] = (
    PhraseRule(
        ("exacting", "2.0"),
        ("exciting", "as", "Seedance", "2.0"),
        "contextual_model_name",
        "The AI video model context makes this phrase read as Seedance 2.0, not exacting 2.0.",
        0.92,
    ),
    PhraseRule(
        ("c", "dance", "2.0"),
        ("Seedance", "2.0"),
        "contextual_model_name",
        "ASR often hears Seedance as C dance.",
    ),
    PhraseRule(
        ("sea", "dance", "2.0"),
        ("Seedance", "2.0"),
        "contextual_model_name",
        "ASR often hears Seedance as sea dance.",
    ),
    PhraseRule(
        ("low", "raw"),
        ("LoRA",),
        "domain_term",
        "In model-training context, low raw is almost always LoRA.",
    ),
    PhraseRule(
        ("low", "ra"),
        ("LoRA",),
        "domain_term",
        "In model-training context, low ra is almost always LoRA.",
    ),
    PhraseRule(
        ("low-ra",),
        ("LoRA",),
        "domain_term",
        "Hyphenated ASR approximation should normalize to LoRA.",
    ),
    PhraseRule(
        ("lora",),
        ("LoRA",),
        "domain_term",
        "Canonical casing for LoRA.",
    ),
    PhraseRule(
        ("what", "is", "this", "unlock"),
        ("what", "does", "this", "unlock"),
        "grammar_repair",
        "The idiomatic question is what does this unlock.",
    ),
    PhraseRule(
        ("sticking", "the", "30"),
        ("sticking", "to", "30"),
        "idiom_repair",
        "The intended phrase is sticking to 30 frames a second.",
    ),
    PhraseRule(
        ("calm", "the", "fuckdown"),
        ("calm", "the", "fuck", "down"),
        "token_split",
        "Profanity-adjacent joined token should be split when the sentence clearly says calm the fuck down.",
        0.9,
    ),
)


def as_tokens(words: Sequence[str | CaptionToken]) -> tuple[CaptionToken, ...]:
    tokens: list[CaptionToken] = []
    for word in words:
        if isinstance(word, CaptionToken):
            tokens.append(word)
        else:
            tokens.append(CaptionToken(text=str(word), source_text=str(word)))
    return tuple(tokens)


def split_trailing_punctuation(text: str) -> tuple[str, str]:
    base = text
    punct = ""
    while base:
        if base[-1] in _ALL_TRAILING_PUNCT_SET:
            punct = base[-1] + punct
            base = base[:-1]
        elif base.endswith(".") and not re.search(r"\d\.\d$", base):
            punct = "." + punct
            base = base[:-1]
        else:
            break
    return base, punct


def split_wrapping_punctuation(text: str) -> tuple[str, str, str]:
    stripped = text.strip()
    prefix = ""
    while stripped and stripped[0] in _LEADING_WRAP_PUNCT_SET:
        prefix += stripped[0]
        stripped = stripped[1:]
    base, suffix = split_trailing_punctuation(stripped)
    return prefix, base, suffix


def normalized_base(text: str) -> str:
    _, base, _ = split_wrapping_punctuation(text)
    return base.lower()


def append_final_punctuation(words: list[str], source_tokens: Sequence[CaptionToken]) -> list[str]:
    if not words or not source_tokens:
        return words
    leading, _, _ = split_wrapping_punctuation(source_tokens[0].text)
    if leading and not words[0].startswith(leading):
        words[0] = f"{leading}{words[0]}"
    _, _, punct = split_wrapping_punctuation(source_tokens[-1].text)
    if punct and not words[-1].endswith(_TRAILING_END_TUPLE):
        words[-1] = f"{words[-1]}{punct}"
    return words


def _has_valid_timing(token: CaptionToken) -> bool:
    return token.start is not None and token.end is not None and token.end > token.start


def distribute_timing(source_tokens: Sequence[CaptionToken], count: int) -> list[tuple[float | None, float | None]]:
    if count <= 0:
        return []
    if not source_tokens:
        return [(None, None) for _ in range(count)]
    if count == len(source_tokens) and all(_has_valid_timing(tok) for tok in source_tokens):
        return [(tok.start, tok.end) for tok in source_tokens]
    first = source_tokens[0]
    last = source_tokens[-1]
    if first.start is None or last.end is None or last.end <= first.start:
        return [(None, None) for _ in range(count)]
    duration = (last.end - first.start) / count
    return [
        (first.start + duration * i, last.end if i == count - 1 else first.start + duration * (i + 1))
        for i in range(count)
    ]


def _align_replacement_timings(
    source_tokens: Sequence[CaptionToken],
    replacement_words: Sequence[str],
) -> list[tuple[float | None, float | None]]:
    count = len(replacement_words)
    if count <= 0:
        return []
    if count == len(source_tokens):
        return distribute_timing(source_tokens, count)

    src_keys = [normalized_base(token.text) for token in source_tokens]
    rep_keys = [normalized_base(word) for word in replacement_words]
    max_common = min(len(src_keys), len(rep_keys))

    prefix_len = 0
    while prefix_len < max_common and src_keys[prefix_len] == rep_keys[prefix_len]:
        prefix_len += 1

    suffix_len = 0
    remaining = max_common - prefix_len
    while suffix_len < remaining and src_keys[-1 - suffix_len] == rep_keys[-1 - suffix_len]:
        suffix_len += 1

    if prefix_len == 0 and suffix_len == 0:
        return distribute_timing(source_tokens, count)

    prefix_src = source_tokens[:prefix_len]
    suffix_src = source_tokens[len(source_tokens) - suffix_len :] if suffix_len else ()
    mid_src = source_tokens[prefix_len : len(source_tokens) - suffix_len]
    mid_count = count - prefix_len - suffix_len

    if not all(_has_valid_timing(tok) for tok in (*prefix_src, *suffix_src)):
        return distribute_timing(source_tokens, count)

    prefix_timings: list[tuple[float | None, float | None]] = [(tok.start, tok.end) for tok in prefix_src]
    suffix_timings: list[tuple[float | None, float | None]] = [(tok.start, tok.end) for tok in suffix_src]

    if mid_count == 0:
        mid_timings: list[tuple[float | None, float | None]] = []
    elif mid_src:
        mid_timings = distribute_timing(mid_src, mid_count)
    elif (
        prefix_src
        and suffix_src
        and prefix_src[-1].end is not None
        and suffix_src[0].start is not None
        and suffix_src[0].start > prefix_src[-1].end
    ):
        gap_start = prefix_src[-1].end
        gap_dur = (suffix_src[0].start - gap_start) / mid_count
        mid_timings = [(gap_start + gap_dur * idx, gap_start + gap_dur * (idx + 1)) for idx in range(mid_count)]
    else:
        return distribute_timing(source_tokens, count)

    return [*prefix_timings, *mid_timings, *suffix_timings]


def apply_phrase_rules(tokens: tuple[CaptionToken, ...]) -> tuple[tuple[CaptionToken, ...], tuple[CorrectionDecision, ...]]:
    output: list[CaptionToken] = []
    decisions: list[CorrectionDecision] = []
    rules = sorted(PHRASE_RULES, key=lambda rule: len(rule.match), reverse=True)
    i = 0
    while i < len(tokens):
        matched: PhraseRule | None = None
        matched_source: tuple[CaptionToken, ...] = ()
        for rule in rules:
            source = tokens[i : i + len(rule.match)]
            if len(source) != len(rule.match):
                continue
            if tuple(normalized_base(token.text) for token in source) == rule.match:
                matched = rule
                matched_source = source
                break
        if matched is None:
            output.append(tokens[i])
            i += 1
            continue

        replacement_words = append_final_punctuation(list(matched.replacement), matched_source)
        timings = _align_replacement_timings(matched_source, replacement_words)
        original = " ".join(token.text for token in matched_source)
        replacement = " ".join(replacement_words)
        for word, timing in zip(replacement_words, timings):
            output.append(
                CaptionToken(
                    text=word,
                    start=timing[0],
                    end=timing[1],
                    source_text=original,
                    flags=(matched.category, "virtual" if len(replacement_words) != len(matched_source) else "corrected"),
                )
            )
        decisions.append(
            CorrectionDecision(
                category=matched.category,
                original=original,
                replacement=replacement,
                reason=matched.reason,
                confidence=matched.confidence,
                span_start=i,
                span_end=i + len(matched.match),
            )
        )
        i += len(matched.match)
    return tuple(output), tuple(decisions)


def mark_spoken_acronyms(tokens: tuple[CaptionToken, ...]) -> tuple[tuple[CaptionToken, ...], tuple[CorrectionDecision, ...]]:
    output = list(tokens)
    decisions: list[CorrectionDecision] = []
    i = 0
    total = len(output)
    while i < total:
        window: list[tuple[int, str, str]] = []
        j = i
        while j < total and len(window) < MAX_ACRONYM_LEN:
            base, punct = split_trailing_punctuation(output[j].text)
            if len(base) == 1 and base.isalpha():
                window.append((j, base, punct))
                j += 1
                if punct:
                    break
                continue
            break
        matched_len = 0
        matched_acronym = ""
        for k in range(len(window), 1, -1):
            if any(item_punct for _, _, item_punct in window[: k - 1]):
                continue
            candidate = "".join(item_base for _, item_base, _ in window[:k]).lower()
            if candidate in SPOKEN_ACRONYMS:
                matched_len = k
                matched_acronym = candidate
                break
        if matched_len >= 2:
            matched_slice = window[:matched_len]
            original = " ".join(output[idx].text for idx, _, _ in matched_slice)
            for idx, base, punct in matched_slice:
                flags = tuple(dict.fromkeys((*output[idx].flags, "spoken_acronym_letter", matched_acronym)))
                output[idx] = replace(output[idx], text=f"{base.upper()}{punct}", flags=flags)
            decisions.append(
                CorrectionDecision(
                    category="spoken_acronym_timing",
                    original=original,
                    replacement=" ".join(output[idx].text for idx, _, _ in matched_slice),
                    reason="The speaker spelled the acronym, so each letter should remain independently highlightable.",
                    confidence=0.99,
                    span_start=matched_slice[0][0],
                    span_end=matched_slice[-1][0] + 1,
                )
            )
            i = matched_slice[-1][0] + 1
        else:
            i += 1
    return tuple(output), tuple(decisions)


def apply_caption_policy(words: Sequence[str | CaptionToken]) -> PolicyResult:
    tokens = as_tokens(words)
    tokens, phrase_decisions = apply_phrase_rules(tokens)
    tokens, acronym_decisions = mark_spoken_acronyms(tokens)
    return PolicyResult(tokens=tokens, decisions=(*phrase_decisions, *acronym_decisions))


def normalize_text(text: str, uppercase: bool = False) -> str:
    result = apply_caption_policy(text.split())
    return result.caption_text(uppercase=uppercase)


def decisions_as_dicts(decisions: Iterable[CorrectionDecision]) -> list[dict[str, object]]:
    return [
        {
            "category": decision.category,
            "original": decision.original,
            "replacement": decision.replacement,
            "reason": decision.reason,
            "confidence": decision.confidence,
            "span_start": decision.span_start,
            "span_end": decision.span_end,
        }
        for decision in decisions
    ]

