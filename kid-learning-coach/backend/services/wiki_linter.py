"""Wiki health-check linter (DA-8).

Runs a small set of deterministic checks against the in-memory wiki pages of
a single child and emits :class:`LintFinding` records. The findings inform
the weekly batch job's audit log; they are NOT shown to the parent verbatim
(report_generator picks the headline-worthy ones for the parent report).

Logging policy: never log page content; only finding counts + kinds.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Literal

from utils.logger import get_logger

log = get_logger(__name__)

__all__ = [
    "LintFinding",
    "lint_wiki",
]


FindingKind = Literal[
    "contradiction",
    "stale_data",
    "orphan_page",
    "missing_page",
    "data_gap",
]
Severity = Literal["info", "warn", "critical"]


@dataclass(frozen=True)
class LintFinding:
    """A single health-check observation."""

    kind: FindingKind
    severity: Severity
    page: str | None
    detail: str


# ---------------------------------------------------------------------------
# Constants

_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")
_TOPIC_ROW_RE = re.compile(r"^-\s+([^—\n]+?)\s+—\s+(\w+)")
_LOG_ENTRY_RE = re.compile(
    r"^-\s+(\d{4}-\d{2}-\d{2})(?:\s+\d{1,2}:\d{2})?\s+—\s+\d+\s*min\s+—\s+(.*)$"
)
_STRUGGLE_TOKENS: tuple[str, ...] = (
    "struggled with",
    "didn't get",
    "didnt get",
    "did not get",
    "had trouble with",
)
_PROFILE_PLACEHOLDERS: tuple[str, ...] = (
    "(set during onboarding)",
    "(auto-inferred over time)",
    "(auto-inferred",
)
_MASTERY_HIGH: frozenset[str] = frozenset({"strong", "mastered"})

_STALE_DAYS = 30
_RECENT_LOG_DAYS = 14
_TOPIC_MENTION_THRESHOLD = 3
_MIN_TOPIC_LEN = 4

_STOPWORDS: frozenset[str] = frozenset(
    {
        "with",
        "into",
        "then",
        "about",
        "from",
        "this",
        "that",
        "they",
        "have",
        "were",
        "their",
        "while",
        "some",
        "your",
        "what",
        "when",
        "where",
        "today",
        "session",
        "talked",
        "asked",
        "tried",
        "worked",
        "first",
        "second",
        "third",
        "discussed",
        "kid",
        "buddy",
        "child",
        "parent",
        "min",
        "minutes",
        "summary",
    }
)


# ---------------------------------------------------------------------------
# Public entry


def lint_wiki(pages: dict[str, str], today: date) -> list[LintFinding]:
    """Run all health checks against ``pages`` and return findings.

    ``pages`` maps page filename (e.g. ``"index.md"``) to its plaintext
    markdown content. ``today`` is the reference date for staleness +
    recency checks (injected so tests are deterministic).
    """
    findings: list[LintFinding] = []
    findings.extend(_check_contradictions(pages, today))
    findings.extend(_check_stale_interests(pages, today))
    findings.extend(_check_stale_strengths(pages, today))
    findings.extend(_check_orphan_pages(pages))
    findings.extend(_check_missing_topics(pages))
    findings.extend(_check_profile_data_gaps(pages))
    log.info(
        "lint_done",
        extra={"finding_count": len(findings), "page_count": len(pages)},
    )
    return findings


# ---------------------------------------------------------------------------
# Individual checks


def _check_contradictions(
    pages: dict[str, str], today: date
) -> list[LintFinding]:
    learning = pages.get("learning-state.md", "")
    session_log = pages.get("session-log.md", "")
    if not learning or not session_log:
        return []
    high_topics = _topics_with_high_mastery(learning)
    if not high_topics:
        return []
    recent_struggles = _recent_struggle_topics(session_log, today)
    out: list[LintFinding] = []
    for topic in high_topics:
        if any(topic.lower() in s for s in recent_struggles):
            out.append(
                LintFinding(
                    kind="contradiction",
                    severity="warn",
                    page="learning-state.md",
                    detail=(
                        f"Topic '{topic}' marked strong/mastered but recent "
                        "session-log mentions a struggle."
                    ),
                )
            )
    return out


def _check_stale_interests(
    pages: dict[str, str], today: date
) -> list[LintFinding]:
    return _check_stale_dated_rows(
        pages.get("interests.md", ""),
        page="interests.md",
        today=today,
        kind_label="interest",
    )


def _check_stale_strengths(
    pages: dict[str, str], today: date
) -> list[LintFinding]:
    return _check_stale_dated_rows(
        pages.get("strengths.md", ""),
        page="strengths.md",
        today=today,
        kind_label="strength",
    )


def _check_stale_dated_rows(
    content: str, *, page: str, today: date, kind_label: str
) -> list[LintFinding]:
    if not content:
        return []
    out: list[LintFinding] = []
    for line in content.splitlines():
        if not line.startswith("- "):
            continue
        dates = _DATE_RE.findall(line)
        if not dates:
            continue
        try:
            last_seen = date.fromisoformat(dates[-1])
        except ValueError:
            continue
        if (today - last_seen).days >= _STALE_DAYS:
            label = _row_label(line)
            out.append(
                LintFinding(
                    kind="stale_data",
                    severity="info",
                    page=page,
                    detail=(
                        f"{kind_label.capitalize()} '{label}' last touched "
                        f"{last_seen.isoformat()} ({(today - last_seen).days}d ago)."
                    ),
                )
            )
    return out


def _check_orphan_pages(pages: dict[str, str]) -> list[LintFinding]:
    index_md = pages.get("index.md")
    if index_md is None:
        return []
    out: list[LintFinding] = []
    for page_name in pages:
        if page_name == "index.md":
            continue
        if page_name not in index_md:
            out.append(
                LintFinding(
                    kind="orphan_page",
                    severity="info",
                    page=page_name,
                    detail=f"Page '{page_name}' is not referenced in index.md.",
                )
            )
    return out


def _check_missing_topics(pages: dict[str, str]) -> list[LintFinding]:
    session_log = pages.get("session-log.md", "")
    learning = pages.get("learning-state.md", "")
    if not session_log:
        return []
    counts = _count_topic_mentions(session_log)
    if not counts:
        return []
    listed_topics = _learning_state_topic_set(learning)
    out: list[LintFinding] = []
    for topic, count in counts.items():
        if count < _TOPIC_MENTION_THRESHOLD:
            continue
        if topic in listed_topics:
            continue
        out.append(
            LintFinding(
                kind="missing_page",
                severity="info",
                page="learning-state.md",
                detail=(
                    f"Topic '{topic}' mentioned {count}x in session-log but "
                    "has no row in learning-state.md."
                ),
            )
        )
    return out


def _check_profile_data_gaps(pages: dict[str, str]) -> list[LintFinding]:
    profile = pages.get("profile.md")
    if not profile:
        return []
    out: list[LintFinding] = []
    for placeholder in _PROFILE_PLACEHOLDERS:
        if placeholder in profile:
            out.append(
                LintFinding(
                    kind="data_gap",
                    severity="info",
                    page="profile.md",
                    detail=(
                        "profile.md still contains placeholder text "
                        f"({placeholder!r})."
                    ),
                )
            )
    return out


# ---------------------------------------------------------------------------
# Parsing helpers


def _topics_with_high_mastery(learning_md: str) -> list[str]:
    out: list[str] = []
    for line in learning_md.splitlines():
        m = _TOPIC_ROW_RE.match(line)
        if m is None:
            continue
        topic, mastery = m.group(1).strip(), m.group(2).strip().lower()
        if mastery in _MASTERY_HIGH:
            out.append(topic)
    return out


def _recent_struggle_topics(session_log_md: str, today: date) -> list[str]:
    """Return the lowercased summary text of each recent struggle entry."""
    out: list[str] = []
    for line in session_log_md.splitlines():
        m = _LOG_ENTRY_RE.match(line)
        if m is None:
            continue
        try:
            entry_date = date.fromisoformat(m.group(1))
        except ValueError:
            continue
        if (today - entry_date).days > _RECENT_LOG_DAYS:
            continue
        summary = m.group(2).lower()
        if any(token in summary for token in _STRUGGLE_TOKENS):
            out.append(summary)
    return out


def _learning_state_topic_set(learning_md: str) -> set[str]:
    out: set[str] = set()
    for line in learning_md.splitlines():
        m = _TOPIC_ROW_RE.match(line)
        if m is None:
            continue
        out.add(m.group(1).strip().lower())
    return out


def _count_topic_mentions(session_log_md: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for line in session_log_md.splitlines():
        m = _LOG_ENTRY_RE.match(line)
        if m is None:
            continue
        for word in _tokenize(m.group(2)):
            counts[word] = counts.get(word, 0) + 1
    return counts


def _tokenize(text: str) -> list[str]:
    """Split summary text into deduped lowercase candidate-topic words."""
    words = re.findall(r"[A-Za-z][A-Za-z\-]+", text.lower())
    seen: set[str] = set()
    out: list[str] = []
    for word in words:
        if len(word) < _MIN_TOPIC_LEN:
            continue
        if word in _STOPWORDS:
            continue
        if word in seen:
            continue
        seen.add(word)
        out.append(word)
    return out


def _row_label(line: str) -> str:
    """Best-effort extraction of the leading label of a wiki bullet row."""
    body = line[2:] if line.startswith("- ") else line
    em_dash = body.find("—")
    if em_dash > 0:
        return body[:em_dash].strip()
    return body.strip()
