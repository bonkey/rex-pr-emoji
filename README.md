# rex-pr-emoji

[Rex](https://www.superlogical.com/rex) plugin: the pull request state of each session's branch,
as one glyph in front of the session label. The Rex counterpart of
[herdr-pr-emoji](https://github.com/bonkey/herdr-pr-emoji), ported from it at
[`4ea69ac`](https://github.com/bonkey/herdr-pr-emoji/tree/4ea69acbb49b6a2dff0b61a6e0583bef7a98c136)
with the same resolver: **a PR whose only failing checks are non-required reads as mergeable**,
the way GitHub itself treats it.

    ✅ purchase-to-unlock     🟡 ios-27-siri-ai-intents     👀💬 apple-ads-interface

The glyph lives in the `pr` slot of the shared session label (see
[The shared label](#the-shared-label)), so it sits next to the stack icon and the generated
title other plugins write, and a session you renamed by hand keeps your name.

## Install

Requires macOS, Rex 0.1.0-preview.21 or newer, Python 3.9 or newer (standard library only),
git and an authenticated `gh`. No build step.

On the machine running the Rex server:

    git clone https://github.com/bonkey/rex-pr-emoji ~/.config/rex/plugins/rex-pr-emoji

Add these lines to `~/.config/rex/init.lua`:

    package.path = os.getenv("HOME") .. "/.config/rex/plugins/?/init.lua;" .. package.path
    require("rex-pr-emoji").setup({})

and run `rex config reload`. Two palette actions, **Sort sessions by pull request state**
(`rex-pr-emoji.sort`) and **Sort sessions by name** (`rex-pr-emoji.sort-name`),
[sort the sessions](#sorting-sessions). Bind them like any other action:

    rex.bind("alt+cmd+shift+s", "rex-pr-emoji.sort")
    rex.bind("alt+cmd+shift+o", "rex-pr-emoji.sort-name")

Each action starts `python3 daemon.py --sort` or `--sort-name` detached, so `python3` has to
be on the Rex server's `PATH`.

The polling job runs under launchd, which starts it at login and restarts it if it dies. Render
the plist with the absolute paths launchd needs — launchd gives a job a bare `PATH`, so the
Rex CLI, Python, git and `gh` are all named outright — and bootstrap it:

    cd ~/.config/rex/plugins/rex-pr-emoji

    rex_bin="$(command -v rex || echo "$HOME/Library/Application Support/com.superlogical.rex/RexServer/Versions/Current/Rex Server.app/Contents/MacOS/rex")"
    job_path="$(dirname "$(command -v gh)"):$(dirname "$(command -v git)"):/usr/bin:/bin"
    plist="$HOME/Library/LaunchAgents/dev.bauke.rex-pr-emoji.plist"

    mkdir -p ~/.local/state/rex/rex-pr-emoji "$(dirname "$plist")"
    sed -e "s|@PYTHON@|$(command -v python3)|" -e "s|@REPO@|$PWD|" \
        -e "s|@PATH@|$job_path|" -e "s|@REX_BIN@|$rex_bin|" -e "s|@HOME@|$HOME|g" \
        launchd/dev.bauke.rex-pr-emoji.plist > "$plist"
    plutil -lint "$plist"
    launchctl bootstrap gui/$(id -u) "$plist"

`launchctl kickstart -k gui/$(id -u)/dev.bauke.rex-pr-emoji` restarts it after a change, and
`launchctl bootout gui/$(id -u)/dev.bauke.rex-pr-emoji` removes it. Its log is
`~/.local/state/rex/rex-pr-emoji/daemon.log`.

The job does not depend on Rex running. While the Rex server is down every cycle fails, is
logged and changes nothing; the first cycle after Rex comes back refreshes every label, in the
same process. `REX_BIN` names the Rex CLI; without it the daemon looks on `PATH`, then where
the Rex app bundles its CLI. It never starts a Rex server itself (`--autostart=false`).

To refresh once by hand, without launchd:

    python3 daemon.py --once


## State mapping

The decisive fields are GitHub's `mergeStateStatus` and `reviewDecision`, plus whether a
*required* check is among the failing ones; first match wins:

| Condition | Emoji | Nerd Font |
|---|---|---|
| no PR for the branch, unless the branch is the repository's default | ❔ | `oct-question` |
| `state == MERGED` | 🟣 | `oct-git_merge` |
| `state == CLOSED` (closed unmerged), unless the branch is the repository's default | 🚪 | `oct-git_pull_request_closed` |
| `isDraft` | 📝 | `oct-git_pull_request_draft` |
| `isInMergeQueue` (the merge queue is holding it) | 🚂 | `oct-git_merge_queue` |
| `mergeStateStatus == DIRTY` (merge conflict) | ⚠️ | `oct-alert` |
| the newest attempt of a **required** check failed (`isRequired` on a failing check run or status) **while other required checks still run** | 🟠 | `oct-x_circle` |
| the same failure with every required check settled | ❌ | `oct-x_circle_fill` |
| checks still running (`statusCheckRollup.state == PENDING`, or a required check queued, in progress, or yet to report at all) | 🟡 | `oct-sync` |
| `reviewDecision == REVIEW_REQUIRED` (waiting for a reviewer) | 👀 | `oct-eye` |
| the merge queue let go of it, and not by merging it | 🪃 | `oct-sign_out` |
| `mergeStateStatus == BLOCKED` (not mergeable for some other reason) | 🛑 | `oct-no_entry` |
| `mergeStateStatus == UNSTABLE` (**only non-required checks failing**) | 🆗, or ✅ with `unstable = "pass"`, ⚠️ with `unstable = "warn"` | `oct-check`, `oct-check_circle_fill`, `oct-alert` |
| `mergeStateStatus` in `CLEAN`, `BEHIND`, `HAS_HOOKS` | ✅ | `oct-check_circle_fill` |
| anything else (`UNKNOWN`, GitHub still computing) | keeps its last glyph, next poll | — |

An empty answer means a session with nothing to say: no branch, a remote that is not GitHub, or the
default branch with no pull request or a closed one. Any other branch that simply has no pull
request yet reads ❔.

An open pull request no row above matched keeps the glyph its label already shows instead of losing
it. `UNKNOWN` is GitHub asking to be asked again: it invalidates mergeability whenever the
base branch moves and recomputes it only when something requests it, so the very query that
reports `UNKNOWN` is what makes the next one exact. A status this plugin does not recognise
is treated the same way.

❔ and 🚪 are suppressed on the default branch. The trunk is where pull requests go, so a ❔
there would ask a question nobody means to answer. `pullRequests(headRefName:, last: 1)`
keeps finding whatever pull request last carried the trunk's name — a release sync closed
months ago, say — so a door there would never go away. Only these two are suppressed: a pull
request open *from* the trunk is real work and reads like any other.

Running checks are reported before 👀 and `BLOCKED`: while required checks run GitHub already
says `BLOCKED`, and a 🛑 during every CI run is exactly the noise this plugin removes. Chasing
a reviewer is also pointless while the checks can still turn red.

👀 is decided by `reviewDecision` alone, without consulting `mergeStateStatus`. A missing
review is a fact of its own, and GitHub reports it whether the merge state says `BLOCKED`,
`BEHIND` or `UNSTABLE` — the last two fall through to ✅ further down, so gating 👀 on
`BLOCKED` would call an unreviewed pull request mergeable. What reaches 🛑 is therefore a
block that is neither a failed check, nor running CI, nor a missing review, nor an open
conversation: a stale required context, an unsatisfied deploy gate, or a base branch that
asks for no reviews at all.

🟠 splits ❌ in two. Both mean a required check has failed, and the difference is whether
the list of what to fix is complete: with ❌ every required check has settled, with 🟠
others are still running and a fix now invites a second pass. GitHub reports both facts
independently, so the split costs nothing — `isRequired` already answers it.

🚂 is read early because the queue owns the pull request while it holds it. A queued pull
request reports nothing useful about itself — `UNKNOWN` while GitHub recomputes
mergeability, `BLOCKED` where the queue is the only thing allowed to merge it — so without
`isInMergeQueue` the label shows either 🛑 or whatever it showed before, and neither is true.
The facts it does still report are the ones the queue acts on itself, by throwing it out,
which the next emoji reports. A queued pull request is also skipped by the second request:
its verdict is already settled, and that is what keeps 💬 off it.

🪃 is read late for the opposite reason. An ejection is a refusal, not a fix, and every
emoji above it names something that would make the pull request acceptable again: you
cannot queue an unapproved pull request, you should not queue one over a failing required
check, and a conflicted one cannot be queued at all. Being outranked by ⚠️, ❌, 🟠, 🟡 or
👀 costs nothing, because those are the next step. Being outranked by 🛑 or ✅ would cost
everything: the merge group that broke belonged to other pull requests, so this one's own
checks are entirely green, and without 🪃 it reads ✅ — the one place this plugin would say
*mergeable* about a pull request nothing is going to merge.

The pair works as a sequence. While the queue holds a pull request that conflicts, the label
reads 🚂; the moment the queue throws it out for the conflict, the label reads ⚠️, because 🪃
sits below it. The emoji names the errand as soon as there is one.

🪃 clears itself without this plugin remembering anything.
`timelineItems(last: 1, itemTypes: [ADDED_TO_MERGE_QUEUE_EVENT, REMOVED_FROM_MERGE_QUEUE_EVENT, PULL_REQUEST_COMMIT, HEAD_REF_FORCE_PUSHED_EVENT])`
asks which of four things happened to the pull request most recently: the queue took it,
the queue let it go, somebody pushed, somebody force-pushed. 🪃 is one of those four
answers and a push is another, so a fix erases it and so does queueing it again. The
timeline is the state file, and GitHub keeps it — across restarts, reinstalls and a second
hand-launched copy, which a local cache would not. One node, in the request the branch
lookup already makes.

`reason` tells a merge from a rejection. Every exit from the queue emits the same removal
event, and only `merged` means it worked; `manual` means a person took it out on purpose,
and that person knows. Every other reason counts, including one GitHub has yet to invent,
because an unfamiliar reason that fell through would read ✅ again — the opposite of the
caution the rest of this plugin uses, and for the opposite reason: here silence is the bug.
A removal that records no reason at all is no evidence, and says nothing.

## The 💬 modifier

💬 is the one emoji that joins another instead of replacing it, so the slot is two glyphs
wide, and three only where a [sign-off](#the-sign-off-glyph) rides behind it:

| Reads | Means |
|---|---|
| 👀💬 | nobody has reviewed it **and** a conversation is open |
| ❌💬, 🟠💬, 🟡💬, ⚠️💬, 🪃💬 | the blocker on the left, and a conversation is open |
| 💬 | conversations are the only thing left |

A missing review and an unresolved conversation are two errands for two people. The
reviewer who has not looked yet is rarely the person who answers the threads an earlier
reviewer or a review bot left behind, and the author usually answers those. One emoji
cannot ask for both, so this one rides along.

Where 💬 stands alone it replaces 🛑 rather than joining it: 🛑 means *blocked, and this
plugin cannot say why*, and open conversations say why. A draft swallows 💬 the way it
swallows every other blocker, and an empty verdict keeps its emptiness — `UNKNOWN` goes on
falling through to whatever the label already shows. A queued pull request carries no 💬
either, because it never reaches the request that reads the threads: the queue is merging
it, and a conversation is not an errand that can stop it.

An open thread only counts where the base branch asks for it. `requiresConversationResolution`
sits in the same `branchProtectionRule` the plugin already reads for
`requiredStatusCheckContexts`, and the threads in the same pull request, so 💬 costs no
extra request. Where the token cannot read the protection rule — no permission, or a
repository governed by rulesets rather than branch protection — the rule is null and the
pull request reads 🛑, the same fallback the required contexts get. Only the first hundred
threads are asked for; past that the answer is 🛑 again, never a 💬 the pull request has
not been shown to have earned. GitHub counts an outdated thread as unresolved, so
`isOutdated` decides nothing.

A re-run check keeps its earlier attempts in the rollup, so only the newest attempt of each
check name decides ❌, the way branch protection decides it. A missing review also arrives as
a required check run with the `ACTION_REQUIRED` conclusion, which is not breakage either.

`statusCheckRollup.state` alone cannot report running checks: GitHub turns the whole rollup
to `FAILURE` as soon as one context fails, however many are still queued, and one failing
optional check is enough. So 🟡 also comes from the individual required checks, which the
same request already carries.

The rollup cannot report a required check that has posted **nothing yet** either — an
unreported context is absent from it, not pending. GitHub shows that one as *Expected —
waiting for status to be reported* and blocks the merge on it, so the second request also
asks the base branch for `requiredStatusCheckContexts`: a required context no check has
reported counts as running, and reads 🟡 rather than 🛑. A name counts as reported however
GitHub marked it, so a check whose `isRequired` says false while branch protection asks for
the same name cannot pin the emoji to 🟡. Where the token cannot read the branch protection
rule, the verdict rests on the checks that did report.

## The sign-off glyph

Some reviews do not happen on the pull request. A ticket asks for one, a change record
carries the approval, a second pair of eyes signs the work off somewhere GitHub cannot see —
and the pull request reads ✅ while the thing that actually gates it is still open. One
optional command reports that state, and one more glyph carries it behind the blocker:

| Reads | Means | Nerd Font |
|---|---|---|
| ✅➖ | nothing to sign off | `oct-dash` |
| ✅📭 | a sign-off is wanted and nobody has asked for one | `oct-shield` |
| ✅🎫 | asked for, not finished | `oct-shield_x` |
| ✅🏁 | finished | `oct-shield_check` |

**What the state means is the command's business, not this plugin's.** It runs once a cycle,
as one argv with no shell, and every open, undrafted pull request arrives on its stdin:

    owner/name<TAB>branch<TAB>number<TAB>reviewDecision<TAB>mergeStateStatus<TAB>unsatisfied

It answers the rows it knows about, one per line:

    owner/name<TAB>branch<TAB>not_required|missing|open|done

The columns are append-only, so a command that reads the first three goes on working
whatever is added behind them. The verdict is not among them: it carries the sign-off glyph
itself, so passing it in would ask the command to answer with what it was given.

`unsatisfied` names the required checks that have yet to pass, as `name=RESULT` joined by
`;` — `Required review=ACTION_REQUIRED;Test Results=EXPECTED`. `reviewDecision` alone cannot
report a review that a required check asks for and a review bot has already given: GitHub
answers `APPROVED` while the check stands at `ACTION_REQUIRED`, and the pull request reads ✅
with nothing to show that a human still has to look. The names say which gate is open. Which
of them means a human review is the command's business, and a check name is free text, so
`;`, `=` and the separators are replaced by a space inside one. The column is empty where
nothing is unsatisfied, and where the plugin did not ask — the second request covers every
pull request a gate is holding, but not one the merge queue is holding. Only the
rows whose answer a glyph could show are sent — a merged, closed or drafted pull request, and
a branch with none at all, are left out, because a draft swallows the sign-off the way it
swallows 💬.

Every kind of silence costs the third glyph and nothing else: a pull request the command
leaves out, a state no glyph draws, a line of another shape, a non-zero exit, a timeout, a
command that cannot be run at all. The pull request state is already decided without it.
Without a `signoffCommand` the subprocess never runs and no label grows a third glyph, so
the cycle costs exactly what it did before.

The command holds whatever credentials it needs. The plugin passes none, reads none and
stores none: it has a path, a timeout and five columns of GitHub's own answer. `examples/`
carries two of them — `pr-signoff-static`, which answers one fixed state to prove the wiring,
and `pr-signoff-jira`, which reads the state of a review ticket with every specific of your
team in an environment variable. The Jira one asks `curl` to make the request, because curl
reads the system trust store a corporate proxy's certificate is installed in, and takes the
credentials on its stdin so that no secret is ever an argument another process could read.

## Two icon sets

The labels are drawn with Octicons from a Nerd Font by default — GitHub's own icon language,
and one of them is drawn for the merge queue. They are one cell wide where an emoji is two,
so a label is half the width: a slot that carries 💬 as well is two cells rather than four,
and one that carries a sign-off behind it three rather than six. Set `icons = "emoji"` for
the emoji this README names, which need no particular font.

| State | Nerd Font | Emoji |
|---|---|---|
| no PR | `oct-question` | ❔ |
| merged | `oct-git_merge` | 🟣 |
| closed | `oct-git_pull_request_closed` | 🚪 |
| draft | `oct-git_pull_request_draft` | 📝 |
| queued to merge | `oct-git_merge_queue` | 🚂 |
| conflict | `oct-alert` | ⚠️ |
| required check failed, others running | `oct-x_circle` | 🟠 |
| required check failed, all settled | `oct-x_circle_fill` | ❌ |
| checks running | `oct-sync` | 🟡 |
| review required | `oct-eye` | 👀 |
| thrown out of the queue | `oct-sign_out` | 🪃 |
| blocked | `oct-no_entry` | 🛑 |
| only optional checks failing | `oct-check` | 🆗 |
| mergeable | `oct-check_circle_fill` | ✅ |
| conversation open | `oct-comment_discussion` | 💬 |
| sign-off: none wanted | `oct-dash` | ➖ |
| sign-off: missing | `oct-shield` | 📭 |
| sign-off: open | `oct-shield_x` | 🎫 |
| sign-off: done | `oct-shield_check` | 🏁 |

The last four are drawn only where a [`signoffCommand`](#the-sign-off-glyph) reports them.

The prose above and the table name the emoji throughout, because a Nerd Font glyph is
a private-use codepoint that cannot be read on a page. Both sets say the same things.

## The shared label

Several plugins write into one session label, and `label.lua` is the one thing that turns
their parts into the text Rex shows. Each session keeps a file,
`~/.local/state/rex/labels/<session-id>.json`:

| Field | Holds |
|---|---|
| `base` | the name the glyphs stand in front of |
| `stack` | the stack icon glyph, written by rex-stack-icon |
| `pr` | the pull request glyph, written by this plugin |
| `written` | the label `label.lua` last gave Rex |
| `renamed` | `true` once the session was renamed by hand |
| `purpose` | kept as found; rex-wt-purpose owns it |

The label is the nonempty glyphs in stack/PR order, adjoined, then one space and the base:
`🍎✅ checkout`. With no glyph it is the base alone. A new file takes the label Rex shows as
its base.

Every write re-reads the label first. A label that no longer reads `written` was renamed by
hand: the old glyphs are stripped from its front — only when they lead it, followed by their
space — what remains becomes the base, and `renamed` turns true. From then on a writer of
the base (the generated title) is ignored, so the name you chose stays. Rex is asked to
change the label only when the composed text differs from what it shows, and `written`
records what Rex then reports. Every other field in the file survives the write. A label Rex
refuses leaves the file as it was, so the next write strips a rename against the glyphs Rex
really showed.

One writer at a time: every write holds the session lock, the directory
`~/.local/state/rex/labels/<session-id>.json.lock`, from before it reads the file and the
label until the new file is in place. Two writers that overlap therefore neither drop each
other's slot nor take each other's label for a rename. Anything that writes the file — a
direct writer of `purpose` included — follows the same protocol:

1. Take the lock with `mkdir <session-id>.json.lock` (no `-p`); it fails while another writer
   holds it. Then write `<epoch seconds> <token>` to `owner` inside it, with a token unique
   to this writer.
2. Read the file, write the new one to a staging name unique to this writer beside it, and
   rename it over `<session-id>.json`.
3. Release: remove `owner`, then the directory — only while `owner` still names your token.

A writer that finds the lock held retries for about two seconds and then fails with
`label: <session-id> is locked by another writer`. A lock whose `owner` is more than 30
seconds old, or that names no owner by the end of that wait, was left by a writer that died,
and is broken.

    rex do label.lua session=<session-id> slot=pr value=<glyph>
    rex do label.lua --args '{"session":"<session-id>","slot":"pr","value":""}'

or, from Lua, `dofile("label.lua").update(session_id, slot, value)`. An empty value clears
the slot. The daemon always passes `--args`, so an empty value or one that reads as a number
keeps its type. The file is meant to be copied byte-for-byte into every repository that
writes a slot.

## Sorting sessions

`rex-pr-emoji.sort` puts Rex's sessions in the order of the state they show: what needs your
hand first, then what waits on somebody else, then what has no pull request to speak of, then
what is finished. Inside one state the name decides.

| First | ✅ 🆗 ⚠️ ❌ 🟠 🪃 💬 🛑 | merge it, fix it, answer it, find out why |
|---|---|---|
| then | 👀 🟡 🚂 | a reviewer's, CI's or the queue's turn |
| then | 📝 ❔ | not up for merging yet |
| last | 🟣 🚪 | done |

A session that shows nothing — no branch, a remote that is not GitHub, the trunk with no pull
request or a closed one, or a branch GitHub has yet to answer for — goes after all of those.
`rex-pr-emoji.sort-name` orders the same list by name alone.

The name is the [shared label](#the-shared-label)'s base, case folded, so the glyphs in front
of it decide nothing. A session renamed by hand since `label.lua` last wrote it goes by the
label it shows, without the old glyphs where they still lead it; a session `label.lua` never
wrote goes by its label as shown. Two sessions the key cannot tell apart keep the order they
have, and only the sessions outside the longest run already in order are moved, one
`rex session move <id> --index <n>` each, so a list already in order is not touched.

    before                after
    🟡 TASK-153           ✅ TASK-143
    🟣 TASK-155           ❌ TASK-132
    ✅ TASK-143           🟡 TASK-153
    ❌ TASK-132           🟣 TASK-155

Both sorts read `states.json`, which every cycle rewrites with the state of each session by
name — the glyph in the label cannot be read back, since 🆗 borrows ⚠️ or ✅ under `unstable`
and each icon set draws every state differently. They ask GitHub nothing and change no label,
so a sort orders by what the labels show; run `python3 daemon.py --once` first when that is
older than you like. A move Rex refuses stops the sort there. A sort appends what it did, or
why it stopped, to `~/.local/state/rex/rex-pr-emoji/daemon.log`, and one sort runs at a time: a
second one waits for the first to finish, then lists the sessions afresh.

## How it polls

One long-lived loop. Each cycle:

1. `rex session ls --json` lists every session, by full session ID.
2. For each session, `rex session inspect <id> --json` names the active window and its
   focused block, and `rex block call -s <id> -b <block> pwd` the directory that block's
   shell works in. Locally, `git branch --show-current` and the `origin` URL.
3. **One GraphQL request for every repository and branch at once**
   (`pullRequests(headRefName:, last: 1)` aliased per branch), plus a second, only for open
   PRs that report a failure or are `BLOCKED` and that the queue is not holding, for the
   required checks, the base branch's protection rule and the review threads. Two calls per
   cycle, however many sessions are open.
4. Where a [`signoffCommand`](#the-sign-off-glyph) is configured, **one subprocess** with
   every open, undrafted pull request on its stdin.
5. `rex do label.lua` for each session whose answer is known, and `states.json` rewritten.

Every subprocess (`rex`, `git`, `gh`, the sign-off command) has a timeout.

What a session gets depends on what could be learnt about it:

| Learnt | The `pr` slot |
|---|---|
| a GitHub checkout whose branch GitHub answered for | its glyph |
| no focused block, a shell that never reported a directory (`pwd` answers `{}`), a directory that is not a git checkout, a remote that is not GitHub, a detached head | cleared |
| Rex could not inspect the session or report the block's directory, git timed out, or GitHub did not answer for the branch | left as it is |

`gh api graphql` exits 1 whenever the response carries an `errors` array, even when it also
carries usable data, so the exit code alone decides nothing: every repository and branch the
answer does cover is used, and the error text lands in the log with its path. A pull request
whose second request went unanswered loses only its 🟠, ❌, 🟡 and 💬 verdicts and stays on 🛑.

Rex labels carry no expiry, so a glyph stays until a cycle replaces it. That is what keeps a
temporary failure harmless, and it is also why the job runs under launchd's `KeepAlive`.

`~/.local/state/rex/rex-pr-emoji/states.json` records the state of each session by name, in
the upstream schema, `{"version": 1, "states": {"<session-id>": "mergeable", ...}}`, for the
sort that orders sessions by it. It is replaced whole through a rename, sessions that are gone
drop out of it after a list Rex answered, and a session whose answer was not known or whose
label could not be published keeps the state it last published.

## Configuration

`~/.config/rex/rex-pr-emoji/config.lua`, a Lua table that Rex's own Lua loads (through
`load_config.lua`). See `config.example.lua`:

    return {
      refreshIntervalSeconds = 120,  -- floor: 60
      unstable = "ok",               -- UNSTABLE: "ok" 🆗, "pass" ✅, "warn" ⚠️
      icons = "nerd",                -- "nerd" Octicons (default), or "emoji"
      signoffCommand = "",           -- the sign-off hook; none by default
      signoffTimeoutSeconds = 20,    -- what the hook gets before it is given up on
    }

The file runs in an empty environment: it is settings, not a script. `setup` takes the same
five keys, and an option set there wins over `config.lua`, which wins over the defaults:

    require("rex-pr-emoji").setup({ icons = "emoji", refreshIntervalSeconds = 300 })

`setup` writes the options it is given to `~/.local/state/rex/rex-pr-emoji/setup-options.json`,
a JSON object replaced whole through a rename, and refuses a key it does not know. `setup({})`
writes an empty object, which clears the overrides an earlier `setup` left and hands every
setting back to `config.lua` and the defaults. Both files are read again every cycle, so a
change takes effect at the next one after `rex config reload`. A `config.lua` that cannot be
loaded keeps the settings the job already runs with.
`$XDG_CONFIG_HOME` and `$XDG_STATE_HOME` move both directories where they are set.

## Development

    python3 daemon.py --once                                            # one cycle against the running Rex
    printf 'main\nfeature/x\n' | python3 daemon.py --query owner/name    # branch<TAB>glyph, no Rex needed
    printf 'o/r\tmain\no2/r2\tfix\n' | python3 daemon.py --resolve      # several repositories at once
    python3 daemon.py --sort                                            # by state, then name
    python3 daemon.py --sort-name                                       # by name

`--query` and `--resolve` run the configured sign-off command too, so a new one can be tried
without a session. The command inherits the daemon's environment, which is how the static
example is pointed at one state after another once `signoffCommand` names it:

    STATE=open python3 daemon.py --once     # examples/pr-signoff-static answers "open"

The tests need no Rex, no network and no GitHub account. Rex and `gh` are stub executables
answering from recorded GitHub responses under `fixtures/`; the Rex stub keeps its session
list in a file, so the moves a sort makes show in the next `rex session ls`. `label.lua`,
`load_config.lua` and `init.lua` run under a host Lua with the Rex API mocked by
`fixtures/lua/rex_host.lua`, whose `rex.exec.start` runs the sort an action starts to the end.
The headless test dependencies are Python 3.9+, git, a Lua 5.3 or newer interpreter on
`PATH` (`brew install lua`, or `LUA=/path/to/lua`) and, for the plist check, macOS's `plutil`:

    python3 -m unittest discover
    plutil -lint launchd/dev.bauke.rex-pr-emoji.plist

Without a Lua interpreter the label, config-loader and action tests are skipped, not failed.

## Non-goals

Titles, review counts, opening PRs. The stack icon, the generated title and the purpose keep
their own writers in their own repositories.

## License

MIT
