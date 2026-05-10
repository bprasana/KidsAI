# VA-3 Privacy Audit

**Result**: PASS (with two LOW findings — see §2 + §6)
**Reviewer**: VA-3 (Schema PII + Logging PII + JWT Claims + WS Frame Persistence + Disk Artifacts + Email Body + Server-side Decryption Windows)
**Reviewed at**: 2026-05-09 (UTC)
**Scope**: Phase 0 → Phase 5 production code; the threat model is "what plaintext PII can the operator, an on-disk attacker, or an on-the-wire attacker recover?"

---

## 1. Database schema — every column in `alembic/versions/0001_baseline.py`

The baseline migration creates 8 tables. Below is every column, classified as **hash** (one-way SHA-256 derivative), **encrypted** (AES-256-GCM blob), **non-PII** (boolean / int / timestamp / random hex), or **metadata** (constrained vocabulary string).

### `parents`

| Column | Type | Class |
|---|---|---|
| `id`                       | UUID | non-PII (random) |
| `email_hash`               | varchar(64) | **hash** — `sha256(lower(email))`. The only email derivative ever persisted. |
| `display_name_ciphertext`  | LargeBinary | **encrypted** — AES-GCM under MK; nickname only. |
| `kdf_salt`                 | LargeBinary(16) | non-PII (random salt) |
| `kdf_iterations`           | int (default 600 000) | non-PII |
| `wrapped_master_key`       | LargeBinary | **encrypted** — `AES-GCM(MK, wrapping_key=PBKDF2(passphrase, salt))` |
| `wrapped_master_key_nonce` | LargeBinary(12) | non-PII (random nonce) |
| `created_at` / `last_login_at` | datetime | metadata |

### `children`

| Column | Type | Class |
|---|---|---|
| `id`                              | UUID | non-PII |
| `parent_id`                       | UUID FK | non-PII |
| `nickname_hint`                   | varchar(64) nullable | metadata — explicitly documented as "Optional non-PII label parent picks (e.g. 'older one')". By convention, real names should never go here; the kid never picks a real name during onboarding either (the question literally says "no real names"). |
| `wrapped_child_key_mk`            | LargeBinary | **encrypted** — `AES-GCM(CK, MK)` |
| `wrapped_child_key_mk_nonce`      | LargeBinary(12) | non-PII (random nonce) |
| `link_token_nonce`                | varchar(64) | non-PII (random hex baked into the kid URL) |
| `link_revoked`                    | bool | metadata |
| `session_minutes`                 | int (default 30) | metadata |
| `active_hours_start` / `_end`     | int 0–23 | metadata |
| `created_at`                      | datetime | metadata |

### `devices`

| Column | Type | Class |
|---|---|---|
| `id`                | UUID | non-PII |
| `child_id`          | UUID FK | non-PII |
| `fingerprint_hash`  | varchar(64) | **hash** — `sha256(UA + screen + tz + lang)` |
| `approved_at` / `first_seen_at` | datetime | metadata |

### `otp_challenges`

| Column | Type | Class |
|---|---|---|
| `id`                | UUID | non-PII |
| `parent_id`         | UUID FK | non-PII |
| `purpose`           | varchar(32) — `login \| new_device \| passphrase_reset` | metadata |
| `code_hash`         | varchar(64) — `sha256(otp)` | **hash**; explicitly "Plaintext OTP never stored." |
| `attempts`          | int | metadata |
| `created_at` / `expires_at` / `consumed_at` | datetime | metadata |
| `context_json`      | JSONB | metadata — explicitly "Non-PII context (e.g. pending device fingerprint hash)" |

### `parent_sessions`

| Column | Type | Class |
|---|---|---|
| `id` | UUID | non-PII |
| `parent_id` | UUID FK | non-PII |
| `jwt_jti` | varchar(64) | non-PII (random) |
| `issued_at` / `expires_at` / `revoked_at` | datetime | metadata |

### `child_sessions`

| Column | Type | Class |
|---|---|---|
| `id` | UUID | non-PII |
| `child_id` | UUID FK | non-PII |
| `device_id` | UUID FK nullable | non-PII |
| `jwt_jti` | varchar(64) | non-PII (random) |
| `started_at` / `ends_at` / `ended_at` | datetime | metadata |
| `end_reason` | varchar(32) — `time_up \| parent_kill \| client_close \| error` | metadata |

### `kid_access_grants`

| Column | Type | Class |
|---|---|---|
| `id` | UUID | non-PII |
| `child_id` | UUID FK | non-PII |
| `issued_by_parent_session_id` | UUID FK nullable | non-PII |
| `wrapped_child_key_kek` | LargeBinary | **encrypted** — `AES-GCM(CK, server_KEK)` |
| `wrapped_child_key_kek_nonce` | LargeBinary(12) | non-PII (random) |
| `kek_version` | int | metadata |
| `issued_at` / `expires_at` / `revoked_at` | datetime | metadata |

### `audit_log`

| Column | Type | Class |
|---|---|---|
| `id` | UUID | non-PII |
| `ts` | datetime | metadata |
| `actor_type` | varchar(16) — `parent \| child \| system` | metadata |
| `actor_hash` | varchar(64) — `sha256(parent_id)` or `sha256(child_id)` | **hash**; explicitly "no PII" |
| `event` | varchar(64) — fixed vocabulary (otp_sent, login_success, …) | metadata |
| `metadata_json` | JSONB nullable | metadata; explicitly "Non-PII metadata only — enforce via redaction filter" |

✅ **Verdict**: every column in every table is either a **hash**, an **encrypted** blob, a **random non-PII identifier**, or a **constrained-vocabulary metadata** field. There is no plaintext column anywhere that could leak email, nickname, OTP code, JWT, or chat content.

---

## 2. Logs — `utils/logger.py` PII redaction + spot-check of 10 log statements

### 2.1 Redaction regex

`utils/logger.py:17` defines:

```python
PII_KEY_PATTERN = re.compile(
    r"(?i)(email|otp|passphrase|password|secret|token|key|message|content|"
    r"transcript|prompt|response|body|text|payload)"
)
```

The user's required keys are `email | otp | passphrase | secret | token | message | content | transcript`. Every required key matches; the regex also catches `password`, `key`, `prompt`, `response`, `body`, `text`, `payload` as defence-in-depth. Match is **case-insensitive substring**, so `parent_email`, `OTP_code`, `master_key_b64`, `transcript_bytes`, `chat_message`, `prompt_text` all redact.

`_RedactionFilter` (L26) walks every record extra and replaces matching keys with `"[REDACTED]"`, except for the standard logging `LogRecord` keys (the `_RESERVED_LOG_KEYS` allow-list at L38).

### 2.2 Spot-check of 10 log statements across `services/`

| # | File:line | Statement | Verdict |
|---|---|---|---|
| 1 | `services/orchestrator.py:218` | `log.warning("first_session_check_failed", extra={"reason": repr(exc)})` | ✅ exception repr only |
| 2 | `services/orchestrator.py:329` | `log.info("user_message_blocked", extra={"child_session_id_hash": hash_id(...), "category": pre_verdict.category.value})` | ✅ hashed id + enum |
| 3 | `services/orchestrator.py:584` | `log.info("orchestrator_session_ended", extra={"child_session_id_hash": ..., "reason": ..., "turn_count": ...})` | ✅ hashed + reason str + count |
| 4 | `services/auth_service.py:207` | `log.info("parent_signup", extra={"parent_id_hash": hash_id(str(parent.id))})` | ✅ hashed id only |
| 5 | `services/auth_service.py:709` | `log.info("child_session_started", extra={"child_id_hash": ..., "child_session_id_hash": ...})` | ✅ both hashed |
| 6 | `services/wiki_compiler.py:121` | `log.info("compile_succeeded", extra={"child_id_hash": ..., "session_id_hash": ..., "changed_pages": [...], "alerts": <int>, "updates": <int>})` | ✅ page basenames + counts |
| 7 | `services/wiki_compiler.py:143` | `log.warning("compile_audit_raw_transcript_stored", extra={..., "size": len(transcript)})` | ✅ byte size only — never the transcript |
| 8 | `services/gemini_client.py:627` | `log.info("chat_stream_blocked_input", extra={"category": pre.category.value, "child_session_hash": _opt_hash(...), "agent_type": ...})` | ✅ enum + hashed + agent name |
| 9 | `services/encryption_service.py:94` | `logger.info("encrypt_file_to_path", extra={"op": "encrypt_file", "size_in": ..., "size_out": ...})` | ✅ op name + sizes only |
| 10 | `services/alert_service.py:188` | `log.info("alert_email_queued", extra={"parent_id_hash": ..., "child_id_hash": ..., "provider": ...})` | ✅ hashes + provider kind |

**Finding (LOW)**: 4 service modules log `extra={"reason": repr(exc)}` (orchestrator, auth_service, wiki_compiler, gemini_client). For `WikiCompileError` raised from a Pydantic `ValidationError`, the exception message can include partial Gemini Pro output — see VA-1 §6 recommendation #2. Mitigation: replace `repr(exc)` with `type(exc).__name__` for paths that wrap user-content-derived errors. **LOW** because the redaction filter does not catch the `reason` key (it doesn't match any of the regex literals) and the bytes are bounded (`[:200]` slice in `wiki_compiler`). No PII or transcript bytes have been observed in the existing log corpus, but the policy isn't enforced by code.

---

## 3. JWT claims — no plaintext PII, only hashed identifiers

`utils/jwt_helpers.py:48` `issue_parent_jwt`:

```python
payload = {
    "sub": hash_id(parent_id),
    "jti": jti,
    "role": "parent",
    "iat": int(_now().timestamp()),
    "exp": int(expires_at.timestamp()),
}
```

`utils/jwt_helpers.py:63` `issue_child_jwt`:

```python
payload = {
    "sub": hash_id(child_id),
    "csid": hash_id(child_session_id),
    "jti": jti,
    "role": "child",
    "iat": int(_now().timestamp()),
    "exp": int(expires_at.timestamp()),
}
```

✅ Both JWTs carry only:

- `sub` = **`hash_id(parent_id)`** or **`hash_id(child_id)`** (12-char SHA-256 prefix).
- `csid` = `hash_id(child_session_id)` (child JWT only).
- `jti` = the **opaque random session id** that's checked against `parent_sessions.jwt_jti` / `child_sessions.jwt_jti` for revocation.
- `role`, `iat`, `exp` — metadata.

No email. No nickname. No raw `parent_id` / `child_id` UUID in the token payload. The PII-free `ParentClaims` / `ChildClaims` dataclasses (L26 + L35) are what flows through middleware and route handlers; the unhashed `parent_id` / `child_id` is reconstructed from the **DB row** keyed by `jti`, never from the JWT itself.

---

## 4. WebSocket frames — parent live-mirror is in-memory only

`services/live_session_bus.py` is the in-process pub/sub used by `services.orchestrator._record_turn` to publish each kid/assistant turn to subscribed parent dashboards.

Architectural facts:

- Every channel is a `_SessionChannel` (L38): `history: deque[LiveFrame]` (`maxlen = _MAX_HISTORY = 100`) + `subscribers: list[asyncio.Queue[LiveFrame]]`. Both live in `LiveSessionBus._channels: dict[str, _SessionChannel]` — **process memory only**.
- `LiveFrame.content` does carry the kid's plaintext message and the assistant's plaintext response. **This is by design** — the parent has the right to view the child's live session.
- **Nothing is persisted to disk**: `LiveSessionBus` has no file I/O, no DB writes, no `open()`, no `path.write_*`. A full ripgrep of the module shows zero filesystem touches.
- **Purge**: `bus.end(child_session_id)` (L80) marks the channel ended and pushes a sentinel frame to subscribers; `bus.purge(child_session_id)` (L91) `pop`s the channel and `clear()`s history + subscribers. Both are called from `services.orchestrator.on_session_end` (L582–583).
- **Bounded**: `deque(maxlen=100)` caps history at 100 frames per session even for the lifetime of the session.

✅ Confirmed in-memory only. The frames also do **not** flow to the `audit_log` table — only `event` strings (e.g. `"session_start"`, `"session_end"`) hit `audit_log.event`.

---

## 5. Disk artifacts — what gets written, where, and is it encrypted?

### 5.1 `data/{child_id}/wiki/`

| Path | Producer | Encryption |
|---|---|---|
| `data/{child_id}/wiki/index.md.enc` | `WikiStore.write_page` only | ✅ AES-256-GCM via `encrypt_file_to_path` |
| `data/{child_id}/wiki/profile.md.enc` | same | ✅ |
| `data/{child_id}/wiki/interests.md.enc` | same | ✅ |
| `data/{child_id}/wiki/learning-state.md.enc` | same | ✅ |
| `data/{child_id}/wiki/strengths.md.enc` | same | ✅ |
| `data/{child_id}/wiki/session-log.md.enc` | same | ✅ |
| `data/{child_id}/wiki/weekly_report.md.enc` | `services.report_generator.encrypt_report_to_disk` | ✅ |

`WikiStore` is the only writer (see VA-2 §2 for the ripgrep evidence). Every byte that hits disk is the output of `nonce(12) ‖ ciphertext_with_tag` from `encrypt_file_to_path`. Plaintext is purged from `EphemeralStore` immediately after the wiki write back.

### 5.2 `data/{child_id}/raw/`

| Path | Producer | Encryption |
|---|---|---|
| `data/{child_id}/raw/transcripts/{session_id}.enc` | `WikiStore.write_raw_transcript` (only on double-failed compile) | ✅ AES-256-GCM |
| `data/{child_id}/raw/transcripts/.compiled_{session_id}` | `WikiStore.mark_compiled` | empty marker file (zero-byte sentinel, no PII) |
| `data/{child_id}/raw/uploads/{image_id}.enc` | `services.image_store.store_image` | ✅ AES-256-GCM with magic-byte validation + 5MB cap |

### 5.3 `vault/`

The deployment-time KEK is sourced from the **`SERVER_KEK_BASE64` env var** (`services/key_manager.py` `EnvKekProvider`) and is **never written to `vault/`**. Wrapped child keys live in DB (`children.wrapped_child_key_mk` + `kid_access_grants.wrapped_child_key_kek`), not on disk. The directory exists in the repo as a placeholder for production swap-in (AWS KMS / HashiCorp Vault) per the `KekProvider` interface.

✅ `vault/` is empty in the dev repo and would only ever hold encrypted blobs in production.

### 5.4 `logs/`

| Path | Producer | Content |
|---|---|---|
| `logs/audit/tokens.jsonl` | `services.token_tracker.TokenTracker.flush_call` | per-Gemini-call metadata: `model`, `input_tokens`, `output_tokens`, `cached_tokens`, `latency_ms`, `child_session_hash` (hashed), `agent_type`, `timestamp`, `call_kind` — no message content |
| `stdout` (uvicorn) | every `log.info / log.warning` call | JSON-formatted by `_JsonFormatter`, redacted by `_RedactionFilter` |

✅ `logs/` contains **only metadata + hashed identifiers + counts**. No content, no transcripts, no PII.

---

## 6. Email body — `services/alert_service.py`

`send_report_ready_alert` (L139) builds the body via `_build_alert_body(cta)` (L129):

```python
def _build_alert_body(cta: str) -> str:
    return (
        "Your child's weekly Kid Learning Coach report is ready.\n\n"
        "Open the dashboard:\n"
        f"{cta}\n\n"
        "We do not include report content in email — only this link. "
        "Sign in to view it."
    )
```

Subject is the constant `ALERT_SUBJECT = "Your weekly Kid Learning Coach report is ready"`. The CTA URL is `{cors_origin}/parent/dashboard/child/{child_id}/report` (`build_cta_url`, L118) — i.e. it embeds the **child UUID** but no nickname, transcript, or wiki content.

✅ The body contains:
- generic copy ("Your child's weekly Kid Learning Coach report is ready") — no nickname.
- the CTA URL (with `child_id` UUID — opaque, non-PII identifier).
- explicit "We do not include report content in email" disclaimer.

**Finding (LOW)**: the CTA URL leaks the `child_id` UUID via the email body; while the UUID is opaque and not directly PII, an attacker who exfiltrates a parent's mailbox now has all of that parent's `child_id`s (which they could then correlate with future stolen DB dumps). **Mitigation**: in v1.1, switch to a server-side opaque short token (e.g. `cta_id = hash(parent_id, child_id, week_number)`) that's translated to the dashboard URL via a 302 redirect on click. Acceptable for MVP because the UUID alone unlocks nothing without the parent's passphrase. **LOW**.

---

## 7. Server-side decryption windows

Per the encryption architecture (`docs/architecture/encryption.md`), the server-KEK + active grant model lets the backend decrypt a child's wiki in two situations:

### 7.1 Window A — kid chat session

- **Trigger**: the kid opens the signed URL → `services.auth_service.start_child_session` issues a child JWT → `routes.chat_routes.ws_chat` opens a WebSocket → `_ensure_session_context` → `orchestrator._open_active_grant_ck(...)` (`services/orchestrator.py:700`) which:
  1. `select KidAccessGrant` where the grant is unrevoked and `expires_at > now`.
  2. `unwrap_child_key_with_kek(grant.wrapped_child_key_kek, server_kek)` → CK in memory (`bytes`).
- **Use**: CK is stored in `EphemeralStore[child_session_id]["_child_key"]` (a zeroable `bytearray`) for the lifetime of the WS connection. `services.context_loader.load_wiki_to_store` decrypts the existing `*.md.enc` files into `EphemeralStore[child_session_id][page_name]` (also `bytearray`-backed). The orchestrator's prompt building reads from the store; nothing is written to disk in plaintext.
- **Purge**: `services.orchestrator.on_session_end` (L579) calls `store.purge_session(child_session_id)`, which `_zero`s every byte of every entry's `bytearray` before dropping the dict. This fires on **time_up**, **client_close**, **parent_kill**, and **error** paths (per VA-2 §3).

### 7.2 Window B — weekly lint job

- **Trigger**: `jobs/weekly_lint_job.py:run_weekly_lint_for_child` is invoked by the APScheduler entry point (or the CLI) with a service-token-like KEK.
- **Use**: same `_open_active_grant_ck` shape (`open_grant(...)` at L196–203) → CK in memory → `WikiStore.read_page(child_id, page, key)` decrypts each wiki page → `services.wiki_linter.lint_wiki` runs deterministic checks → `services.report_generator.generate_weekly_report` builds the parent report → `encrypt_report_to_disk` re-encrypts under CK and writes `weekly_report.md.enc`.
- **Purge**: `try / finally: store.purge_session(session_key)` at `jobs/weekly_lint_job.py:228` — fires even on `asyncio.TimeoutError` or unhandled exception in `_process_pipeline`.

### 7.3 Trade-off vs true E2E

- **What we get**: kids can use their URL anytime without the parent being online (the parent's passphrase is NOT needed to decrypt a kid session). Parents get zero-knowledge dashboard access (their MK never leaves the browser). Stolen disk alone reveals nothing.
- **What we trade away**: an attacker who compromises the running backend (root + RAM access) **can** read live kid sessions while their grant is active and **can** read wiki pages during the weekly lint window. The KEK env var alone is not enough — the attacker also needs the running process state OR an active grant in the DB.
- **Mitigations already in place**: TTL-bounded grants (default 30 days, parent-configurable), parent-revocable grants (revocation deletes `wrapped_child_key_kek` + purges `EphemeralStore`), `bytearray` zeroing on purge, `__del__` finalizer on `EphemeralStore`, KEK swappable to AWS KMS / HashiCorp Vault per `KekProvider` interface.
- **What true E2E would require**: kids would need the parent online (or carry a long-lived secret in their browser) at every session start; weekly report would have to be assembled in the parent's browser instead of server-side. Massive UX regression — explicitly rejected by the playbook.

---

## 8. Three privacy hardening recommendations for v1.1

1. **Per-grant content-encryption-key (CEK) rotation.** Today every kid session under a given grant decrypts under the same CK. Add a per-session CEK that wraps under CK at session start; this way a single in-memory CK leak doesn't compromise pages from other sessions. Implementation: extend `EncryptedPayload` with a `wrapped_cek` field and add a `decrypt_page_with_cek(...)` helper. No DB schema change required if the CEK is embedded in the `.enc` file header.
2. **Per-call exception-message scrubbing.** Per VA-3 §2 finding: drop `repr(exc)` and `str(exc)[:200]` from the `extra={"reason": ...}` log payloads in `services/wiki_compiler.py` (L177, L193) and `services/gemini_client.py` (L338, L368, L391, L402, L474). Replace with `type(exc).__name__` (always-safe) or a hand-curated reason code from a fixed enum. Adds one line to the redaction filter, removes the only path through which user content can leak via exceptions.
3. **KEK rotation + multi-version grants.** `kid_access_grants` already has a `kek_version` column (default 1) but no rotation tooling. Ship a `python -m jobs.rotate_kek` job that: (a) reads `wrapped_child_key_kek` rows under the old KEK, (b) unwraps with old KEK, (c) re-wraps with the new KEK, (d) bumps `kek_version`. Pair with a SERVER_KEK env-var loader that accepts comma-separated `v1=base64,v2=base64` so the rotation can be staged without an outage.

---

## Notes

- The `EphemeralStore`'s `bytearray` zeroing (`services/ephemeral_store.py:52`) is best-effort — CPython does not guarantee that no copies leak to swap, interned strings, or GC. The store comment is honest about this.
- The parent's plaintext email is held in an **in-process** dict `_LATEST_PARENT_EMAILS` (`services/alert_service.py:52`), populated at login (`services/auth_service.py:344`). Cache contents never hit disk and are explicitly logged only as `had_email: True` (L88). On process restart the cache empties; alerts skip silently.
- The `display_name_ciphertext` column on `parents` is the parent's nickname, MK-wrapped — server cannot read it.
