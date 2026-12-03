---
title: A sort moves only the sessions outside the longest run already in order
id: 2026-12-03-ladder
date: 2026-12-03
areas: [sort, rex-transport]
references: []
tldr: `--sort` and `--sort-name` keep the longest increasing run of sessions in place and move each other session behind its wanted predecessor with one `rex session move --index` call.
---

## Context
Upstream herdr-pr-emoji sorted inside worktree groups and moved whole groups over herdr's API socket with `workspace.move_block`. Rex has a flat session list and one primitive, `rex session move <id> --index <one-based position>`, one CLI call (and one process) per move. The ticket asks for moves "only where needed" and none for a list already in order.

## Decision
`daemon.move_plan(order, wanted)` keeps the longest subsequence of the current order whose wanted positions increase (`daemon.increasing_run`) and moves every other session, in wanted order, to the index right behind the session `wanted` puts before it (or to index 1). The plan is computed against a simulated sequence that each move updates, so every index is valid at the moment it is sent. `daemon.sort_sessions` sends the plan through `rex_session.move_session` and stops with a failure at the first move Rex refuses. The actions in `init.lua` start `daemon.py --sort`/`--sort-name` with `rex.exec.start` detached, so the moves never count against Rex's 30-second action budget.

## Alternatives Considered
Walking the wanted order and moving every session not already at its index (a selection pass). Simpler, but a single session that belongs at the end costs a move for every session in front of it.

## Consequences
- An ordered list issues no moves; one misplaced session costs one move.
- The plan is O(n²) in the number of sessions, which is negligible for a session list.
- A refused move leaves the list partly sorted; the next sort finishes from wherever it stopped.
