"""Pure helper for hashing a device fingerprint.

The frontend posts ``user_agent``, ``screen``, ``tz``, ``lang``. We serialize
those four fields as a canonical JSON array (no whitespace, fixed ordering)
and hash the bytes. JSON's quoting + escaping prevents separator-collision
attacks: ``("A||B", "x", ...)`` cannot collide with ``("A", "B||x", ...)``
because the array brackets and quoting are unambiguous.

Stable-ID handling
------------------
``user_agent`` + ``screen`` + ``tz`` + ``lang`` is enough to dedupe most
"same browser" cases, but it's NOT enough in two real situations:

1. The kid opens the kid URL on a second tab in the SAME browser. Same UA,
   same screen, same tz, same lang -- both tabs hash to the same row.
   Good. (This is the common "React StrictMode double-mount" path.)
2. The kid opens the kid URL after a browser-cache wipe / incognito tab.
   Same UA, same screen, ... -- but they look identical to a brand-new
   browser. The fingerprint hash collides, and we'd hand the second
   browser the first browser's already-approved Device row. Also good
   actually -- the user explicitly wants "same browser = same device".

The remaining failure mode is browsers that mutate one of the four fields
between visits (e.g. a screen-size change, a Chrome auto-update bumping
the UA build number). To make the hash robust to those mutations we
optionally fold in a stable, opaque ``stable_id`` cookie set on the kid
URL's first visit. Pass it as the fifth argument; old call sites that
pass only four arguments still work and produce the legacy hash so
existing approved Device rows keep matching.
"""

from __future__ import annotations

import hashlib
import json


def compute_fingerprint_hash(
    user_agent: str,
    screen: str,
    tz: str,
    lang: str,
    stable_id: str | None = None,
) -> str:
    """Return SHA-256 hex of the device fingerprint.

    Two modes:

    1. ``stable_id is None`` (legacy / cookie-less clients): the four
       volatile browser fields are canonicalised + hashed. Old approved
       Device rows keep matching because the byte layout is unchanged.
    2. ``stable_id`` non-empty: the hash is derived from the stable
       cookie value alone (prefixed with a tag to prevent collisions
       with the legacy mode). Volatile UA / screen / tz drift between
       visits no longer produces a new Device row, fixing the "every
       browser auto-update triggers a new-device OTP" pain.

    Why we drop the volatile fields when a cookie is present: the cookie
    is the canonical "same browser" signal. Mixing in the volatile
    fields would leak their drift back into the hash and defeat the
    whole purpose of the cookie.
    """
    if stable_id:
        canonical = "klc-stable-v1:" + stable_id
    else:
        canonical = json.dumps(
            [user_agent, screen, tz, lang],
            ensure_ascii=False,
            separators=(",", ":"),
        )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
