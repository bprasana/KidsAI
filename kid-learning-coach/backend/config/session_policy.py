"""Static session-extension policy for kid-driven time extensions.

These constants live in ``config/`` (not ``services/``) because they're
purely configuration knobs the orchestrator + chat route consult — no
behavior, just numbers + a tuple of allowed increments. A future v1.1 can
move these into a per-child ``policy_json`` column without changing the
extension code (the API is just two integers + a tuple).

NEVER raise these caps without thinking through the parent-control story:
the parent set ``child.session_minutes`` as a soft per-session cap; these
hard server-side caps protect against a runaway kid hammering the extend
endpoint or a UI bug minting infinite extensions.
"""

from __future__ import annotations

# Allowed extension increments in minutes. The kid UI offers these as
# discrete buttons; anything outside this set is rejected with HTTP 400.
EXTENSION_INCREMENTS: tuple[int, ...] = (15, 30, 45)

# Maximum number of times a single session may be extended. After hitting
# this, further /api/chat/extend-session calls return HTTP 400.
MAX_EXTENSIONS_PER_SESSION: int = 3

# Hard ceiling on total session duration (original + all extensions). Two
# hours is plenty for a deeply engaged kid; beyond this we want the kid to
# take a break and come back fresh.
MAX_TOTAL_SESSION_MINUTES: int = 120

# Window (in seconds remaining) during which the orchestrator emits the
# one-shot 5-minute warning. Wider than 5:00 ± 0:00 because the WS only
# checks on user-message tick boundaries; a wider window means we don't
# miss the warning when the kid is silent for a moment.
WARN_5MIN_LOWER_S: int = 270  # 4:30
WARN_5MIN_UPPER_S: int = 330  # 5:30


def is_valid_increment(minutes: int) -> bool:
    """Return ``True`` iff ``minutes`` is one of the allowed extension steps."""
    return minutes in EXTENSION_INCREMENTS


def is_in_warn_window(seconds_remaining: int) -> bool:
    """Return ``True`` iff ``seconds_remaining`` lies in the 5-min warn window."""
    return WARN_5MIN_LOWER_S <= seconds_remaining <= WARN_5MIN_UPPER_S
