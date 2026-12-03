---
title: Serialize shared label writes with an mkdir lock beside the record
id: 2026-12-03-padlock
date: 2026-12-03
areas: [label, shared-label]
references: []
tldr: label.lua holds a <session id>.json.lock directory, made with mkdir, across each read-modify-write of a session's label file, and breaks it when its owner is stale.
---

## Context
`label.lua` `update` loaded the record, read the label, set it and saved with no serialization, so two writers (stack, pr) could drop each other's slot or take each other's label for a hand rename, and both staged into `<id>.json.tmp`. Rex Lua scripts have `io`, `os` and `rex.exec`, but no `os.execute`, `io.popen` or flock.

## Decision
`update` runs `mkdir <id>.json.lock` (no `-p`) through `rex.exec` and treats its exit status as the lock, writes `<epoch seconds> <token>` to `owner` inside, and removes `owner` and the directory on every way out (the locked body runs under `pcall`). A held lock is retried 20 times with `sleep 0.1` between; an owner older than 30 seconds, or none by the end of the wait, is broken, re-checked just before breaking. Saves stage under `<id>.json.<token>.tmp`. A rejected `set_label` no longer saves the proposed record.

## Alternatives Considered
Rename a pre-filled temporary directory onto the lock path, so the lock always names its owner. Rejected: no simpler, and harder to describe to direct writers in other repositories.

## Consequences
- Every writer of the file, including direct writers of `purpose` in other plugins, must take the same lock; the protocol is in `label.lua`'s header and the README.
- A writer blocks up to about two seconds behind another, then fails with a clear error.
- Breaking a stale lock has a small race between the re-check and the removal; it needs a writer to stall for 30 seconds to matter.
