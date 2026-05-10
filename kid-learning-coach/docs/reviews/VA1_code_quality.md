# VA-1 Code Quality Review

**Result**: PASS (with minor warnings — see §6)
**Reviewer**: VA-1 (Code Quality + Type Safety + Coverage + Function/Class Size + PII-in-Logs)
**Reviewed at**: 2026-05-09 (UTC)
**Scope**: Phase 0 → Phase 5 production code (47 backend `.py` source files + frontend TS/TSX). Phase 6 integration / E2E tests are out of scope for this review.

---

## 1. Type safety

### 1.1 Backend — `mypy --strict`

```bash
cd backend && source .venv/bin/activate && mypy --strict .
```

**Output (final, after the fixes in §7):**

```
Success: no issues found in 47 source files
```

mypy is configured in `backend/pyproject.toml` with `strict = true`, `python_version = "3.11"`, and excludes `alembic/` and `tests/`. All 47 production `.py` files pass `--strict`. Notable strict requirements that already pass: no implicit `Any`, all function signatures annotated, no untyped decorators, no untyped calls, no `Optional`-without-`= None`, full generic params on `dict`/`list`/`set`, etc.

### 1.2 Frontend — `tsc --noEmit`

```bash
cd frontend && npx tsc --noEmit
```

**Output:**

```
(no output — exit code 0)
```

`frontend/tsconfig.json` enables `strict: true`, `noUnusedLocals`, `noUnusedParameters`, `noFallthroughCasesInSwitch`. No errors.

---

## 2. Lint

### 2.1 Backend — `ruff check .`

`backend/pyproject.toml` selects rule packs `E, F, W, I, B, UP` and now ignores `E501`, `B008` (FastAPI's `Depends(...)` is the documented default-argument pattern), `UP042` (changing to `enum.StrEnum` would silently change `str(member)` semantics), plus a tests-only ignore for `B017`.

**Output (final, after the fixes in §7):**

```
All checks passed!
```

Pre-fix breakdown (72 errors found):

| Code  | Count | Disposition |
|-------|------:|-------------|
| `B008`  | 36 | Ignored globally (FastAPI `Depends` pattern). |
| `F401`  | 11 | Auto-fixed (unused imports removed). |
| `I001`  | 10 | Auto-fixed (`ruff --fix` re-sorted imports). |
| `UP017` |  7 | Auto-fixed (`datetime.timezone.utc` → `datetime.UTC`). |
| `B017`  |  3 | Ignored under `tests/*` (broad `pytest.raises(Exception)` for WS reject paths where exception type varies across `httpx`/`starlette` versions). |
| `UP041` |  2 | Auto-fixed (`asyncio.TimeoutError` → built-in `TimeoutError`). |
| `B033`  |  1 | Auto-fixed (duplicate `"their"` removed from `_STOPWORDS` set in `services/wiki_linter.py`). |
| `B904`  |  1 | Manually fixed in `routes/dashboard_routes.py:67` (`raise … from exc`). |
| `UP042` |  1 | Ignored globally (behavior-changing). |

### 2.2 Frontend — `npx tsc --noEmit` / `npm run lint`

The frontend repo does not configure `eslint` (per `frontend/package.json` the `lint` script is aliased to `tsc --noEmit`). `npm run lint` and `npx tsc --noEmit` both exit 0 with no output. ESLint is a recommended v1.1 addition (see §6).

---

## 3. Test coverage

```bash
cd backend && source .venv/bin/activate && pytest tests/unit -q --cov=. --cov-report=term-missing 2>&1 | tail -50
```

**Summary line:** `273 passed in 5.18s` — all 273 backend unit tests pass.
**Overall coverage (statements):** **86 %** (TOTAL = 6648 statements, 942 missed). Production-code-only is higher; the dilution comes from test files + the dev-only `routes/dev_routes.py`.

### Modules under 80 % (worst → best)

| Module | Cov | Why it's low | Will be covered by |
|---|---:|---|---|
| `routes/dashboard_routes.py` | 35 % | All HTTP / WS handlers — only the MVP smoke tests hit them. | TA-2 (integration) + TA-3 (E2E Playwright). |
| `routes/auth_routes.py`      | 49 % | Same — most paths exercised by integration tests, not unit tests. | TA-2. |
| `middleware/session_clock.py`| 55 % | The clock-expiry branch only fires in a real timeline. | TA-3 (uses `/dev/fast-forward`). |
| `utils/db.py`                | 57 % | The async sessionmaker only runs against real Postgres. | TA-2 (docker-postgres). |
| `routes/chat_routes.py`      | 67 % | WS frame-loop branches only fire in WS-driven tests. | TA-2 + TA-3. |
| `services/live_session_bus.py` | 67 % | `subscribe()` is async-iterator territory. | TA-2 (parent-mirror WS). |
| `services/gemini_client.py`  | 73 % | Streaming + retry + safety-regen paths covered by `MockGeminiTransport`; the `GoogleGenAITransport` branch is only exercised in real-API smoke tests. | Manual smoke. |
| `middleware/auth_middleware.py` | 75 % | Some 401 branches only hit via TestClient with a real WS handshake. | TA-2. |
| `services/email_service.py`  | 76 % | The real `GmailSmtpProvider` branch is not unit-tested (network-bound). | Manual smoke. |

All other modules sit at **80 %+**, with **27 modules at 95 %+** and **15 modules at 100 %**. The crypto core (`encryption_service.py` 100 %, `key_manager.py` 95 %, `ephemeral_store.py` 98 %), the wiki pipeline (`wiki_store.py` 100 %, `wiki_compiler.py` 95 %, `wiki_linter.py` 97 %), and the conversation core (`conversation_manager.py` 98 %, `agent_router.py` 98 %, `safety_filter.py` 100 %) are all in great shape.

---

## 4. Function / class size compliance

The playbook caps functions at ≤ 50 lines and classes at ≤ 200 lines. AST scan of `backend/services/*.py` and `backend/routes/*.py`:

| File:line | Symbol | Lines | Verdict |
|---|---|---:|---|
| `services/alert_service.py:139` | `send_report_ready_alert` | 58 | LOW. The body is mostly the `extra={...}` payload for the two log statements + the captured-alert dataclass instantiation. Splitting would just move the payload into a helper without improving clarity. |
| `services/auth_service.py:220`  | `request_otp`             | 55 | LOW. Five guard clauses (rate limit, idempotency, OTP gen, persistence, audit). Each guard is one concept; extracting would lose locality. |
| `services/auth_service.py:292`  | `verify_otp`              | 59 | LOW. Same shape: lockout check, challenge lookup, code compare (incl. `attempts++` on miss), audit log, and the post-success email-cache hop. The post-success block (lines 339–349) could move to `_after_login_success(parent, email)`; **non-blocking nit**. |
| `services/gemini_client.py:512` | `class GeminiClient`      | 310 | LOW. The class is the public façade: `__init__`, `chat_stream` (+3 helpers), `compile`, `lint`, `classify_safety` (+2 helpers), one cache helper, one retry helper. Splitting it into multiple classes would fragment the call site without a real cohesion win — every method shares the same `_transport`, `_tracker`, `_cache`, and config state. **Recommend** splitting `_stream_with_post_filter` and the retry decorator out into module-level helpers in v1.1 to drop the class to ~200 lines. |
| `services/gemini_client.py:646` | `_stream_with_post_filter`| 51 | LOW (one over). The body is the streaming loop + post-filter regen + safety classify. |
| `services/report_generator.py:158` | `report_response_schema` | 74 | LOW. This is a single static `dict` literal that defines the JSON Schema for Gemini Pro structured output. Splitting it would just move declarative data into another file. |
| `services/wiki_compiler.py:76`  | `compile_session`         | 56 | LOW. The body is the public pipeline (idempotence guard → empty-transcript guard → run with retry → apply → mark → log). Splitting would lose the "one place to read the whole pipeline" property. |
| `routes/chat_routes.py:107`     | `ws_chat`                 | 56 | LOW. The body is: extract subprotocol JWT → validate role → validate DB session row → accept WS → ensure session ctx → onboarding kick-off → loop → finally with `on_session_end`. Already factored — `_ws_loop`, `_dispatch_frame`, `_ensure_session_context`, `_emit_first_onboarding`, `_extract_subprotocol_jwt` are all separate helpers. |
| `routes/dashboard_routes.py:349` | `parent_live_mirror`     | 65 | MEDIUM. The body inlines the child-belongs-to-parent authorization check, which is non-trivial. **Recommend** extracting `_authorize_parent_for_session(claims, child_session_id, db)` for clarity and to make the auth path independently testable. (See §6 recommendation #1.) |

**Verdict:** 8 LOW + 1 MEDIUM. None of these are FAIL-grade — total findings well under the playbook's "3+ MEDIUM = FAIL" threshold.

---

## 5. Logging / PII spot-check

The logger (`backend/utils/logger.py`) ships a `_RedactionFilter` that masks any record-extra whose key matches `(?i)(email|otp|passphrase|password|secret|token|key|message|content|transcript|prompt|response|body|text|payload)`. It also forces JSON output via `_JsonFormatter`. Both are wired by `configure()`, which is called by `get_logger()` at first import.

### Spot-check (5 random log calls each in the requested 3 services)

#### `services/orchestrator.py`

1. **L218** `log.warning("first_session_check_failed", extra={"reason": repr(exc)})` — only the `repr(exc)` of a SQLAlchemy/HTTP exception. No content.
2. **L276** `log.info("orchestrator_session_started", extra={"child_id_hash": hash_id(...), "child_session_id_hash": hash_id(...), "is_first_session": is_first})` — hashed IDs only.
3. **L329** `log.info("user_message_blocked", extra={"child_session_id_hash": hash_id(...), "category": pre_verdict.category.value})` — hashed session id + the category enum value (e.g. `"pii_detected"`). The blocked **message itself is not logged**.
4. **L398** `log.info("agent_switched", extra={"child_session_id_hash": ..., "from_agent": ..., "to_agent": ...})` — hashed session id + agent file basenames.
5. **L584** `log.info("orchestrator_session_ended", extra={"child_session_id_hash": ..., "reason": ..., "turn_count": ...})` — hashed session id + reason string + turn count integer.

✅ No PII / no message content / no transcript bytes.

#### `services/auth_service.py`

1. **L207** `log.info("parent_signup", extra={"parent_id_hash": hash_id(str(parent.id))})` — hashed parent id only.
2. **L346** `log.warning("parent_email_cache_failed", extra={"parent_id_hash": hash_id(...), "reason": repr(exc)[:120]})` — hashed parent id + truncated exception repr.
3. **L668** `log.info("new_device_otp_dispatch", extra={"parent_id_hash": ..., "child_id_hash": ...})` — both hashed; OTP code itself never logged.
4. **L709** `log.info("child_session_started", extra={"child_id_hash": ..., "child_session_id_hash": ...})` — hashed only.
5. **L175** `log.warning("child_session_callback_error", extra={"reason": repr(exc)})` — exception repr only; no JWT or key bytes.

✅ No email, no OTP, no JWT material, no PII.

#### `services/wiki_compiler.py`

1. **L94** `log.info("compile_skip_already_done", extra={"child_id_hash": ..., "session_id_hash": ...})` — hashed only.
2. **L121** `log.info("compile_succeeded", extra={"child_id_hash": ..., "session_id_hash": ..., "changed_pages": [...], "alerts": <int>, "updates": <int>})` — page basenames are not PII; counts are metadata.
3. **L143** `log.warning("compile_audit_raw_transcript_stored", extra={"child_id_hash": ..., "session_id_hash": ..., "size": <int>})` — only the **byte size** of the transcript is logged. Never the transcript itself.
4. **L173** `log.warning("compile_first_attempt_invalid", extra={"session_id_hash": ..., "reason": str(first_exc)[:200]})` — the `WikiCompileError` message is the schema-validation error from Pydantic; this can incidentally include parts of malformed Gemini output. **MEDIUM** finding — see §6.
5. **L188** `log.warning("compile_failed_after_retry", extra={"child_id_hash": ..., "session_id_hash": ..., "reason": str(second_exc)[:200]})` — same as above.

✅ Mostly hashed-only. ⚠️ One MEDIUM finding: `compile_first_attempt_invalid` / `compile_failed_after_retry` log a 200-char prefix of the validation exception message, which on a malformed-but-non-empty Gemini response could include excerpts of the model's output. Recommend either dropping the `reason` field entirely or capping it to the exception **class name**. See §6 recommendation #2.

---

## 6. Three improvement recommendations

1. **Refactor `parent_live_mirror` (`routes/dashboard_routes.py:349`).** Extract the child-belongs-to-parent authorization check into a reusable helper (`_authorize_parent_for_session`) so it becomes independently unit-testable and the WS handler drops back under 50 lines. The current inline `if … or … else: # JWT contains hashed parent id; do safer check by querying the DB:` flow is the only place in the codebase where authorization logic is intermixed with WS handshake.
2. **Tighten exception-message logging in the wiki compiler.** Replace `"reason": str(first_exc)[:200]` and `"reason": str(second_exc)[:200]` (`services/wiki_compiler.py` L177 + L193) with `"reason": type(first_exc).__name__` (or any other PII-free identifier). The current truncation is best-effort — a malformed Gemini Pro response could leak partial transcript content into the audit log via a `ValidationError`'s message.
3. **Add a frontend ESLint config.** `frontend/package.json` has no `eslint` dependency or config; the `npm run lint` script is just `tsc --noEmit`. Adding `@typescript-eslint/recommended` + `eslint-plugin-react-hooks` would catch React-specific issues (missing dependency arrays, conditional hook calls, etc.) that TypeScript won't. Low risk to add, big quality upside.

---

## 7. Fixes applied during this review

All fixes are small, narrowly-scoped, and behavior-preserving.

| File | Change |
|---|---|
| `backend/pyproject.toml` | Add `B008` and `UP042` to `tool.ruff.lint.ignore`; add `tests/* → B017` per-file ignore. |
| `backend/services/wiki_linter.py` | Auto-fix: removed duplicate `"their"` from the `_STOPWORDS` frozenset. |
| `backend/routes/dashboard_routes.py:67` | Manual fix: `raise HTTPException(...)` → `raise HTTPException(...) from exc` in `_load_child_or_404`. |
| `backend/tests/unit/test_dev_routes.py` | Replace `@example.test` with `@example.com` (3 occurrences). The `email-validator` dependency now rejects RFC-2606 reserved TLDs; this is purely a test-data adjustment, no production behavior change. |
| All other auto-fixes via `ruff check . --fix` | 40 auto-fixes total: `F401` unused imports, `I001` import order, `UP017` `datetime.UTC` alias, `UP041` `asyncio.TimeoutError` → `TimeoutError`. Touched `alembic/env.py`, `alembic/versions/0001_baseline.py`, `main.py`, `services/*`, `routes/*`, `tests/unit/*`, `tests/integration/test_0[2-4]*.py`, `tests/conftest.py`, `utils/logger.py`, and `jobs/weekly_lint_job.py`. |

### Before / after

| Gate | Before | After |
|---|---|---|
| `mypy --strict .` | `Success: no issues found in 47 source files` | `Success: no issues found in 47 source files` |
| `ruff check .`    | `Found 72 errors. [*] 31 fixable` | `All checks passed!` |
| `pytest tests/unit -q` | `3 failed, 270 passed` (`test_dev_routes.py` × 3 — pre-existing, unrelated to ruff) | `273 passed in 4.34s` |
| `npx tsc --noEmit` | `(no output — exit 0)` | `(no output — exit 0)` |
| `npm run test`     | `Test Files 15 passed (15) | Tests 61 passed (61)` | `Test Files 15 passed (15) | Tests 61 passed (61)` |
