# AGENTS.md

> For any AI agent (or human) working in this repository.

**Before you change anything, read [`docs/handoff/HANDOFF.md`](docs/handoff/HANDOFF.md).**
For "where does a document go / is this document still true", read
[`docs/README.md`](docs/README.md) — it is the index and status ledger of every doc in `docs/`.

It records:

- what this fork has already changed relative to `upstream` (and why),
- the decision record D1–D12 — several "obvious" implementations were already considered and
  rejected, so check it before redesigning anything,
- four architectural facts that will silently produce wrong results if ignored
  (FSRS granularity, the JSON-resident flashcard track, the rejected `free_response` type,
  the process-global LLM config),
- the prioritized backlog, and a list of operations that are forbidden.

## Non-negotiables

1. **Dependencies:** MIT / BSD-2 / BSD-3 / Apache-2.0 / ISC only. Never GPL / AGPL / SSPL — not even a single file.
2. **Never** `git reset --hard upstream/main`; it silently discards local commits.
3. **Never** modify the FSRS formulas in `apps/api/services/spaced_repetition/fsrs.py`.
4. **Never** bind a dev server to `0.0.0.0`; use `--hostname 127.0.0.1`.
5. Mastery of "no evidence" is `null`, **never** `0`.

## Remotes

- `origin` — this fork. All commits go here.
- `upstream` — read-only. Pull from it, never push to it.
