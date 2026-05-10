# Agent Routing

The orchestrator picks which agent prompt to send to Gemini for each turn. The child never sees the switch — it's just "Buddy" to them.

## Available agents

- `kid_buddy` (default) — open-ended chat, friendly companion.
- `homework_helper` — math, science, reading comprehension; Socratic guidance only, never direct answers.
- `spelling_bee_coach` — vocabulary and spelling practice.

## Decision rules (in priority order)

1. If the child says "I'm bored", "let's chat", "stop", "talk about something else", or otherwise signals topic change → switch to `kid_buddy`.
2. If the current agent has been the same for 3+ consecutive turns AND the latest user message clearly stays on the same subject → keep current agent.
3. After 3+ consecutive turns whose `subject_detection` returns one of `{math, science, reading, history}` → switch to `homework_helper`.
4. After 3+ consecutive turns whose `subject_detection` returns `{spelling, vocab, words}` → switch to `spelling_bee_coach`.
5. If the child uploads a homework image → immediate switch to `homework_helper` for the next turn.
6. Otherwise default to `kid_buddy`.

## Subject detection

Lightweight Gemini Flash classification, called once per assistant response, AFTER the response is complete (not on the critical streaming path). Returns one of: `chitchat | math | science | reading | history | spelling | vocab | words | other`. Cached per session to keep token cost down.

## What the child sees

Always "Buddy". The agent identity is internal. Specialist agents share the same name, voice, and safety rules — they just bias the pedagogy.

## Token budget

- System prompt = `schema/system-prompt.md` + selected `agent_prompt.md` + wiki context.
- Hard cap: ≤2,000 tokens for the system+context portion.
- Conversation window: 15 turns max (drop oldest first when exceeded).
- Total typical request: ~3,000 tokens input.

## State machine

```
                        ┌────────────────┐
                        │   kid_buddy    │◄────────────┐
                        └───────┬────────┘             │
   3+ math/sci/reading turns    │                      │ "I'm bored"
                                ▼                      │ topic change
                        ┌────────────────┐             │ image upload (back after one turn)
                        │ homework_helper│─────────────┤
                        └───────┬────────┘             │
   3+ spelling/vocab turns      │                      │
                                ▼                      │
                        ┌────────────────┐             │
                        │spelling_bee... │─────────────┘
                        └────────────────┘
```
