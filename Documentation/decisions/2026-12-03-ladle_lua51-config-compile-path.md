---
title: Compile config.lua with loadstring and setfenv on Lua 5.1
id: 2026-12-03-ladle
date: 2026-12-03
areas: [config, lua]
references: []
tldr: load_config.lua picks loadstring + setfenv when Rex's Lua 5.1 provides them, keeps text-mode load on Lua 5.2+, and refuses binary chunks on both.
---

## Context
`load_config.lua` compiled config.lua with `load(text, name, "t", {})`, a Lua 5.2+ signature. Rex runs Lua 5.1, whose `load` takes only a reader function, so a fresh daemon never applied config.lua. Host tests run Lua 5.3+ and missed it.

## Decision
`load_config.lua` detects Lua 5.1 by `setfenv and loadstring`, compiles with `loadstring` and gives the chunk an empty environment with `setfenv`; otherwise it keeps the text-mode `load` with an empty environment. Text starting with `\27` (the binary chunk signature) is refused before either path, since 5.1's `loadstring` would accept it. `fixtures/lua/rex_host.lua` gains a `lua51` scenario flag that, on a 5.2+ host, replaces `load` with a reader-only one and defines `loadstring` and `setfenv` (via `debug.setupvalue` on `_ENV`); `ConfigLoaderOnLua51` reruns every `ConfigLoader` case in that mode.

## Alternatives Considered
Feeding the text to 5.1's `load` through a reader function: it would still need `setfenv` for the empty environment and has no text-only mode, so it gains nothing over `loadstring`.

## Consequences
- The 5.1 path is only checked under an emulation on host Lua 5.2+; the fixture JSON codec needs 5.3+, so a real 5.1 host cannot run the suite.
- The shim leaves a host that already has `setfenv` (5.1, LuaJIT) untouched.
