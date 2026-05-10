"""Unit tests for ``services.wiki_linter`` (DA-8)."""

from __future__ import annotations

from datetime import date, timedelta

from services.wiki_linter import lint_wiki

_TODAY = date(2026, 5, 8)


def _clean_index() -> str:
    """An index.md that references all canonical pages."""
    return (
        "# Wiki Index\n\n"
        "## Pages\n\n"
        "- **profile.md** — who they are\n"
        "- **interests.md** — what they're into\n"
        "- **learning-state.md** — topics covered\n"
        "- **strengths.md** — patterns\n"
        "- **session-log.md** — short log\n"
    )


def _filled_profile() -> str:
    return (
        "# Profile\n\n"
        "- **Nickname**: Sparky\n"
        "- **Grade band**: 3-5\n"
        "- **Reading level hint**: on grade\n"
        "- **Preferred example themes**: space, soccer\n"
    )


def _placeholder_profile() -> str:
    return (
        "# Profile\n\n"
        "- **Nickname**: (set during onboarding)\n"
        "- **Grade band**: 3-5\n"
        "- **Reading level hint**: (auto-inferred over time)\n"
    )


# ---------------------------------------------------------------------------
# clean wiki → no findings


def test_clean_wiki_produces_no_findings() -> None:
    today = _TODAY.isoformat()
    pages = {
        "index.md": _clean_index(),
        "profile.md": _filled_profile(),
        "interests.md": (
            f"# Interests\n\n- volcanoes — first mentioned {today}, "
            f"last referenced {today}, notes\n"
        ),
        "learning-state.md": (
            "# Learning State\n\n"
            f"- fractions — developing — last touched {today} — got 3/4 right\n"
        ),
        "strengths.md": (
            f"# Strengths\n\n- asks great questions — first noticed {today} — "
            f"last reinforced {today} — example moment\n"
        ),
        "session-log.md": (
            f"# Session Log\n\n- {today} — 30 min — talked about volcanoes briefly\n"
        ),
    }
    findings = lint_wiki(pages, _TODAY)
    assert findings == []


# ---------------------------------------------------------------------------
# contradiction


def test_contradiction_detected_when_strong_topic_struggles_recently() -> None:
    yesterday = (_TODAY - timedelta(days=1)).isoformat()
    pages = {
        "index.md": _clean_index(),
        "profile.md": _filled_profile(),
        "interests.md": "",
        "learning-state.md": (
            "# Learning State\n\n"
            f"- fractions — strong — last touched {yesterday} — was solid last week\n"
        ),
        "strengths.md": "",
        "session-log.md": (
            "# Session Log\n\n"
            f"- {yesterday} — 25 min — Worked on fractions, kid struggled with fractions today\n"
        ),
    }
    findings = lint_wiki(pages, _TODAY)
    contradictions = [f for f in findings if f.kind == "contradiction"]
    assert len(contradictions) == 1
    assert "fractions" in contradictions[0].detail
    assert contradictions[0].page == "learning-state.md"


def test_contradiction_ignored_for_non_recent_struggles() -> None:
    long_ago = (_TODAY - timedelta(days=40)).isoformat()
    pages = {
        "index.md": _clean_index(),
        "learning-state.md": (
            "# Learning State\n\n"
            f"- fractions — strong — last touched {long_ago} — was solid\n"
        ),
        "session-log.md": (
            "# Session Log\n\n"
            f"- {long_ago} — 25 min — kid struggled with fractions\n"
        ),
    }
    findings = lint_wiki(pages, _TODAY)
    assert all(f.kind != "contradiction" for f in findings)


# ---------------------------------------------------------------------------
# stale_data


def test_stale_data_detected_for_old_interests() -> None:
    sixty_ago = (_TODAY - timedelta(days=60)).isoformat()
    pages = {
        "index.md": _clean_index(),
        "interests.md": (
            "# Interests\n\n"
            f"- volcanoes — first mentioned {sixty_ago}, last referenced {sixty_ago}, notes\n"
        ),
    }
    findings = lint_wiki(pages, _TODAY)
    stale = [f for f in findings if f.kind == "stale_data"]
    assert len(stale) >= 1
    assert any("volcanoes" in f.detail for f in stale)
    assert all(f.page == "interests.md" for f in stale if "volcanoes" in f.detail)


def test_stale_data_not_flagged_for_recent_interest() -> None:
    recent = (_TODAY - timedelta(days=5)).isoformat()
    pages = {
        "index.md": _clean_index(),
        "interests.md": (
            "# Interests\n\n"
            f"- volcanoes — first mentioned {recent}, last referenced {recent}, notes\n"
        ),
    }
    findings = lint_wiki(pages, _TODAY)
    stale = [f for f in findings if f.kind == "stale_data"]
    assert stale == []


# ---------------------------------------------------------------------------
# orphan_page


def test_orphan_page_detected_when_page_not_in_index() -> None:
    pages = {
        "index.md": _clean_index(),
        "weird.md": "# Weird\n\nan unreferenced wiki page",
    }
    findings = lint_wiki(pages, _TODAY)
    orphans = [f for f in findings if f.kind == "orphan_page"]
    assert len(orphans) == 1
    assert orphans[0].page == "weird.md"


def test_no_orphan_for_canonical_pages_listed_in_index() -> None:
    pages = {
        "index.md": _clean_index(),
        "profile.md": _filled_profile(),
    }
    findings = lint_wiki(pages, _TODAY)
    assert all(f.kind != "orphan_page" for f in findings)


# ---------------------------------------------------------------------------
# missing_page (frequent topic w/o learning-state row)


def test_missing_page_detected_for_topic_mentioned_4x_not_in_learning_state() -> None:
    today = _TODAY.isoformat()
    pages = {
        "index.md": _clean_index(),
        "learning-state.md": "# Learning State\n\n",
        "session-log.md": (
            "# Session Log\n\n"
            f"- {today} — 30 min — did fractions homework today\n"
            f"- {today} — 25 min — Practiced fractions on the board\n"
            f"- {today} — 30 min — quizzed on fractions\n"
            f"- {today} — 30 min — final fractions review\n"
        ),
    }
    findings = lint_wiki(pages, _TODAY)
    missing = [f for f in findings if f.kind == "missing_page"]
    assert any("fractions" in f.detail for f in missing)


def test_missing_page_not_flagged_when_topic_already_in_learning_state() -> None:
    today = _TODAY.isoformat()
    pages = {
        "index.md": _clean_index(),
        "learning-state.md": (
            f"# Learning State\n\n- fractions — developing — last touched {today} — note\n"
        ),
        "session-log.md": (
            "# Session Log\n\n"
            f"- {today} — 30 min — did fractions homework today\n"
            f"- {today} — 25 min — Practiced fractions on the board\n"
            f"- {today} — 30 min — quizzed on fractions\n"
        ),
    }
    findings = lint_wiki(pages, _TODAY)
    missing = [f for f in findings if f.kind == "missing_page"]
    assert all("fractions" not in f.detail for f in missing)


# ---------------------------------------------------------------------------
# data_gap


def test_data_gap_detected_for_placeholder_profile() -> None:
    pages = {
        "index.md": _clean_index(),
        "profile.md": _placeholder_profile(),
    }
    findings = lint_wiki(pages, _TODAY)
    gaps = [f for f in findings if f.kind == "data_gap"]
    assert len(gaps) >= 1
    assert all(f.page == "profile.md" for f in gaps)


def test_data_gap_not_flagged_for_filled_profile() -> None:
    pages = {
        "index.md": _clean_index(),
        "profile.md": _filled_profile(),
    }
    findings = lint_wiki(pages, _TODAY)
    gaps = [f for f in findings if f.kind == "data_gap"]
    assert gaps == []
