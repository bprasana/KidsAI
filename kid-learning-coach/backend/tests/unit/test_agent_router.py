"""Unit tests for :mod:`services.agent_router` (DA-5)."""

from __future__ import annotations

from pathlib import Path

import pytest

from services.agent_router import (
    AGENT_NAMES,
    DEFAULT_AGENT,
    AgentState,
    _reset_caches_for_tests,
    decide_next_agent,
    load_agent_prompts,
    load_system_prompt,
)

CONFIG_DIR = Path(__file__).resolve().parent.parent.parent / "config"


@pytest.fixture(autouse=True)
def _reset_caches() -> None:
    _reset_caches_for_tests()
    yield
    _reset_caches_for_tests()


# ---------------------------------------------------------------------------
# Loaders


def test_load_agent_prompts_reads_all_three_files() -> None:
    prompts = load_agent_prompts(CONFIG_DIR / "agent_prompts")
    assert set(prompts.keys()) == AGENT_NAMES
    assert all(isinstance(v, str) and len(v) > 50 for v in prompts.values())


def test_load_agent_prompts_is_cached(tmp_path: Path) -> None:
    prompts_dir = tmp_path / "agents"
    prompts_dir.mkdir()
    for name in AGENT_NAMES:
        (prompts_dir / f"{name}.md").write_text(f"# {name}\nhello", encoding="utf-8")
    first = load_agent_prompts(prompts_dir)
    # Mutate a file, but expect cached value back
    (prompts_dir / "kid_buddy.md").write_text("# changed", encoding="utf-8")
    second = load_agent_prompts(prompts_dir)
    assert first is second


def test_load_system_prompt_reads_file() -> None:
    text = load_system_prompt(CONFIG_DIR / "schema")
    assert "Buddy" in text


# ---------------------------------------------------------------------------
# decide_next_agent — five rules


def test_image_upload_forces_homework_helper() -> None:
    state = AgentState(current_agent=DEFAULT_AGENT)
    state.subject_history.append("chitchat")
    nxt = decide_next_agent(
        state, latest_subject="chitchat", latest_user_text="hi", had_image_upload=True
    )
    assert nxt == "homework_helper"


def test_topic_change_phrase_reverts_to_kid_buddy() -> None:
    state = AgentState(current_agent="homework_helper")
    state.subject_history.extend(["math", "math", "math"])
    nxt = decide_next_agent(
        state,
        latest_subject="chitchat",
        latest_user_text="I'm bored, let's chat",
        had_image_upload=False,
    )
    assert nxt == DEFAULT_AGENT


def test_three_consecutive_math_switches_to_homework_helper() -> None:
    state = AgentState(current_agent=DEFAULT_AGENT)
    state.subject_history.extend(["math", "math", "math"])
    nxt = decide_next_agent(
        state,
        latest_subject="math",
        latest_user_text="what is 7 plus 5",
        had_image_upload=False,
    )
    assert nxt == "homework_helper"


def test_three_consecutive_mixed_homework_subjects_switches() -> None:
    state = AgentState(current_agent=DEFAULT_AGENT)
    state.subject_history.extend(["science", "reading", "history"])
    nxt = decide_next_agent(
        state,
        latest_subject="history",
        latest_user_text="who was Lincoln",
        had_image_upload=False,
    )
    assert nxt == "homework_helper"


def test_three_consecutive_spelling_switches_to_spelling_bee() -> None:
    state = AgentState(current_agent=DEFAULT_AGENT)
    state.subject_history.extend(["spelling", "vocab", "words"])
    nxt = decide_next_agent(
        state,
        latest_subject="words",
        latest_user_text="next word",
        had_image_upload=False,
    )
    assert nxt == "spelling_bee_coach"


def test_default_keeps_current_agent_when_no_rule_fires() -> None:
    state = AgentState(current_agent="homework_helper")
    state.subject_history.extend(["math", "chitchat", "math"])  # not all homework
    nxt = decide_next_agent(
        state,
        latest_subject="math",
        latest_user_text="another problem",
        had_image_upload=False,
    )
    assert nxt == "homework_helper"


def test_only_one_homework_subject_does_not_switch_yet() -> None:
    state = AgentState(current_agent=DEFAULT_AGENT)
    state.subject_history.append("math")
    nxt = decide_next_agent(
        state, latest_subject="math", latest_user_text="2+2", had_image_upload=False
    )
    assert nxt == DEFAULT_AGENT


def test_image_upload_overrides_topic_change_phrase() -> None:
    state = AgentState(current_agent=DEFAULT_AGENT)
    state.subject_history.append("chitchat")
    nxt = decide_next_agent(
        state,
        latest_subject="chitchat",
        latest_user_text="I'm bored",
        had_image_upload=True,
    )
    assert nxt == "homework_helper"
