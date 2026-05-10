# VA-2 Architecture Compliance Review

**Result**: PASS (with one MEDIUM finding — see §1.3)
**Reviewer**: VA-2 (Module Isolation + Encryption Boundary + EphemeralStore Lifecycle + DAG Dependencies + WebSocket Auth)
**Reviewed at**: 2026-05-09 (UTC)
**Scope**: All Phase 0 → Phase 5 production code (`backend/{routes,services,middleware,models,jobs,utils}/*.py` + `frontend/src/**`).

---

## 1. Module isolation

The playbook implies a layered architecture: `routes → middleware/services → models/utils`, with `services` not knowing about `routes` and `middleware` not pulling in domain services directly. I checked every `^from {layer}.` import in the production code with ripgrep.

### 1.1 `routes/*` may import `middleware`, `services`, `models`, `utils` only — NOT other routes ✅

```bash
rg -n '^from (services|routes|middleware|models|jobs)\.|^import (services|routes|middleware|models|jobs)\.' backend/routes
```

Result (all 4 routers): every cross-package import is into `middleware.*`, `models.*`, or `services.*`. **No route imports another route.** Authoritative listing:

| Route file | Cross-package imports |
|---|---|
| `routes/auth_routes.py`     | `middleware.auth_middleware`, `models.auth_models`, `services.auth_service`, `services.email_service` |
| `routes/chat_routes.py`     | `middleware.auth_middleware`, `middleware.session_clock`, `services.{auth_service, orchestrator, ephemeral_store, image_store}` |
| `routes/dashboard_routes.py`| `middleware.auth_middleware`, `models.{dashboard_models, db_models}`, `services.{live_session_bus, wiki_store, encryption_service}` |
| `routes/dev_routes.py`      | `models.db_models`, `services.email_service` |

### 1.2 `services/*` may import `services`, `models`, `middleware` (for shared dataclasses), `utils` — NOT `routes` ✅

```bash
rg -n '^from (services|routes|middleware|models|jobs)\.' backend/services
```

Result: 25 cross-package import lines across 12 service modules. **Zero service imports a route.** The most "exposed" module — `services/auth_service.py` — only reaches into `middleware.device_fingerprint` (a pure function) and `models.{auth_models, db_models}`. `services/orchestrator.py` reaches into `models.db_models` (for `ChildSession`, `KidAccessGrant`) and various sibling services. All within layer.

### 1.3 `middleware/*` should NOT import `services` (except via FastAPI `Depends`) — **MEDIUM**

Result:

| Middleware file | Imports |
|---|---|
| `middleware/auth_middleware.py` | `services.auth_service` (uses `get_parent_session_by_jti` + `get_child_session_by_jti`) |
| `middleware/device_fingerprint.py` | (none — pure utility) |
| `middleware/session_clock.py`   | `models.db_models` (only — no service imports) |

`middleware/auth_middleware.py:15` directly imports two query helpers from `services.auth_service`. Strictly read, this violates the "middleware should not import services" rule. In practice the imports are pure DB read helpers (no business-logic side effects) and the alternative — duplicating two `select(...)` queries inline — would be worse. Two reasonable mitigations:

- **Mitigation A (smaller)**: keep the imports but rename them to make the boundary explicit, e.g. move both helpers to `services/auth_queries.py` (a sibling read-only module with no business logic).
- **Mitigation B (bigger)**: introduce a `services/sessions.py` "policy" module that owns both auth-session lookups; middleware imports only that.

**Severity**: MEDIUM (one violation, narrow surface area, well-isolated functions). Not FAIL-grade.

### 1.4 `frontend/src/components/**` should expose only public exports

Spot-check of the largest cross-component import sites:

- `Dashboard/ParentDashboard.tsx` imports the **default** export of `ChildOverview`, `Settings`, `WeeklyReport`, `CreateChildForm`, `AlertsFeed`. No `import { somePrivateState } from "./ChildOverview"` style.
- `Dashboard/ChildOverview.tsx` imports `KillSwitch`, `KidAccessGrants`, `AlertsFeed`, `LiveChatView` — all defaults.
- `Auth/ParentLogin.tsx` imports `styles from "../Dashboard/dashboard.module.css"` — a CSS module, the canonical shared-style pattern (not a component internal).

✅ No improper deep-imports detected.

---

## 2. Encryption boundary — wiki writes go through `WikiStore.write_page()`

```bash
rg -n '\.write_text\(|\.write_bytes\(|open\([^)]*[\"\'](w|wb|a|ab)[\"\']' backend
```

Project-only matches (excluding `.venv`):

| Path | Caller | Verdict |
|---|---|---|
| `services/encryption_service.py:92` | `tmp.write_bytes(blob)` inside `encrypt_file_to_path` — writes the **encrypted** `nonce ‖ ciphertext_with_tag` blob via an atomic `os.replace`. | ✅ Encryption boundary itself; only the encrypted bytes hit disk. |
| `services/token_tracker.py:122`     | `path.open("a", encoding="utf-8")` for `logs/audit/tokens.jsonl` — metadata only (model, token counts, hashed `child_id`). | ✅ Not a wiki path. |
| `tests/unit/test_*` — 3 hits | Test fixtures writing fake template/prompt files. | ✅ Test scope. |

`services/wiki_store.py` is the **only** module that writes to `data/{child_id}/wiki/*`, and every write goes through `encrypt_file_to_path()` → `encrypt_bytes()` (AES-256-GCM with a fresh `os.urandom(12)` nonce) before any byte hits disk. The same applies to `data/{child_id}/raw/transcripts/*` (the failed-compile fallback path) — also routed through `WikiStore.write_raw_transcript()`.

✅ **Zero direct `.write_text` / `.write_bytes` to wiki paths** anywhere in the codebase.

---

## 3. `EphemeralStore.purge_session` lifecycle

`EphemeralStore` holds the in-memory plaintext (Child Keys + decrypted wiki text) per `child_session_id`. The store is purged in four contexts in production code, plus an auto-expiry housekeeper:

| Call site | Code reference | Notes |
|---|---|---|
| `services/orchestrator.py:579` | `store.purge_session(child_session_id)` inside `on_session_end`. | Always-runs path: this is invoked after `_maybe_compile`, `write_wiki_from_store`, `_update_db_session_end` — each of those is wrapped in `try/except`, so `purge_session` is reached even on partial failure. |
| `jobs/weekly_lint_job.py:228`  | `finally: store.purge_session(session_key)` inside `run_weekly_lint_for_child`. | `try/except/finally` around the whole `_process_pipeline` ensures purge fires even on `asyncio.TimeoutError`. |
| `services/wiki_compiler.py` (transitive) | `apply_compile_result_to_store` mutates the store in place; the orchestrator's `on_session_end` is the one that purges. | ✅ As-designed — compiler doesn't own the store. |
| `services/ephemeral_store.py:159` `__del__` | Best-effort interpreter-shutdown finalizer. | Belt-and-suspenders. |
| `services/ephemeral_store.py:139` `purge_expired` | TTL housekeeper (default `session_minutes * 60 + 60s`); auto-fires on every `put`/`get`/`keys`. | Catch-all for any leaked sessions. |

### 3.1 WebSocket error / exception paths in `chat_routes.py` — ✅ purge IS reached

`routes/chat_routes.py` `ws_chat` is the only WS handler that creates a session context. Its `try / finally` (L146–162):

```python
try:
    closed = await _ws_loop(websocket, child_claims, emit, db)
finally:
    if (
        not closed
        and orchestrator.get_session(child_claims.child_session_id) is not None
    ):
        try:
            await orchestrator.on_session_end(
                child_claims.child_session_id, "client_close", db
            )
        except Exception as exc:
            log.warning("ws_close_orchestrator_fail", extra={"reason": repr(exc)})
    try:
        await websocket.close()
    except Exception:
        pass
```

`orchestrator.on_session_end` always reaches `store.purge_session` (lines 560–579: each preceding step is wrapped in its own `try/except`). The WS handler's outer `try/except Exception as exc` swallows any `on_session_end` failure — a partial-purge in that case would leak plaintext bytes into RAM until the TTL housekeeper fires.

**Verdict**: purge is invoked on every reachable error path (`WebSocketDisconnect`, `JSONDecodeError`, `_dispatch_frame` exceptions, time-up). The only residual case — `on_session_end` itself raising — is bounded by the EphemeralStore TTL (default 31 minutes). **LOW** finding (no FAIL).

### 3.2 Other WS / route handlers

- `routes/dashboard_routes.py` `parent_live_mirror` is a **read-only mirror** that subscribes to the bus. It never writes to `EphemeralStore`, so there is nothing to purge there.
- `routes/chat_routes.py` `upload_image` opens an active grant on cache miss and stores the CK back into `EphemeralStore` (L98). The CK is then purged when the kid's WS handler eventually calls `on_session_end`. ✅ correct.

---

## 4. Build order vs DAG (informational)

The playbook DAG is:

```
Phase 1 || DA-3 (Auth)              + DA-4 (Encryption)
Phase 2 || DA-6 (Gemini AI Layer)   + DA-1 (Chat UI)
Phase 3   DA-5 (Orchestrator)         depends on DA-4, DA-6
Phase 4 || DA-7 (Wiki Compiler)     + DA-2 (Parent Dashboard)
                                      depends on DA-5, DA-4
Phase 5   DA-8 (Lint & Reporting)     depends on DA-7
```

The actual import graph (from §1) confirms:

- `services/orchestrator.py` (DA-5) imports `services/encryption_service.py` (DA-4 transitively via `context_loader`/`wiki_store`) and `services/gemini_client.py` (DA-6). ✅ DA-5 depends on DA-4 + DA-6.
- `services/wiki_compiler.py` (DA-7) imports `services/wiki_store.py` (which imports `encryption_service`) and `services/gemini_client.py`. ✅ DA-7 depends on DA-4 + DA-5/DA-6.
- `services/wiki_linter.py` + `services/report_generator.py` + `services/alert_service.py` + `jobs/weekly_lint_job.py` (all DA-8) import `services/wiki_store.py` (DA-7) + `services/gemini_client.py` (DA-6). ✅ DA-8 depends on DA-7.
- The frontend dashboard (DA-2) consumes the API endpoints exposed by DA-5/DA-7 — no circular cross-layer import.

✅ Build order matches the playbook DAG.

---

## 5. WebSocket authentication — both kid + parent live-mirror

### 5.1 Kid chat WS — `chat_routes.ws_chat` ✅

```python
WS_BEARER_PREFIX = "bearer."
...
token, accepted_subprotocol = _extract_subprotocol_jwt(websocket)
if token is None or accepted_subprotocol is None:
    await websocket.close(code=WS_CLOSE_INVALID_TOKEN)
    return
try:
    claims_dict = decode_jwt(token, "child")
except JwtValidationError:
    await websocket.close(code=WS_CLOSE_INVALID_TOKEN)
    return
sess_row = await auth_service.get_child_session_by_jti(claims_dict["jti"], db)
if sess_row is None or sess_row.ended_at is not None:
    await websocket.close(code=WS_CLOSE_INVALID_TOKEN)
    return
if sess_row.ends_at <= _now():
    await websocket.close(code=WS_CLOSE_TIME_UP)
    return
...
await websocket.accept(subprotocol=accepted_subprotocol)
```

`_extract_subprotocol_jwt` walks `websocket.scope["subprotocols"]` for an entry beginning with `bearer.`, then strips the prefix. `decode_jwt(token, "child")` enforces the `role == "child"` claim (`utils/jwt_helpers.py:95`). The DB row is then re-checked for `ended_at is None` and `ends_at > now` — i.e. the JWT's `jti` MUST match an unrevoked unended session. ✅ Conforms to the spec.

### 5.2 Parent live-mirror WS — `dashboard_routes.parent_live_mirror` ✅ (with one caveat)

```python
subprotocols = websocket.headers.get("sec-websocket-protocol", "").split(",")
bearer_proto = next((p.strip() for p in subprotocols if p.strip().startswith("bearer.")), None)
if bearer_proto is None:
    await websocket.close(code=4401); return
token = bearer_proto.removeprefix("bearer.").strip()
try:
    claims = decode_jwt(token, "parent")
except JwtValidationError:
    await websocket.close(code=4401); return
await websocket.accept(subprotocol=bearer_proto)
```

The handler then performs a session lookup (`select(ChildSession, Child) where ChildSession.id == sess_uuid`) and authorizes by **looking up the parent session row by `jti`** and matching `ParentSession.parent_id == Child.parent_id` (L389–395). This means the JWT IS validated against the DB session row (the `jti` lookup serves the same revocation purpose as the kid path).

⚠️ **Caveat**: the handler uses `from utils.db import SessionLocal` to open its own DB session **after** `await websocket.accept(...)` instead of using the FastAPI `Depends(get_db)` injection. That works because WebSocket `Depends` is constrained, but it does mean the auth-vs-accept ordering is **accept first, authorize second**. The acceptance happens before the authorization check — a slightly weaker pattern. It's OK because the read-only stream only starts AFTER the DB-backed authorization passes (otherwise the handler immediately closes with code 4403/4404), but a hardening pass should reorder to "validate JWT → validate parent session row in DB → THEN accept" to avoid the accepted-then-closed handshake. **LOW** finding.

---

## 6. Three architectural risks discovered + mitigations

1. **Single-process `LiveSessionBus` is not horizontally scalable.**
   `services/live_session_bus.py` keeps the per-session ring buffer + subscriber list in `dict[str, _SessionChannel]` inside one Python process. The moment the backend is run with `uvicorn --workers 2+` or behind a load-balancer with sticky-sessions disabled, a kid session served by worker A will not be visible to a parent WebSocket served by worker B.
   *Mitigation*: swap the in-process `LiveSessionBus` for Redis Pub/Sub (interface stays identical: `publish(session_id, frame)` + `async subscribe(session_id)`). The current docstring already calls this out (`"For multi-process deployments, swap with Redis pub/sub. The interface stays the same."`).

2. **`middleware/auth_middleware.py` reaches into `services.auth_service`.**
   See §1.3. Acceptable as an MVP shortcut but creates a cycle risk if `auth_service` ever needs to import the middleware (e.g. to share the `_extract_token` helper).
   *Mitigation*: move `get_parent_session_by_jti` + `get_child_session_by_jti` to a separate `services/auth_queries.py` (or `models/queries/`) read-only module and import from there.

3. **`services/orchestrator.py` reads `EphemeralStore` keys via the magic string `CK_STORE_KEY = "_child_key"` from multiple modules.**
   `routes/chat_routes.py` and `services/orchestrator.py` both reference `orchestrator.CK_STORE_KEY` — the constant is exported from `__all__` but it's still a stringly-typed coupling that survives only because both consumers happen to import the same name.
   *Mitigation*: introduce a typed `EphemeralKey` enum (e.g. `class EphemeralKey(StrEnum): CHILD_KEY = "_child_key"; …`) so that any future fields (decrypted wiki page text, session-secret, etc.) get the same type-safe surface and so that `mypy` will catch typos.

---

## Notes

- All EphemeralStore values are stored as `bytearray` and zeroed on `purge_session` (`services/ephemeral_store.py:52` `_zero` walks every byte). The `__del__` finalizer is best-effort but fires on interpreter shutdown.
- `routes/dashboard_routes.py:387–395` has a defensive double-check (JWT-claim lookup + DB jti lookup) for parent ownership of the child session — belt-and-suspenders that survives even if the JWT payload format changes.
- `services/orchestrator.py` lazy-imports `services.wiki_compiler` (L610) and `services.wiki_store` (L611) inside `_maybe_compile` so the orchestrator boots cleanly even before DA-7 is built. This pattern is intentional per the playbook ordering.
