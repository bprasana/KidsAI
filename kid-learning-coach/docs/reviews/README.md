# Validation Agent Reviews

This folder holds the formal sign-off records produced by the three Validation Agents (VA-1 Security, VA-2 Code Quality, VA-3 UX). One review file per Dev Agent component. Reviews are run during Phase 6 of the implementation playbook.

## File naming

- `va1-security-DA-N.md` — security review for Dev Agent N
- `va2-quality-DA-N.md` — code quality review for Dev Agent N
- `va3-ux-DA-N.md` — UX review (frontend Dev Agents only: DA-1, DA-2)

## Result format

Each review file follows the playbook §IV output format:

```markdown
# VA-X review of DA-N

**Result**: PASS | FAIL
**Reviewer**: VA-X
**Reviewed at**: ISO timestamp
**Files reviewed**: list

## Findings

| Severity | File | Line | Issue | Fix |
|---|---|---|---|---|
| ... | ... | ... | ... | ... |

## Notes
Free-form context.
```

## Decision rules

- Any CRITICAL or HIGH finding → FAIL
- 3+ MEDIUM findings → FAIL
- LOW findings → PASS with warnings

After 3 bounce-backs to the Dev Agent without a clean PASS, escalate per playbook §VI.
