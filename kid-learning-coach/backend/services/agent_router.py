"""Agent prompt selection logic for the orchestrator.

Implements the rules in ``docs/architecture/agent-routing.md``:

1. Image upload on the latest turn → ``homework_helper``.
2. Topic-change phrase ("I'm bored", "let's chat", ...) → ``kid_buddy``.
3. Last 3 subject classifications all in {math, science, reading, history}
   → ``homework_helper``.
4. Last 3 in {spelling, vocab, words} → ``spelling_bee_coach``.
5. Otherwise stick with the current agent.

The kid never sees the agent identity — they always talk to "Buddy".
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

__all__ = [
    "AGENT_NAMES",
    "DEFAULT_AGENT",
    "AgentState",
    "decide_next_agent",
    "load_agent_prompts",
    "load_system_prompt",
]


AGENT_NAMES: frozenset[str] = frozenset(
    {"kid_buddy", "homework_helper", "spelling_bee_coach"}
)
DEFAULT_AGENT: str = "kid_buddy"

_HOMEWORK_SUBJECTS: frozenset[str] = frozenset(
    {"math", "science", "reading", "history"}
)
_SPELLING_SUBJECTS: frozenset[str] = frozenset({"spelling", "vocab", "words"})

_TOPIC_CHANGE_PHRASES: tuple[str, ...] = (
    "i'm bored",
    "im bored",
    "let's chat",
    "lets chat",
    "talk about something else",
    "different topic",
    "change the topic",
    "change topic",
    "stop",
    "boring",
)


@dataclass
class AgentState:
    """Mutable per-session agent-routing state."""

    current_agent: str = DEFAULT_AGENT
    subject_history: list[str] = field(default_factory=list)


_PROMPT_CACHE: dict[Path, dict[str, str]] = {}
_SYSTEM_PROMPT_CACHE: dict[Path, str] = {}


def load_agent_prompts(prompts_dir: Path) -> dict[str, str]:
    """Read each ``<agent>.md`` once per directory; cached for the lifetime."""
    cached = _PROMPT_CACHE.get(prompts_dir)
    if cached is not None:
        return cached
    prompts: dict[str, str] = {}
    for name in AGENT_NAMES:
        path = prompts_dir / f"{name}.md"
        prompts[name] = path.read_text(encoding="utf-8")
    _PROMPT_CACHE[prompts_dir] = prompts
    return prompts


def load_system_prompt(schema_dir: Path) -> str:
    """Read ``schema/system-prompt.md`` once per directory; cached after."""
    cached = _SYSTEM_PROMPT_CACHE.get(schema_dir)
    if cached is not None:
        return cached
    text = (schema_dir / "system-prompt.md").read_text(encoding="utf-8")
    _SYSTEM_PROMPT_CACHE[schema_dir] = text
    return text


def _matches_topic_change(text: str) -> bool:
    lowered = text.strip().lower()
    if not lowered:
        return False
    for phrase in _TOPIC_CHANGE_PHRASES:
        if phrase in lowered:
            return True
    return False


def decide_next_agent(
    state: AgentState,
    latest_subject: str,
    latest_user_text: str,
    had_image_upload: bool,
) -> str:
    """Return the agent name to use for the NEXT turn.

    The caller must already have appended ``latest_subject`` to
    ``state.subject_history`` before calling this function.
    """
    if had_image_upload:
        return "homework_helper"
    if _matches_topic_change(latest_user_text):
        return DEFAULT_AGENT
    last_three = state.subject_history[-3:]
    if len(last_three) >= 3:
        if all(subject in _HOMEWORK_SUBJECTS for subject in last_three):
            return "homework_helper"
        if all(subject in _SPELLING_SUBJECTS for subject in last_three):
            return "spelling_bee_coach"
    return state.current_agent


def _reset_caches_for_tests() -> None:
    """Drop both cached prompt dicts. Tests only."""
    _PROMPT_CACHE.clear()
    _SYSTEM_PROMPT_CACHE.clear()
