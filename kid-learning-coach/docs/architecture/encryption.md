# Encryption Architecture

> **TL;DR**: Hybrid model. Parent dashboard view is zero-knowledge (passphrase-derived MK in browser). Kid runtime uses a parent-issued **Kid Access Grant** that wraps the per-child key with a server KEK so kids can use their URL anytime without the parent being online.

## Why hybrid

A pure zero-knowledge design would require the parent to be online whenever the kid wants to learn. That kills the share-and-forget UX that parents need. So we split the trust model:

- **Parent dashboard path** = zero-knowledge. The parent's passphrase never leaves the browser. The server stores only `wrapped_master_key` (encrypted with a key derived from the passphrase). The server cannot read the parent's wiki view.
- **Kid runtime path** = grant-mediated. The parent issues a Kid Access Grant which uploads the per-child key wrapped with the server's KEK. While the grant is active, the running backend (with its KEK env loaded) can decrypt that child's wiki on session start. Plaintext lives only in `EphemeralStore` for the duration of one child session, then is purged.

## Keys, in order of derivation

```
parent_passphrase
   │  PBKDF2-SHA256, per-parent salt (16B), 600,000 iters
   ▼
wrapping_key (32B)
   │  AES-256-GCM unwrap (browser-side)
   ▼
master_key MK (32B)                       ← also generated client-side at signup
   │  AES-256-GCM unwrap (browser-side, per-child)
   ▼
child_key CK_i (32B)                      ← also generated client-side at child creation

CK_i is also re-wrapped with the server KEK at grant-issue time:
CK_i + server_kek (32B) ──AES-256-GCM──▶ wrapped_CK_KEK   (stored in DB)
```

## What lives where

| Item | Location | Why |
|---|---|---|
| `parent_passphrase` | parent's brain only | never persisted, never sent to server |
| `wrapping_key` | browser memory closure | derived per session in browser |
| `MK` | browser memory closure | unwrapped per session in browser |
| `wrapped_master_key`, `salt`, `kdf_iterations` | DB `parents` table | so browser can rebuild MK on next login |
| `CK_i` | browser memory closure (parent path) + EphemeralStore (kid runtime, only while grant is active and a session is running) | |
| `wrapped_child_key_mk` | DB `children` table | parent-path CK access |
| `wrapped_child_key_kek` | DB `kid_access_grants` table | kid-runtime CK access |
| `server_kek` | env var `SERVER_KEK_BASE64` | NEVER persisted to disk; abstracted via `KekProvider` |
| Wiki at rest | `data/{child_id}/wiki/*.enc` | AES-256-GCM, format = `nonce(12) ‖ ciphertext_with_tag` |

## Trust boundaries

| Attacker | Wiki at rest? | Parent's MK? | Kid sessions? |
|---|---|---|---|
| Reads disk only (no env, no app) | Cannot decrypt | Cannot recover | Cannot read |
| Reads disk + env | Can decrypt children with active grants | Cannot recover (no passphrase) | Can read while grant is alive |
| Compromises running app | Can read whatever is in memory | Cannot recover (no passphrase) | Can read active sessions |
| Compromises parent's browser at login | Has MK in memory until logout | Has MK | Can read |

## Why the kid-runtime path is "good enough"

- Wiki at rest is still AES-256-GCM. Stolen disks alone leak nothing.
- Grants are TTL-bounded (default 30 days, parent-configurable).
- Grants are revocable instantly. Revocation deletes `wrapped_child_key_kek` and purges `EphemeralStore`.
- The KEK is per-deployment, swappable via `KekProvider` to AWS KMS / HashiCorp Vault for production (no app code changes).

## Forgotten passphrase

- Parent dashboard view becomes unrecoverable (this is the security trade-off).
- Kid sessions keep working under existing grants — no interruption.
- The parent can verify a new email OTP, set a new passphrase, and start fresh wiki state for new sessions. Past dashboard data is gone.
- A v1.1 recovery code (also passphrase-wrapped, written down at signup) could mitigate this.

## Browser crypto stack

- `window.crypto.subtle` for PBKDF2, AES-GCM. No third-party JS crypto.
- MK lives in a module-private closure variable in `frontend/src/lib/crypto/webCrypto.ts`. Never in React state, Redux, localStorage, cookies, or sent to server.
- Decrypted wiki content lives in component-local React state with explicit `useEffect` cleanup that overwrites the variable with empty values on unmount.

## Server crypto stack

- `cryptography.hazmat.primitives.ciphers.aead.AESGCM` (Python `cryptography` library).
- 96-bit (12-byte) random nonces, generated with `os.urandom` per encryption. NEVER reused.
- Auth tag verified on every decrypt; tampered ciphertext raises `InvalidTag`.
- `EphemeralStore` uses `bytearray` for byte values so we can zero them on purge. `__del__` finalizer purges all sessions on shutdown.

## Threat model — non-goals

- Side-channel attacks on the parent's machine (keylogger, evil maid).
- Government/legal compulsion of the server operator.
- The server operator running unauthorized decrypts of children with active grants. (We trust the server operator more than disk thieves but less than the parent's browser. The grant model is honest about this.)
