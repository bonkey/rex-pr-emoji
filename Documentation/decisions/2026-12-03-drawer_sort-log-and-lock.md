---
title: Sorts log to daemon.log and run one at a time under a blocking flock
id: 2026-12-03-drawer
date: 2026-12-03
areas: [sort, daemon]
references: [2026-12-03-ladder]
tldr: The --sort/--sort-name entry point points its own stderr at STATE/daemon.log and sort_sessions holds a blocking exclusive flock on STATE/sort.lock, so detached sorts leave a trace and never interleave moves.
---

## Context
init.lua starts the sort detached with stderr discarded, so failures left no trace, and two overlapping sorts interleaved absolute-index moves (see 2026-12-03-ladder) into a wrong order.

## Decision
`main()` calls `log_to_daemon_log()` in the sort branch, which `os.dup2`s an append-mode `DAEMON_LOG` onto fd 2 (log lines and tracebacks alike), keeping stderr when the file cannot be opened. `sort_sessions` runs the list, plan and moves inside `sort_lock()`, a blocking `fcntl.flock(LOCK_EX)` on `SORT_LOCK`; it first tries non-blocking and logs "waiting for another sort" when it has to wait. The spawn in init.lua is unchanged.

## Alternatives Considered
- Redirecting in the spawn: Rex `exec.start` has no file-redirect option.
- A non-blocking lock that drops the second sort: rejected so the user's last press still runs, against the real order.

## Consequences
- A hung sort blocks later ones until Rex's own call timeouts end it.
- flock is POSIX-only; the project targets macOS.
- Non-sort commands still log to stderr, which launchd routes to the same daemon.log.
