# Wiki Compile Pipeline

After every child session ends, the raw transcript is fed to Gemini Pro to produce structured updates that get applied to the child's wiki pages.

## Why Pro (not Flash)

Compile happens once per session, off the critical user-facing path. Pro gives us better structured-output adherence and more nuanced judgement calls (mastery levels, parent alerts) at a tolerable cost.

## Pipeline

```
session ends
   │
   ▼
1. Load current wiki state from EphemeralStore (already decrypted during session)
2. Build compile prompt = wiki_rules.md + current wiki state + raw transcript
3. Call gemini_client.compile() with response_schema (Pydantic-derived JSON Schema)
4. Apply updates to each wiki page in memory
5. Update index.md summaries
6. Encrypt all updated pages with the child key (still in EphemeralStore)
7. Write encrypted .enc files to data/{child_id}/wiki/
8. Append session-log entry
9. Purge EphemeralStore for this session
10. Schedule any parent alerts (alert_service)
```

## Response schema

Defined as a Pydantic model `WikiCompileResult` in `backend/models/wiki_models.py` and serialized to JSON Schema for Gemini's `response_schema` argument.

```python
class LearningStateUpdate(BaseModel):
    topic: str
    mastery: Literal["new","learning","developing","strong","mastered"]
    evidence: str          # ≤20 word transcript snippet

class StruggleUpdate(BaseModel):
    topic: str
    detail: str

class ParentAlert(BaseModel):
    type: str
    message: str
    urgency: Literal["low","medium","high"]

class WikiCompileResult(BaseModel):
    profile_updates: dict | None
    learning_state_updates: list[LearningStateUpdate]
    new_strengths: list[str]
    new_interests: list[str]
    struggle_updates: list[StruggleUpdate]
    session_summary: str
    parent_alerts: list[ParentAlert]
    curiosity_questions: list[str]
```

## Failure modes

- **Malformed JSON from Gemini**: retry once with a stricter prompt suffix ("Return JSON only. No prose."). On second failure, store the encrypted raw transcript in `data/{child_id}/raw/{session_id}.enc` for manual review and emit an audit-log entry. Do NOT corrupt the wiki.
- **Compile timeout (>60s)**: kill the call, store encrypted raw transcript, audit-log "compile_timeout".
- **Empty transcript** (kid never sent a message): skip compile entirely, just append a "session-started, no activity" session-log entry.

## Idempotence

- Each compile is keyed on `(child_id, session_id)`. Re-running a compile on the same session_id is a no-op (skipped early).

## Privacy guarantees

- Raw transcripts are immutable Layer 1 data — never modified after session end.
- Wiki pages are Layer 3 — derived, summarised, PII-stripped per `wiki_rules.md`.
- Plaintext is purged from EphemeralStore after compile completes (success or failure).
