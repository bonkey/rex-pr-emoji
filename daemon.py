#!/usr/bin/env python3
# One long-lived loop: every cycle, find the checkout each Rex session's
# focused block works in, ask GitHub in one request for the newest pull request
# of every branch (plus one for the required checks and open conversations of
# the PRs that fail or are blocked), and put one glyph in the `pr` slot of each
# session's shared label. Where a `signoffCommand` is configured, one more
# glyph rides behind it with the state of a review that happens outside GitHub.
#
#   python3 daemon.py                      loop; launchd keeps it running
#   python3 daemon.py --once               one cycle, then exit (manual refresh, development)
#   python3 daemon.py --query owner/name   branches on stdin, "branch<TAB>emoji" on stdout
#   python3 daemon.py --resolve            "owner/name<TAB>branch" on stdin, "…<TAB>emoji" out
#   python3 daemon.py --sort               order the sessions by state, then name
#   python3 daemon.py --sort-name          order the sessions by name
#
# Rex going away is ordinary: the server restarts, the app updates. A cycle
# that cannot reach Rex changes nothing and the next one tries again, inside
# the same process.

import contextlib
import fcntl
import json
import os
import re
import shutil
import sys
import time

import rex_session
from rex_session import RexUnavailable, run

SLOT = "pr"


def base_dir(variable, fallback, *parts):
    """A directory under an XDG base directory, or under its usual default."""
    return os.path.join(
        os.environ.get(variable) or os.path.expanduser(fallback), *parts
    )


STATE = base_dir("XDG_STATE_HOME", "~/.local/state", "rex", "rex-pr-emoji")
CONFIG = os.path.join(
    base_dir("XDG_CONFIG_HOME", "~/.config", "rex", "rex-pr-emoji"), "config.lua"
)
SETUP_OPTIONS = os.path.join(STATE, "setup-options.json")
STATES = os.path.join(STATE, "states.json")
# Where the sorts log: an action starts them detached with stderr discarded.
DAEMON_LOG = os.path.join(STATE, "daemon.log")
# The lock that lets one sort move sessions at a time.
SORT_LOCK = os.path.join(STATE, "sort.lock")
# The shared label files label.lua keeps, one per session.
LABELS = base_dir("XDG_STATE_HOME", "~/.local/state", "rex", "labels")
# The label slots that put a glyph in front of the base, in label.lua's order.
LABEL_GLYPH_SLOTS = ("stack", "pr")

DEFAULT_INTERVAL = 120
MIN_INTERVAL = 60
DEFAULT_UNSTABLE = "ok"
GIT_TIMEOUT = 5
GH_TIMEOUT = 30
DEFAULT_SIGNOFF_TIMEOUT = 20

# A required check whose newest attempt ended this way is real breakage.
# ACTION_REQUIRED is missing, not broken: `mergeStateStatus` reports it as BLOCKED.
FAILING_RESULTS = frozenset(
    ["FAILURE", "TIMED_OUT", "CANCELLED", "STARTUP_FAILURE", "ERROR"]
)
RUNNING_STATUS = frozenset(["QUEUED", "IN_PROGRESS", "WAITING", "REQUESTED"])
MERGEABLE_STATUS = frozenset(["CLEAN", "BEHIND", "HAS_HOOKS"])
# A required check whose newest attempt ended this way asks for nothing more.
# GitHub merges over a skipped or neutral required check.
SATISFIED_RESULTS = frozenset(["SUCCESS", "NEUTRAL", "SKIPPED"])

EMOJI = {
    "no_pr": "❔",
    "merged": "🟣",
    "closed": "🚪",
    "draft": "📝",
    "queued": "🚂",
    "conflict": "⚠️",
    "failing_growing": "🟠",
    "failing": "❌",
    "running": "🟡",
    "review": "👀",
    "ejected": "🪃",
    "blocked": "🛑",
    "unstable": "🆗",
    "mergeable": "✅",
    "conversation": "💬",
    # The sign-off a `signoffCommand` reports, behind the blocker and its 💬.
    # These four name no blocker and take no sort rank: they say what a review
    # outside GitHub asks for, which the pull request itself cannot report.
    "signoff_not_required": "➖",
    "signoff_missing": "📭",
    "signoff_open": "🎫",
    "signoff_done": "🏁",
}
# Octicons, GitHub's own icon language, as a Nerd Font carries them. One of
# them is drawn for the merge queue. Codepoints from the Nerd Fonts glyph
# table rather than from memory; every one is a single cell, where an emoji is
# two, so a row of these is half the width.
NERD = {
    "no_pr": "\uF420",  # oct-question
    "merged": "\uF419",  # oct-git_merge
    "closed": "\uF4DC",  # oct-git_pull_request_closed
    "draft": "\uF4DD",  # oct-git_pull_request_draft
    "queued": "\uF4DB",  # oct-git_merge_queue
    "conflict": "\uF421",  # oct-alert
    "failing_growing": "\uF52F",  # oct-x_circle
    "failing": "\uF530",  # oct-x_circle_fill
    "running": "\uF46A",  # oct-sync
    "review": "\uF441",  # oct-eye
    "ejected": "\uF426",  # oct-sign_out
    "blocked": "\uF4F4",  # oct-no_entry
    "unstable": "\uF42E",  # oct-check
    "mergeable": "\uF4A4",  # oct-check_circle_fill
    "conversation": "\uF442",  # oct-comment_discussion
    # One shield family for the three sign-off states that ask for something,
    # so they tell each other apart by shape: the cell takes the blocker's
    # colour, and a glyph behind it is drawn in that same colour.
    "signoff_not_required": "\uF48B",  # oct-dash
    "signoff_missing": "\uF49C",  # oct-shield
    "signoff_open": "\uF513",  # oct-shield_x
    "signoff_done": "\uF510",  # oct-shield_check
}
ICON_SETS = {"emoji": EMOJI, "nerd": NERD}
DEFAULT_ICON_SET = "nerd"
SIGNOFF_PREFIX = "signoff_"
# What a `signoffCommand` may answer: the glyph table is the vocabulary, so a
# state nothing can draw is a state the hook cannot report.
SIGNOFF_STATES = frozenset(
    name[len(SIGNOFF_PREFIX) :] for name in EMOJI if name.startswith(SIGNOFF_PREFIX)
)
# The name of every blocker state, as a glyph table: `blocker_for` reads its
# verdict out of whatever table it is handed, so this one makes it answer with
# the name rather than the glyph. A sign-off is not a blocker and is left out.
STATE_NAMES = {name: name for name in EMOJI if not name.startswith(SIGNOFF_PREFIX)}

# The order `--sort` puts the sessions in: what a hand of yours is needed
# for first, then what waits on somebody else, then what has no pull request
# to speak of, then what is finished. A state the file does not record — a
# row nobody has answered for yet, or one with nothing to say — goes last.
SORT_ORDER = [
    "mergeable",  # ✅ press the button
    "unstable",  # 🆗 the same, once you decide the optional failures do not matter
    "conflict",  # ⚠️ rebase it
    "failing",  # ❌ fix it
    "failing_growing",  # 🟠 fix it, and more may be coming
    "ejected",  # 🪃 queue it again, once you know why it came back
    "conversation",  # 💬 answer the threads
    "blocked",  # 🛑 find out why
    "review",  # 👀 somebody else's turn
    "running",  # 🟡 CI's turn
    "queued",  # 🚂 the queue's turn
    "draft",  # 📝 not up for merging yet
    "no_pr",  # ❔ not up for anything yet
    "merged",  # 🟣 done
    "closed",  # 🚪 done with
]
SORT_RANK = {name: rank for rank, name in enumerate(SORT_ORDER)}


def icon_set(name, unstable):
    """The glyph for every state, with the `unstable` setting resolved into it.

    Carrying the resolved table instead of the setting keeps the choice in one
    place: nothing downstream has to know that UNSTABLE is configurable.
    """
    icons = dict(ICON_SETS.get(name) or ICON_SETS[DEFAULT_ICON_SET])
    if unstable == "warn":
        icons["unstable"] = icons["conflict"]
    elif unstable == "pass":
        icons["unstable"] = icons["mergeable"]
    return icons


DEFAULT_ICONS = icon_set(DEFAULT_ICON_SET, DEFAULT_UNSTABLE)


def log(message):
    sys.stderr.write(
        "%s pr-emoji: %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), message)
    )
    sys.stderr.flush()



def is_number(value):
    """True for a Lua number as JSON carries it; a boolean is not one."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def read_config(values):
    """(interval, icons) from the settings table, defaults for anything it does
    not set or sets to something unreadable."""
    interval, unstable, icons = DEFAULT_INTERVAL, DEFAULT_UNSTABLE, DEFAULT_ICON_SET
    found = values.get("refreshIntervalSeconds")
    if is_number(found):
        interval = int(found)
        if interval < MIN_INTERVAL:
            log(
                "refreshIntervalSeconds=%d raised to the %d s floor"
                % (interval, MIN_INTERVAL)
            )
            interval = MIN_INTERVAL
    if values.get("unstable") in ("ok", "pass", "warn"):
        unstable = values["unstable"]
    found = values.get("icons")
    if isinstance(found, str) and found in ICON_SETS:
        icons = found
    return interval, icon_set(icons, unstable)


def read_signoff(values):
    """(command, timeout) for the sign-off hook; an empty command means none.

    Read apart from the rest of the configuration because the hook is optional
    in a way the other settings are not: without a command nothing is run, no
    label grows a third glyph, and the cycle costs exactly what it did before.
    """
    command, timeout = "", DEFAULT_SIGNOFF_TIMEOUT
    found = values.get("signoffCommand")
    if isinstance(found, str) and found.strip():
        command = os.path.expanduser(found.strip())
    found = values.get("signoffTimeoutSeconds")
    if is_number(found) and found > 0:
        timeout = int(found)
    return command, timeout


class Settings(object):
    """What a cycle runs with: the interval, the resolved glyph table and the
    sign-off hook."""

    def __init__(self, values=None):
        values = values or {}
        self.interval, self.icons = read_config(values)
        self.signoff = read_signoff(values)


def read_setup_options(path):
    """The explicit overrides a setup call left behind; empty without them."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            options = json.load(handle)
    except (OSError, ValueError):
        return {}
    return options if isinstance(options, dict) else {}


def load_settings(previous):
    """config.lua, loaded by Rex's Lua, under the setup overrides.

    A config.lua Rex cannot load right now keeps the settings the daemon
    already runs with rather than falling back to the defaults mid-flight.
    """
    values = {}
    if os.path.exists(CONFIG):
        try:
            values = rex_session.load_lua_table(CONFIG)
        except (RexUnavailable, ValueError) as exc:
            log("config %s: %s; keeping the current settings" % (CONFIG, exc))
            return previous
    values.update(read_setup_options(SETUP_OPTIONS))
    return Settings(values)


# ---------------------------------------------------------------- pure decisions


def required_state(contexts, expected=()):
    """(failing, running, unsatisfied) over the newest attempt of every
    required check.

    A re-run keeps every earlier attempt in the rollup, so only the newest
    attempt of a check name counts, the way branch protection counts it. An
    attempt still in flight is the newest whatever its timestamp says: a queued
    run can report a `startedAt` days old.

    `expected` is the base branch's required contexts. One that has posted
    nothing at all is absent from the rollup rather than passing, and GitHub
    blocks the merge on it as "Expected - waiting for status to be reported",
    so it counts as running. A name counts as reported however GitHub marked
    it: a context whose `isRequired` says false while branch protection asks
    for the same name would otherwise stay pending for good.

    `unsatisfied` is [(name, result)] for every required check whose newest
    attempt did not succeed, sorted by name, with `EXPECTED` as the result of
    one that has reported nothing. It names what the row cannot: 🛑 says a pull
    request is blocked, and this says which check does the blocking, which is
    what a `signoffCommand` reads to tell a gate it cares about from one it
    does not. SKIPPED and NEUTRAL count as satisfied, the way GitHub counts
    them — a skipped required check does not block a merge.
    """
    latest = {}
    reported = set()
    for context in contexts:
        name = context.get("name") or context.get("context") or ""
        reported.add(name)
        if context.get("isRequired") is not True:
            continue
        at = (
            context.get("completedAt")
            or context.get("startedAt")
            or context.get("createdAt")
            or ""
        )
        result = context.get("conclusion") or context.get("state") or ""
        running = (
            context.get("status") in RUNNING_STATUS
            or (context.get("state") or "") == "PENDING"
        )
        rank = (running, at)
        if name not in latest or rank >= latest[name][0]:
            latest[name] = (rank, result, running)
    failing = any(result in FAILING_RESULTS for _, result, _ in latest.values())
    running = any(running for _, _, running in latest.values()) or any(
        name not in reported for name in expected
    )
    unsatisfied = {
        name: result
        for name, (_, result, _) in latest.items()
        if result not in SATISFIED_RESULTS
    }
    unsatisfied.update(
        (name, "EXPECTED") for name in expected if name not in reported
    )
    return failing, running, sorted(unsatisfied.items())


def blocker_for(pr, icons=DEFAULT_ICONS):
    """The one thing most worth doing about a pull request. First match wins.

    A branch with no pull request reads ❔, unless it is the default branch.
    An empty answer is reserved for a row with nothing to say — no branch, or
    a remote that is not GitHub, both of which `plan_publications` blanks, and
    the default branch with no pull request or a closed one — and for
    `UNKNOWN`, where GitHub has yet to compute mergeability and the next poll
    decides.

    `reviewDecision` is asked without `mergeStateStatus`: a missing review is a
    fact of its own, and GitHub reports it whether the merge state says
    BLOCKED, BEHIND or UNSTABLE. Gating it on BLOCKED would read ✅ for a pull
    request nobody has reviewed.

    🟠 separates a failure that is still growing from a settled one: while
    other required checks run, the list of what to fix is incomplete, and
    fixing it now invites a second pass.

    🚂 is read early because the queue owns the pull request while it holds
    it. The facts a queued pull request still reports are the ones the queue
    acts on itself, by throwing it out, which 🪃 then reports.

    🪃 is read late for the opposite reason: an ejection is a refusal rather
    than a fix, and every rung above it names something that would make the
    pull request acceptable again. What it replaces is the ✅ below it, where
    the merge group broke on another pull request and this one's own checks
    are green.
    """
    if pr.get("number") is None:
        # The trunk is where pull requests go, not where they come from.
        return "" if pr.get("on_default_branch") else icons["no_pr"]
    if pr.get("state") == "MERGED":
        return icons["merged"]
    if pr.get("state") == "CLOSED":
        # The trunk keeps whatever pull request last carried its name, and
        # `last: 1` goes on finding it for as long as the branch exists, so a
        # door on the default branch is history nobody acts on.
        return "" if pr.get("on_default_branch") else icons["closed"]
    if pr.get("isDraft"):
        return icons["draft"]
    if pr.get("in_merge_queue"):
        return icons["queued"]
    status = pr.get("mergeStateStatus")
    if status == "DIRTY":
        return icons["conflict"]
    if pr.get("required_failing"):
        return (
            icons["failing_growing"] if pr.get("required_running") else icons["failing"]
        )
    if pr.get("rollup") == "PENDING" or pr.get("required_running"):
        return icons["running"]
    if pr.get("reviewDecision") == "REVIEW_REQUIRED":
        return icons["review"]
    if pr.get("ejected"):
        return icons["ejected"]
    if status == "BLOCKED":
        return icons["blocked"]
    if status == "UNSTABLE":
        return icons["unstable"]
    if status in MERGEABLE_STATUS:
        return icons["mergeable"]
    return ""


def conversation_block(pull):
    """True when the base branch asks for resolved conversations and a thread
    is still open.

    An unresolved thread is ordinary on a pull request whose base branch never
    asks about it, so the protection rule decides whether it means anything. A
    rule the token cannot read is a null rule, which answers False and leaves
    the pull request on 🛑 — the fallback `requiredStatusCheckContexts`
    already gets, and the one a repository governed by rulesets rather than
    branch protection gets too.

    Only the first hundred threads are asked for. Past that the answer is 🛑
    again, never a 💬 the pull request has not been shown to have earned.
    GitHub counts an outdated thread as unresolved, so `isOutdated` decides
    nothing here.
    """
    rule = (pull.get("baseRef") or {}).get("branchProtectionRule") or {}
    if not rule.get("requiresConversationResolution"):
        return False
    threads = (pull.get("reviewThreads") or {}).get("nodes") or []
    return any(thread.get("isResolved") is False for thread in threads)


def queue_ejection(node):
    """True when the last thing that happened to this pull request was the
    merge queue letting go of it, and not by merging it.

    The timeline is the state file, and GitHub keeps it. `timelineItems` asks
    which of four things happened most recently — the queue took it, the queue
    let it go, somebody pushed, somebody force-pushed — so a fix clears this
    and so does queueing it again, with nothing remembered between cycles.

    Every exit from the queue emits the same removal event, and `reason` tells
    them apart: `merged` means it worked, `manual` means a person took it out
    and knows. Every other reason counts, including one GitHub has yet to
    invent, because an unfamiliar reason that fell through would read ✅ about
    a pull request nothing is going to merge. A removal with no reason
    recorded is no evidence, and says nothing.
    """
    items = (node.get("timelineItems") or {}).get("nodes") or []
    newest = (items[-1] if items else None) or {}
    if newest.get("__typename") != "RemovedFromMergeQueueEvent":
        return False
    reason = newest.get("reason") or ""
    return bool(reason) and reason not in ("merged", "manual")


def verdict_for(pr):
    """(state, conversation): the blocker by name, and whether 💬 rides along.

    A missing review and an unresolved conversation are two errands for two
    people: the reviewer who has not looked yet, and whoever answers the
    threads an earlier reviewer or a review bot left behind. One emoji cannot
    ask for both, so 💬 is the one modifier that rides along, and the token
    is never wider than two.

    🛑 is replaced rather than suffixed: it means "blocked, and this plugin
    cannot say why", and open conversations say why. An empty verdict keeps
    its emptiness — UNKNOWN has to go on falling through to whatever the row
    already shows — and a draft swallows 💬 the way it swallows every other
    blocker.
    """
    state = blocker_for(pr, STATE_NAMES)
    if not state or pr.get("isDraft") or not pr.get("conversation_block"):
        return state, False
    if state == "blocked":
        return "conversation", False
    return state, True


def emoji_for(pr, icons=DEFAULT_ICONS):
    """The blocker's glyph, 💬 after it when conversations are open too, and
    the sign-off glyph behind both.

    A row with nothing to say keeps its emptiness: a sign-off glyph on its own
    would report a review of a pull request whose own state went unsaid. A
    draft swallows the sign-off the way it swallows 💬 — the hook is not even
    asked about a draft — and a sign-off nobody answered for draws nothing.
    """
    state, conversation = verdict_for(pr)
    if not state:
        return ""
    glyph = icons[state] + (icons["conversation"] if conversation else "")
    if pr.get("isDraft"):
        return glyph
    return glyph + (icons.get(SIGNOFF_PREFIX + (pr.get("signoff") or "")) or "")


def signoff_input(prs):
    """The hook's stdin, one line per open, undrafted pull request:
    `slug<TAB>branch<TAB>number<TAB>review<TAB>merge state<TAB>unsatisfied`.

    Only the rows whose answer a glyph could show are sent. A merged, closed or
    drafted pull request, and a branch with none at all, are left out, so the
    hook is never asked a question the row would swallow.

    The columns are append-only: a hook that reads the first three goes on
    working whatever is added behind them. The verdict is not among them — it
    now carries the sign-off glyph itself, so passing it in would ask the hook
    to answer with what it was given.

    `unsatisfied` names the required checks that have yet to pass, as
    `name=RESULT` joined by `;`. `reviewDecision` alone cannot report a review
    that a required check asks for and a bot has already approved: GitHub
    answers APPROVED while the check stands at ACTION_REQUIRED. The check names
    say which gate is open, and which of them means a human review is the
    hook's business, not this plugin's.

    It is empty where nothing is unsatisfied and where the plugin did not ask:
    the second query covers the pull requests that report a failure or are
    BLOCKED, which is every one a gate is holding, but not one the merge queue
    is holding.
    """
    lines = []
    for pr in prs:
        if pr.get("number") is None or pr.get("state") != "OPEN" or pr.get("isDraft"):
            continue
        lines.append(
            "%s\t%s\t%d\t%s\t%s\t%s\n"
            % (
                pr["slug"],
                pr["branch"],
                pr["number"],
                pr.get("reviewDecision") or "",
                pr.get("mergeStateStatus") or "",
                unsatisfied_column(pr.get("required_unsatisfied") or ()),
            )
        )
    return "".join(lines)


def unsatisfied_column(unsatisfied):
    """[(name, result)] as `name=RESULT;name=RESULT`.

    A check name is free text, so `;`, `=` and the column separators are
    replaced by a space in it rather than allowed to shift a field. A hook
    matching a name by substring reads the same either way.
    """
    return ";".join(
        "%s=%s" % (column_safe(name), column_safe(result))
        for name, result in unsatisfied
    )


def column_safe(text):
    return re.sub(r"[;=\t\r\n]", " ", str(text)).strip()


def parse_signoff(text):
    """({(slug, branch): state}, [unknown state, ...]) from the hook's stdout.

    One `slug<TAB>branch<TAB>state` line per answer. A line of another shape is
    dropped, and so is a state no glyph answers for — the label then goes
    without a sign-off glyph, which is what an unanswered row gets everywhere
    else. The unknown names are returned rather than logged, so the
    caller does the talking and this stays a decision.
    """
    states, unknown = {}, []
    for line in text.splitlines():
        parts = [part.strip() for part in line.split("\t")]
        if len(parts) != 3 or not parts[0] or not parts[1]:
            continue
        slug, branch, state = parts
        if state not in SIGNOFF_STATES:
            unknown.append(state)
            continue
        states[(slug, branch)] = state
    return states, unknown


def describe_errors(errors):
    """The `errors` array of a GraphQL response as one log line."""
    parts = []
    for error in errors or []:
        message = str(error.get("message", "")).strip() or json.dumps(error)
        path = error.get("path")
        if path:
            message += " [at %s]" % "/".join(str(step) for step in path)
        parts.append(message)
    return "; ".join(parts) or "no error detail"


def lookup_query(pairs):
    """The branch lookup for every repository at once, one alias per branch."""
    body = []
    for repo_index, (slug, branches) in enumerate(group_branches(pairs)):
        owner, name = slug.split("/", 1)
        fields = []
        for branch_index, branch in enumerate(branches):
            fields.append(
                "b%d: pullRequests(headRefName: %s, last: 1, orderBy: {field: CREATED_AT, direction: ASC}) "
                "{ nodes { number isDraft state mergeStateStatus reviewDecision isInMergeQueue "
                "timelineItems(last: 1, itemTypes: [ADDED_TO_MERGE_QUEUE_EVENT, "
                "REMOVED_FROM_MERGE_QUEUE_EVENT, PULL_REQUEST_COMMIT, HEAD_REF_FORCE_PUSHED_EVENT]) "
                "{ nodes { __typename ... on RemovedFromMergeQueueEvent { reason } } } "
                "commits(last: 1) "
                "{ nodes { commit { statusCheckRollup { state } } } } } }"
                % (branch_index, json.dumps(branch))
            )
        body.append(
            "r%d: repository(owner: %s, name: %s) { defaultBranchRef { name } %s }"
            % (repo_index, json.dumps(owner), json.dumps(name), " ".join(fields))
        )
    return "query { %s }" % " ".join(body)


def group_branches(pairs):
    """[(slug, [branch, ...])] in the order the aliases use."""
    grouped = []
    for slug, branch in pairs:
        if grouped and grouped[-1][0] == slug:
            grouped[-1][1].append(branch)
        else:
            grouped.append((slug, [branch]))
    return grouped


def parse_lookup(data, pairs):
    """(prs, unanswered) from the branch lookup's `data`.

    A branch whose alias came back null was not answered — GitHub reported an
    error for it — which is not the same as having no pull request. Its caller
    must leave that branch alone rather than publish an empty emoji.
    """
    prs, unanswered = [], []
    data = data or {}
    for repo_index, (slug, branches) in enumerate(group_branches(pairs)):
        repo = data.get("r%d" % repo_index)
        default_branch = ((repo or {}).get("defaultBranchRef") or {}).get("name") or ""
        for branch_index, branch in enumerate(branches):
            field = repo.get("b%d" % branch_index) if repo is not None else None
            if field is None:
                unanswered.append((slug, branch))
                continue
            nodes = field.get("nodes") or []
            pr = {
                "slug": slug,
                "branch": branch,
                "number": None,
                "on_default_branch": bool(default_branch) and branch == default_branch,
            }
            if nodes:
                node = nodes[0]
                commits = (node.get("commits") or {}).get("nodes") or []
                commit = (commits[0] or {}).get("commit") if commits else None
                rollup = ((commit or {}).get("statusCheckRollup") or {}).get("state")
                pr.update(
                    number=node.get("number"),
                    isDraft=node.get("isDraft"),
                    state=node.get("state"),
                    mergeStateStatus=node.get("mergeStateStatus"),
                    reviewDecision=node.get("reviewDecision") or "",
                    rollup=rollup or "",
                    in_merge_queue=node.get("isInMergeQueue") is True,
                    ejected=queue_ejection(node),
                )
            prs.append(pr)
    return prs, unanswered


def required_targets(prs):
    """The open pull requests whose checks need a closer look, in alias order.

    `statusCheckRollup.state` cannot answer the ❌/🟡/🛑 question on its own:
    GitHub reports FAILURE for the whole rollup as soon as one context fails,
    however many are still queued, and one failing optional check is enough.

    A BLOCKED pull request needs the same look: a required context that has
    posted nothing leaves no trace in the rollup, so a clean-looking BLOCKED
    pull request can still be waiting for a required check.

    A pull request the merge queue holds is skipped: whatever merge state it
    reports, 🚂 is already its whole verdict, so the closer look would buy
    nothing. That also keeps 💬 off it, since conversations are read by the
    same request.
    """
    targets = set()
    for pr in prs:
        if pr.get("state") != "OPEN":
            continue
        if pr.get("in_merge_queue"):
            continue
        if (
            pr.get("rollup") in ("FAILURE", "ERROR")
            or pr.get("mergeStateStatus") == "BLOCKED"
        ):
            targets.add((pr["slug"], pr["number"]))
    return sorted(targets)


def required_query(targets):
    """isRequired(pullRequestNumber:) on every check of every target, plus what
    the base branch requires, one request.

    `requiredStatusCheckContexts` names the checks that have to pass, whether
    or not they have reported: a required context missing from the rollup is
    the difference between 🟡 and 🛑. `requiresConversationResolution` rides
    along in the same rule, and the threads in the same pull request, so 💬
    costs no request of its own.
    """
    body = []
    for index, (slug, number) in enumerate(targets):
        owner, name = slug.split("/", 1)
        body.append(
            "p%d: repository(owner: %s, name: %s) "
            "{ pullRequest(number: %d) "
            "{ baseRef { branchProtectionRule { requiredStatusCheckContexts "
            "requiresConversationResolution } } "
            "reviewThreads(first: 100) { nodes { isResolved } } "
            "commits(last: 1) { nodes { commit { statusCheckRollup "
            "{ contexts(first: 100) { nodes { __typename "
            "... on CheckRun { name status conclusion startedAt completedAt isRequired(pullRequestNumber: %d) } "
            "... on StatusContext { context state createdAt isRequired(pullRequestNumber: %d) } } } } } } } } }"
            % (index, json.dumps(owner), json.dumps(name), number, number, number)
        )
    return "query { %s }" % " ".join(body)


def parse_required(data, targets):
    """{(slug, number): (failing, running)} for the targets the answer covers.

    A token that cannot read the base branch's protection gets a null rule,
    which leaves the expected contexts empty: the verdict then rests on the
    checks that did report.
    """
    marks = {}
    data = data or {}
    for index, target in enumerate(targets):
        repo = data.get("p%d" % index)
        if repo is None:
            continue
        pull = repo.get("pullRequest")
        if pull is None:
            continue
        commits = (pull.get("commits") or {}).get("nodes") or []
        commit = (commits[0] or {}).get("commit") if commits else None
        rollup = (commit or {}).get("statusCheckRollup") or {}
        contexts = (rollup.get("contexts") or {}).get("nodes") or []
        rule = (pull.get("baseRef") or {}).get("branchProtectionRule") or {}
        expected = rule.get("requiredStatusCheckContexts") or []
        marks[target] = required_state(contexts, expected) + (
            conversation_block(pull),
        )
    return marks


def apply_marks(prs, marks):
    """Write every pull request's required-check marks onto it.

    Apart from `decide` because the sign-off hook is asked first and is told
    which required checks have yet to pass: the marks have to reach the pull
    requests before either of them reads one. Writing them twice writes the
    same values, so `decide` goes on doing it for a caller that has not.

    A pull request the required-check query did not answer for keeps the
    defaults, which name no check and blame none.
    """
    for pr in prs:
        failing, running, unsatisfied, conversations = marks.get(
            (pr["slug"], pr.get("number")), (False, False, (), False)
        )
        pr["required_failing"], pr["required_running"] = failing, running
        pr["required_unsatisfied"] = unsatisfied
        pr["conversation_block"] = conversations


def decide(prs, marks, icons=DEFAULT_ICONS, signoffs=None):
    """{(slug, branch): emoji} from the pull requests, their required-check
    marks and the sign-off states the hook answered with.

    A pull request the required-check query did not answer for keeps the
    defaults, so it loses only its ❌, 🟠, 🟡 and 💬 verdicts and stays on 🛑.

    An open pull request no row of `blocker_for` matched gets no verdict at all,
    which leaves its emoji alone rather than erasing it. `UNKNOWN` is GitHub
    asking to be asked again — it invalidates mergeability whenever the base
    branch moves, and computes it only when something requests it, so the very
    query that reports `UNKNOWN` is what makes the next one exact. Publishing
    an empty token for that clears the row, and a status this plugin does not
    recognise is no better a reason to erase a good emoji.
    """
    apply_marks(prs, marks)
    verdicts = {}
    for pr in prs:
        pr["signoff"] = (signoffs or {}).get((pr["slug"], pr["branch"]), "")
        emoji = emoji_for(pr, icons)
        if not emoji and pr.get("number") is not None and pr.get("state") == "OPEN":
            continue
        verdicts[(pr["slug"], pr["branch"])] = emoji
    return verdicts


def states_of(prs, verdicts):
    """{(slug, branch): state name} for the pull requests `decide` gave a verdict.

    The name is what `--sort` ranks by, where the glyph is what the row shows:
    the same state carries a different glyph in each icon set, and 🆗 borrows
    ⚠️ or ✅ under the `unstable` setting, so the glyph alone cannot be read
    back into a rank. An empty verdict records an empty name, which sorts last.
    """
    return {
        (pr["slug"], pr["branch"]): verdict_for(pr)[0]
        for pr in prs
        if (pr["slug"], pr["branch"]) in verdicts
    }


def plan_states(rows, states, previous, unpublished=()):
    """{session_id: state name} to write after a cycle.

    A session whose checkout Rex could not report, whose branch GitHub did not
    answer for, or whose label could not be published keeps the state it had,
    the way its label keeps showing it; a session that is gone is dropped, so
    the file never outgrows the session list; a session with nothing to say
    records an empty name.
    """
    plan = {}
    for session_id, slug, branch in rows:
        if session_id in unpublished or slug is None:
            if session_id in previous:
                plan[session_id] = previous[session_id]
        elif not slug or not branch:
            plan[session_id] = ""
        elif (slug, branch) in states:
            plan[session_id] = states[(slug, branch)]
        elif session_id in previous:
            plan[session_id] = previous[session_id]
    return plan


def plan_publications(rows, verdicts):
    """[(session_id, glyph or None)] — None means leave that label alone.

    A row is (session_id, slug, branch). A slug of None is a session Rex could
    not report a checkout for: nothing is known about it, so its label keeps
    what it shows. An empty slug or branch is a session that has nothing to
    show — no focused block, no directory, no GitHub remote, a detached head —
    and clears the slot. A branch GitHub did not answer for keeps its glyph
    too: clearing it here would blank every label over one failed request.
    """
    plan = []
    for session_id, slug, branch in rows:
        if slug is None:
            plan.append((session_id, None))
        elif not slug or not branch:
            plan.append((session_id, ""))
        elif (slug, branch) in verdicts:
            plan.append((session_id, verdicts[(slug, branch)]))
        else:
            plan.append((session_id, None))
    return plan


# --------------------------------------------------------------------- the world


def gh_graphql(query):
    """(data, errors).

    `gh api graphql` exits 1 whenever the response carries an `errors` array,
    even when it also carries usable data, so the exit code alone cannot say
    whether the answer is worth reading. Partial data is worth reading.
    """
    rc, out, err = run(["gh", "api", "graphql", "-f", "query=" + query], GH_TIMEOUT)
    try:
        body = json.loads(out)
    except ValueError:
        body = None
    if not isinstance(body, dict):
        detail = err.strip() or "gh api graphql exited %d with no output" % rc
        return None, [{"message": detail}]
    return body.get("data"), body.get("errors") or []


def run_signoff(command, timeout, text):
    """{(slug, branch): state} from the sign-off hook; empty whenever it cannot
    answer.

    The command runs as one argv with no shell, so nothing in the configured
    string is interpreted, and every row goes to its stdin at once: one
    subprocess a cycle, however many worktrees are open. A hook that times out,
    exits non-zero or cannot be run costs its own glyph and nothing else — the
    pull request state is already decided without it.
    """
    rc, out, err = run([command], timeout, text)
    if rc != 0:
        log(
            "signoffCommand exited %d: %s"
            % (rc, err.strip().splitlines()[-1] if err.strip() else "no output")
        )
        return {}
    states, unknown = parse_signoff(out)
    if unknown:
        log(
            "signoffCommand answered with %s, which no glyph draws"
            % ", ".join(sorted(set(unknown)))
        )
    return states


def resolve(pairs, icons=DEFAULT_ICONS, signoff=None):
    """({(slug, branch): emoji}, {(slug, branch): state}) for the branches
    GitHub answered for.

    `signoff` is the (command, timeout) pair `read_signoff` returns. Without a
    command no hook runs at all.

    Every failure is contained: an unanswered branch is simply absent, and an
    unanswered required-check query only loses the ❌ and 🟡 verdicts of that
    pull request, leaving it on 🛑.
    """
    data, errors = gh_graphql(lookup_query(pairs))
    if errors:
        log("branch lookup reported: %s" % describe_errors(errors))
    prs, unanswered = parse_lookup(data, pairs)
    if unanswered:
        log(
            "no answer for %d branch(es): %s"
            % (len(unanswered), ", ".join("%s %s" % pair for pair in unanswered))
        )
    targets = required_targets(prs)
    marks = {}
    if targets:
        data, errors = gh_graphql(required_query(targets))
        if errors:
            log("required-check query reported: %s" % describe_errors(errors))
        marks = parse_required(data, targets)
        missing = [target for target in targets if target not in marks]
        if missing:
            log(
                "no required checks for %s, ❌ and 🟡 fall back to 🛑"
                % ", ".join("%s#%d" % target for target in missing)
            )
    signoffs = {}
    command, timeout = signoff or ("", DEFAULT_SIGNOFF_TIMEOUT)
    if command:
        apply_marks(prs, marks)
        text = signoff_input(prs)
        if text:
            signoffs = run_signoff(command, timeout, text)
    verdicts = decide(prs, marks, icons, signoffs)
    return verdicts, states_of(prs, verdicts)


def slug_from_url(url):
    """owner/name for a github.com remote URL, empty for anything else."""
    for prefix in ("git@github.com:", "ssh://git@github.com/", "https://github.com/"):
        if url.startswith(prefix):
            url = url[len(prefix):]
            break
    else:
        return ""
    if url.endswith(".git"):
        url = url[: -len(".git")]
    parts = url.rstrip("/").split("/")
    return "/".join(parts) if len(parts) == 2 and all(parts) else ""


UNAVAILABLE = (None, None)


def git_branch(path):
    """(answered, branch): a detached head answers with no branch, a git that
    timed out or could not run does not answer."""
    rc, out, _ = run(["git", "-C", path, "branch", "--show-current"], GIT_TIMEOUT)
    if rc in (124, 127):
        return False, ""
    return True, (out.strip() if rc == 0 else "")


def github_slug(path):
    """(answered, owner/name) for a github.com origin, empty for anything else."""
    rc, out, _ = run(["git", "-C", path, "remote", "get-url", "origin"], GIT_TIMEOUT)
    if rc in (124, 127):
        return False, ""
    return True, (slug_from_url(out.strip()) if rc == 0 else "")


def checkout_of(session_id):
    """(slug, branch) of the checkout the session's focused block works in.

    ("", "") is an answer: no focused block, no directory, a directory that is
    not a GitHub checkout or one with a detached head. (None, None) is the
    absence of one: Rex or git could not say, and the label stays as it is.
    """
    try:
        block = rex_session.focused_block(session_id)
        path = rex_session.block_pwd(session_id, block) if block else ""
    except RexUnavailable as exc:
        log("session %s: %s" % (session_id, exc))
        return UNAVAILABLE
    if not path or not os.path.isdir(path):
        return "", ""
    answered, branch = git_branch(path)
    if not answered:
        return UNAVAILABLE
    if not branch:
        return "", ""
    answered, slug = github_slug(path)
    if not answered:
        return UNAVAILABLE
    return (slug, branch) if slug else ("", "")


def publish(session_id, glyph):
    """True once the session's label carries the glyph in its `pr` slot."""
    try:
        rex_session.update_label(session_id, SLOT, glyph)
    except RexUnavailable as exc:
        log("session %s: %s" % (session_id, exc))
        return False
    return True


def cycle(settings):
    """One cycle. Raises RexUnavailable when Rex cannot list its sessions."""
    sessions = rex_session.list_sessions()
    rows = [(session["id"],) + checkout_of(session["id"]) for session in sessions]

    pairs = sorted({(slug, branch) for _, slug, branch in rows if slug and branch})
    verdicts, states = (
        resolve(pairs, settings.icons, settings.signoff) if pairs else ({}, {})
    )

    unpublished = set()
    skipped = 0
    for session_id, glyph in plan_publications(rows, verdicts):
        if glyph is None:
            skipped += 1
        elif not publish(session_id, glyph):
            unpublished.add(session_id)
    save_states(plan_states(rows, states, load_states(), unpublished))
    if skipped:
        log("%d session(s) keep their last glyph until a cycle answers" % skipped)


def guarded_cycle(settings):
    """One cycle, with an unexpected answer contained. False only when Rex
    itself is unreachable.

    A payload no parser expected must cost one cycle, not the daemon: without a
    daemon nothing refreshes the labels.
    """
    try:
        cycle(settings)
    except RexUnavailable as exc:
        log("rex unavailable: %s" % exc)
        return False
    except Exception as exc:
        log("cycle failed: %r" % exc)
    return True


def run_loop(sleep=time.sleep):
    """Cycle forever. A Rex that is down costs the cycles it is down for and
    nothing more: the loop keeps its settings and tries again an interval later,
    so labels refresh as soon as Rex is back, without a restart of this job."""
    settings = Settings()
    while True:
        settings = load_settings(settings)
        guarded_cycle(settings)
        sleep(settings.interval)


def read_pairs(stream, slug=None):
    """Sorted (slug, branch) pairs from "owner/name<TAB>branch" lines on a
    stream, or from bare branch names when one slug covers all of them."""
    pairs = set()
    for line in stream:
        line = line.strip()
        if not line:
            continue
        if slug:
            pairs.add((slug, line))
        elif "\t" in line:
            left, right = line.split("\t", 1)
            if left.strip() and right.strip():
                pairs.add((left.strip(), right.strip()))
    return sorted(pairs)


def print_verdicts(pairs, icons, with_slug, signoff=None):
    verdicts, _ = resolve(pairs, icons, signoff)
    for slug, branch in pairs:
        emoji = verdicts.get((slug, branch), "")
        if with_slug:
            print("%s\t%s\t%s" % (slug, branch, emoji))
        else:
            print("%s\t%s" % (branch, emoji))




# ------------------------------------------------------------- the states file


def load_states():
    """{session_id: state name} as the last cycle wrote it; empty without one."""
    try:
        with open(STATES, "r", encoding="utf-8") as handle:
            document = json.load(handle)
    except (OSError, ValueError):
        return {}
    states = document.get("states") if isinstance(document, dict) else None
    if not isinstance(states, dict):
        return {}
    return {
        key: value
        for key, value in states.items()
        if isinstance(key, str) and isinstance(value, str)
    }


def save_states(states):
    """Write the states file whole, through a rename, so a sort that reads it
    mid-cycle sees the last complete one."""
    temporary = STATES + ".tmp"
    try:
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump({"version": 1, "states": states}, handle, indent=2, sort_keys=True)
        os.replace(temporary, STATES)
    except OSError as exc:
        log("states file: %s" % exc)
        try:
            os.remove(temporary)
        except OSError:
            pass



# ------------------------------------------------------------------- the sort


def load_label_record(session_id):
    """The session's shared label file as label.lua keeps it; None for a
    session that has none, or one that cannot be read."""
    if not session_id or "/" in session_id or session_id.startswith("."):
        return None
    try:
        with open(os.path.join(LABELS, session_id + ".json"), encoding="utf-8") as handle:
            record = json.load(handle)
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def label_prefix(record):
    """The glyphs label.lua composes in front of the base, adjoined."""
    return "".join(
        glyph
        for glyph in (record.get(slot) for slot in LABEL_GLYPH_SLOTS)
        if isinstance(glyph, str) and glyph
    )


def strip_prefix(label, prefix):
    """The label without the glyphs it was composed with, the way label.lua
    reads a rename: only a leading prefix followed by its space counts."""
    if not prefix:
        return label
    if label.startswith(prefix + " "):
        return label[len(prefix) + 1 :]
    return "" if label == prefix else label


def base_name(label, record):
    """What a session is called without its glyphs, as label.lua would read it.

    A label that still reads what label.lua last `written` is named by its
    base. One that does not was renamed by hand: its old prefix comes off its
    front where it still leads it. A session label.lua never wrote is named by
    the label it shows.
    """
    base = record.get("base") if record else None
    if not isinstance(base, str):
        return label
    written = record.get("written")
    if not isinstance(written, str) or label == written:
        return base
    return strip_prefix(label, label_prefix(record))


def session_names(sessions):
    """{session_id: case-folded base name} for every session."""
    return {
        session["id"]: base_name(
            session["label"], load_label_record(session["id"])
        ).casefold()
        for session in sessions
    }


def by_state(states, names):
    """The key for `--sort`: the state's rank in SORT_ORDER first, one past the
    end for a state the file does not know, then the name inside a state."""
    return lambda session_id: (
        SORT_RANK.get(states.get(session_id, ""), len(SORT_ORDER)),
        names[session_id],
    )


def by_name(names):
    """The key for `--sort-name`."""
    return names.__getitem__


def increasing_run(order, wanted):
    """The largest set of sessions already in the relative order `wanted` asks
    for: the longest increasing subsequence of their wanted positions. These
    stay where they are; only the rest need a move."""
    position = {session_id: at for at, session_id in enumerate(wanted)}
    ranks = [position[session_id] for session_id in order]
    length = [1] * len(ranks)
    before = [None] * len(ranks)
    for at in range(len(ranks)):
        for earlier in range(at):
            if ranks[earlier] < ranks[at] and length[earlier] + 1 > length[at]:
                length[at], before[at] = length[earlier] + 1, earlier
    kept = set()
    at = max(range(len(ranks)), key=length.__getitem__) if ranks else None
    while at is not None:
        kept.add(order[at])
        at = before[at]
    return kept


def move_plan(order, wanted):
    """[(session_id, one-based index)]: the `rex session move` calls that turn
    `order` into `wanted`, in the order they have to be sent.

    Only a session outside the longest run already in order moves, so a list
    that is already ordered moves nothing. Each one lands right behind the
    session `wanted` puts before it, or first, and the index is where that is
    once every earlier move has been made.
    """
    kept = increasing_run(order, wanted)
    current = list(order)
    plan = []
    for at, session_id in enumerate(wanted):
        if session_id in kept:
            continue
        current.remove(session_id)
        index = current.index(wanted[at - 1]) + 1 if at else 0
        current.insert(index, session_id)
        plan.append((session_id, index + 1))
    return plan


@contextlib.contextmanager
def sort_lock(what):
    """Hold the exclusive lock on SORT_LOCK, waiting for a sort that holds it
    to finish. A sort that cannot open the lock file runs unlocked."""
    try:
        handle = open(SORT_LOCK, "a")
    except OSError as exc:
        log("sort by %s: no lock, sorting anyway: %s" % (what, exc))
        yield
        return
    with handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("sort by %s: waiting for another sort" % what)
            fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def log_to_daemon_log():
    """Point stderr, log lines and tracebacks alike, at the end of DAEMON_LOG;
    keep the stderr there is when it cannot be opened."""
    try:
        target = os.open(DAEMON_LOG, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    except OSError as exc:
        log("cannot open %s: %s" % (DAEMON_LOG, exc))
        return
    sys.stderr.flush()
    os.dup2(target, sys.stderr.fileno())
    os.close(target)


def sort_sessions(what):
    """Order Rex's sessions by state (`what` = "state") or by name, one sort at
    a time: a sort that overlaps another waits for it, then lists the sessions
    afresh. Reads the states file and Rex's session list; changes no label and
    asks no GitHub. False when Rex cannot list the sessions or refuses a move."""
    with sort_lock(what):
        return sort_unlocked(what)


def sort_unlocked(what):
    try:
        sessions = rex_session.list_sessions()
    except RexUnavailable as exc:
        log("sort by %s: %s" % (what, exc))
        return False
    order = [session["id"] for session in sessions]
    names = session_names(sessions)
    key = by_state(load_states(), names) if what == "state" else by_name(names)
    plan = move_plan(order, sorted(order, key=key))
    if not plan:
        log("sort by %s: already in order" % what)
        return True
    for number, (session_id, index) in enumerate(plan, start=1):
        try:
            rex_session.move_session(session_id, index)
        except RexUnavailable as exc:
            log(
                "sort by %s: stopped after %d of %d moves: %s"
                % (what, number - 1, len(plan), exc)
            )
            return False
    log("sort by %s: %d moves" % (what, len(plan)))
    return True


def main(argv):
    try:
        os.makedirs(STATE, exist_ok=True)
    except OSError:
        pass
    command = argv[0] if argv else ""

    if command in ("--sort", "--sort-name"):
        # The sort reads the last cycle's states file and Rex's own list;
        # it needs no gh and makes no request to GitHub.
        log_to_daemon_log()
        return 0 if sort_sessions("state" if command == "--sort" else "name") else 1

    if not shutil.which("gh"):
        log("gh is required; not starting")
        return 1

    settings = load_settings(Settings())
    if command == "--query":
        if len(argv) < 2 or "/" not in argv[1]:
            log("usage: daemon.py --query owner/name")
            return 2
        print_verdicts(
            read_pairs(sys.stdin, argv[1]),
            settings.icons,
            with_slug=False,
            signoff=settings.signoff,
        )
        return 0
    if command == "--resolve":
        print_verdicts(
            read_pairs(sys.stdin), settings.icons, with_slug=True, signoff=settings.signoff
        )
        return 0
    if command == "--once":
        guarded_cycle(settings)
        return 0

    log(
        "started pid %d, interval %ds, unstable=%s, signoff=%s, rex=%s"
        % (
            os.getpid(),
            settings.interval,
            settings.icons["unstable"],
            settings.signoff[0] or "none",
            rex_session.rex_binary(),
        )
    )
    try:
        run_loop()
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
