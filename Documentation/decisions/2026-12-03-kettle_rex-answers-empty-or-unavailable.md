---
title: Which Rex answers clear the PR slot and which leave it alone
id: 2026-12-03-kettle
date: 2026-12-03
areas: [rex-transport, publication]
references: []
tldr: A shell that answers `pwd` with `{}` clears the PR slot like any other session with nothing to show; only failed Rex, git or GitHub calls leave a label alone.
---

## Context
Upstream `plan_publications` separated an empty answer (clear the token) from no answer (keep it, and let herdr's TTL expire it). Rex labels have no TTL, so a session classed as unavailable keeps its glyph for as long as it stays that way. `rex block call -s <id> -b <block> pwd` answers `{}` for a shell without the OSC 7 hook: a successful call that will never report a directory.

## Decision
`rex_session.block_pwd` reads `{}` as "no directory", and `daemon.checkout_of` treats it as empty, the same as no focused block, a non-git directory, a non-GitHub remote or a detached head. Unavailable — (None, None), label left alone — is reserved for a call that failed: `session inspect` or `pwd` exiting non-zero or answering unreadable JSON, git timing out or failing to start, and GitHub not answering for the branch. `pwd` is called with `-s <session>` as well as `-b <block>`, because Rex resolves a block ID only within its session.

## Alternatives Considered
Treating `{}` as unavailable, as a failed `pwd` is. Rejected: with no TTL, a session whose shell never reports its directory would keep whatever glyph it last had forever.

## Consequences
- A session whose shell lacks the pwd hook shows no PR glyph rather than a stale one.
- A session whose focused block is not a terminal makes `pwd` fail, so its label is left as it was until the focus moves.
- Every Rex call carries `--autostart=false`, so a cycle during a Rex outage fails rather than starting a server.
