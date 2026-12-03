#!/usr/bin/env python3
# Offline tests for the decisions the daemon makes and the Rex it talks to:
#
#   python3 -m unittest discover
#
# Rex is a stub executable on REX_BIN and gh a stub on PATH, both answering
# from the files a test writes, so a whole cycle runs without either. label.lua
# and load_config.lua run under a host Lua interpreter (`lua` on PATH, or LUA
# naming one) with the Rex API they call mocked by fixtures/lua/rex_host.lua.
#
# The payloads under fixtures/ are GitHub GraphQL responses recorded from real
# pull requests, with owners, repositories, branches, pull request numbers and
# check names replaced by neutral ones and most of the passing optional checks
# dropped. Their shape, states and timestamps are untouched.
#
# Aliases p0, p1 and p2 of required_checks.json carry no `baseRef`, which is
# also the shape a token that cannot read the base branch's protection gets.
# p3 carries one, and one of its required contexts has yet to report. p4 is a
# pull request whose base branch requires conversation resolution: every
# required check has reported and passed, and one of its nine threads is open.
#
# lookup.json carries no `reviewDecision`, so it also covers a base branch that
# asks for no reviews. The 👀 cases are unit tests below. Its `defaultBranchRef`
# is the one field added by hand, so the recorded response covers the rule that
# keeps a door off the trunk. It also carries neither `isInMergeQueue` nor
# `timelineItems`, which is the shape of a repository with no merge queue.
#
# lookup_queue.json is the exception: it is built by hand, in the shape the
# recorded queries answer with. A pull request the merge queue has thrown out
# is a short-lived state, and none was open in any repository searched when
# this was written, so the ejected aliases could not be recorded from one.

import json
import os
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import daemon
import rex_session

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")

APP = "octo-org/app"
SERVICE = "octo-org/service"

# The branches behind the recorded aliases, in the sorted order the query uses.
PAIRS = [
    (APP, "feature/a-clean"),  # r0 b0: #101 OPEN CLEAN, checks passed
    (APP, "feature/b-clean"),  # r0 b1: #102 OPEN CLEAN, checks passed
    (APP, "feature/c-blocked"),  # r0 b2: #104 OPEN BLOCKED, rollup FAILURE
    (APP, "feature/d-unstable"),  # r0 b3: #103 OPEN UNSTABLE, rollup FAILURE
    (APP, "main"),  # r0 b4: #105 CLOSED
    (SERVICE, "feature/e-clean"),  # r1 b0: #201 OPEN CLEAN
    (SERVICE, "feature/f-clean"),  # r1 b1: #202 OPEN CLEAN
    (SERVICE, "feature/g-clean"),  # r1 b2: #203 OPEN CLEAN
    (SERVICE, "feature/h-blocked"),  # r1 b3: #204 OPEN BLOCKED, rollup FAILURE
    (SERVICE, "main"),  # r1 b4: #205 CLOSED
    (SERVICE, "no-pr"),  # r1 b5: no pull request
]


# The branches behind lookup_queue.json, in the order its aliases use.
QUEUE_PAIRS = [
    (APP, "feature/queued"),  # r0 b0: #110 OPEN, in the merge queue
    (APP, "feature/ejected"),  # r0 b1: #111 OPEN CLEAN, ejected, failed_checks
    (APP, "feature/ejected-conflict"),  # r0 b2: #112 OPEN DIRTY, merge_conflict
    (APP, "feature/merged-by-the-queue"),  # r0 b3: #113 MERGED, reason merged
    (APP, "feature/pushed-after"),  # r0 b4: #114 OPEN CLEAN, pushed since
]


# Most tests below name the emoji, so they ask for that set by name. The
# daemon's own default is the Nerd Font one, whose glyphs are private-use
# codepoints that no assertion could be read from.
EMOJI = daemon.EMOJI


def emoji_for(pr, icons=EMOJI):
    return daemon.emoji_for(pr, icons)


def decide(prs, marks, icons=EMOJI, signoffs=None):
    return daemon.decide(prs, marks, icons, signoffs)


def required_state(contexts, expected=()):
    """(failing, running) — the two flags most of these tests are about. The
    unsatisfied check names have tests of their own."""
    failing, running, _ = daemon.required_state(contexts, expected)
    return failing, running


def fixture(name):
    with open(os.path.join(FIXTURES, name), "r", encoding="utf-8") as handle:
        return json.load(handle)


def check(**fields):
    """One CheckRun context, shaped like the recorded ones."""
    context = {
        "__typename": "CheckRun",
        "name": "build",
        "status": "COMPLETED",
        "conclusion": None,
        "startedAt": None,
        "completedAt": None,
        "isRequired": True,
    }
    context.update(fields)
    return context


class EmojiPrecedence(unittest.TestCase):
    """First match wins, in the order the commits fought for."""

    def test_no_pull_request_asks(self):
        # Not empty: an empty answer means a row with nothing to say at all.
        self.assertEqual(emoji_for({"number": None}), "❔")

    def test_no_pull_request_on_the_default_branch_stays_quiet(self):
        # The trunk is not up for merging, so it has nothing to ask.
        self.assertEqual(
            emoji_for({"number": None, "on_default_branch": True}), ""
        )

    def test_merged_beats_everything(self):
        self.assertEqual(
            emoji_for(
                {
                    "number": 1,
                    "state": "MERGED",
                    "isDraft": True,
                    "mergeStateStatus": "DIRTY",
                    "required_failing": True,
                }
            ),
            "🟣",
        )

    def test_closed_unmerged_shuts(self):
        self.assertEqual(
            emoji_for(
                {"number": 1, "state": "CLOSED", "mergeStateStatus": "DIRTY"}
            ),
            "🚪",
        )

    def test_closed_on_the_default_branch_stays_quiet(self):
        # The trunk keeps whatever pull request last carried its name, so a
        # door there would never go away.
        self.assertEqual(
            emoji_for(
                {"number": 1, "state": "CLOSED", "on_default_branch": True}
            ),
            "",
        )

    def test_the_default_branch_still_reports_every_other_state(self):
        # Only the door is suppressed: a pull request open from the trunk is
        # real work and reads like any other.
        self.assertEqual(
            emoji_for(
                {
                    "number": 1,
                    "state": "OPEN",
                    "mergeStateStatus": "BLOCKED",
                    "reviewDecision": "REVIEW_REQUIRED",
                    "on_default_branch": True,
                }
            ),
            "👀",
        )

    def test_draft_beats_conflict(self):
        self.assertEqual(
            emoji_for(
                {
                    "number": 1,
                    "state": "OPEN",
                    "isDraft": True,
                    "mergeStateStatus": "DIRTY",
                }
            ),
            "📝",
        )

    def test_conflict_beats_failing_check(self):
        self.assertEqual(
            emoji_for(
                {
                    "number": 1,
                    "state": "OPEN",
                    "mergeStateStatus": "DIRTY",
                    "required_failing": True,
                }
            ),
            "⚠️",
        )

    def test_a_failure_with_checks_still_running_is_not_settled(self):
        # Something is already broken and the list of what to fix is still
        # growing, so fixing it now invites a second pass.
        self.assertEqual(
            emoji_for(
                {
                    "number": 1,
                    "state": "OPEN",
                    "mergeStateStatus": "BLOCKED",
                    "rollup": "PENDING",
                    "required_failing": True,
                    "required_running": True,
                }
            ),
            "🟠",
        )

    def test_a_settled_failure_beats_running_and_blocked(self):
        self.assertEqual(
            emoji_for(
                {
                    "number": 1,
                    "state": "OPEN",
                    "mergeStateStatus": "BLOCKED",
                    "rollup": "PENDING",
                    "required_failing": True,
                }
            ),
            "❌",
        )

    def test_running_required_check_beats_blocked(self):
        self.assertEqual(
            emoji_for(
                {
                    "number": 1,
                    "state": "OPEN",
                    "mergeStateStatus": "BLOCKED",
                    "rollup": "FAILURE",
                    "required_running": True,
                }
            ),
            "🟡",
        )

    def test_pending_rollup_runs(self):
        self.assertEqual(
            emoji_for(
                {
                    "number": 1,
                    "state": "OPEN",
                    "mergeStateStatus": "CLEAN",
                    "rollup": "PENDING",
                }
            ),
            "🟡",
        )

    def test_review_required_beats_blocked(self):
        self.assertEqual(
            emoji_for(
                {
                    "number": 1,
                    "state": "OPEN",
                    "mergeStateStatus": "BLOCKED",
                    "reviewDecision": "REVIEW_REQUIRED",
                }
            ),
            "👀",
        )

    def test_review_required_is_not_gated_on_the_merge_state(self):
        # GitHub reports a missing review whatever `mergeStateStatus` says.
        # BEHIND and UNSTABLE both fall through to ✅ further down, so gating
        # 👀 on BLOCKED would call an unreviewed pull request mergeable.
        for status in ("BEHIND", "UNSTABLE", "UNKNOWN", "HAS_HOOKS"):
            self.assertEqual(
                emoji_for(
                    {
                        "number": 1,
                        "state": "OPEN",
                        "mergeStateStatus": status,
                        "reviewDecision": "REVIEW_REQUIRED",
                    }
                ),
                "👀",
                status,
            )

    def test_running_checks_beat_review_required(self):
        # Chasing a reviewer is pointless while the checks can still turn red.
        self.assertEqual(
            emoji_for(
                {
                    "number": 1,
                    "state": "OPEN",
                    "mergeStateStatus": "BLOCKED",
                    "reviewDecision": "REVIEW_REQUIRED",
                    "required_running": True,
                }
            ),
            "🟡",
        )

    def test_approved_but_still_blocked_stops(self):
        self.assertEqual(
            emoji_for(
                {
                    "number": 1,
                    "state": "OPEN",
                    "mergeStateStatus": "BLOCKED",
                    "reviewDecision": "APPROVED",
                }
            ),
            "🛑",
        )

    def test_blocked(self):
        self.assertEqual(
            emoji_for(
                {"number": 1, "state": "OPEN", "mergeStateStatus": "BLOCKED"}
            ),
            "🛑",
        )

    def test_unstable_reads_ok_by_default_and_follows_the_setting(self):
        pr = {"number": 1, "state": "OPEN", "mergeStateStatus": "UNSTABLE"}
        self.assertEqual(emoji_for(pr), "🆗")
        self.assertEqual(emoji_for(pr, daemon.icon_set("emoji", "pass")), "✅")
        self.assertEqual(emoji_for(pr, daemon.icon_set("emoji", "warn")), "⚠️")

    def test_mergeable(self):
        for status in ("CLEAN", "BEHIND", "HAS_HOOKS"):
            self.assertEqual(
                emoji_for(
                    {"number": 1, "state": "OPEN", "mergeStateStatus": status}
                ),
                "✅",
                status,
            )

    # `decide` turns this empty answer into no verdict at all, so the row keeps
    # what it shows; see Lookup below.
    def test_unknown_status_is_empty(self):
        self.assertEqual(
            emoji_for(
                {"number": 1, "state": "OPEN", "mergeStateStatus": "UNKNOWN"}
            ),
            "",
        )


    def test_the_queue_owns_a_pull_request_while_it_holds_it(self):
        # Everything the pull request still reports is the queue's business:
        # if any of it matters, the queue throws it out and 🪃 says so.
        self.assertEqual(
            emoji_for(
                {
                    "number": 1,
                    "state": "OPEN",
                    "in_merge_queue": True,
                    "mergeStateStatus": "BLOCKED",
                    "rollup": "PENDING",
                    "required_running": True,
                }
            ),
            "🚂",
        )

    def test_a_draft_cannot_be_queued(self):
        self.assertEqual(
            emoji_for(
                {"number": 1, "state": "OPEN", "isDraft": True, "in_merge_queue": True}
            ),
            "📝",
        )

    def test_merged_beats_the_queue_that_merged_it(self):
        # Both facts arrive in one response, and the merge is the later one.
        self.assertEqual(
            emoji_for(
                {"number": 1, "state": "MERGED", "in_merge_queue": True}
            ),
            "🟣",
        )

    def test_an_ejected_pull_request_is_not_mergeable(self):
        # The merge group broke on somebody else's pull request, so this one's
        # own checks are green and every other rung is silent. Without 🪃 this
        # reads ✅ about a pull request nothing is going to merge.
        self.assertEqual(
            emoji_for(
                {
                    "number": 1,
                    "state": "OPEN",
                    "ejected": True,
                    "mergeStateStatus": "CLEAN",
                }
            ),
            "🪃",
        )

    def test_an_ejection_explains_a_block(self):
        self.assertEqual(
            emoji_for(
                {
                    "number": 1,
                    "state": "OPEN",
                    "ejected": True,
                    "mergeStateStatus": "BLOCKED",
                }
            ),
            "🪃",
        )

    def test_an_ejection_yields_to_whatever_would_fix_it(self):
        # An ejection is a refusal, not a fix, and every rung above it names a
        # prerequisite for queueing the pull request again.
        for fields, expected in (
            ({"mergeStateStatus": "DIRTY"}, "⚠️"),
            ({"required_failing": True}, "❌"),
            ({"required_failing": True, "required_running": True}, "🟠"),
            ({"required_running": True}, "🟡"),
            ({"reviewDecision": "REVIEW_REQUIRED"}, "👀"),
        ):
            pr = {"number": 1, "state": "OPEN", "ejected": True}
            pr.update(fields)
            self.assertEqual(emoji_for(pr), expected, fields)

    def test_the_queue_outranks_an_ejection_it_has_taken_back(self):
        # Queued again before the answer was read: the newer fact wins.
        self.assertEqual(
            emoji_for(
                {
                    "number": 1,
                    "state": "OPEN",
                    "in_merge_queue": True,
                    "ejected": True,
                    "mergeStateStatus": "CLEAN",
                }
            ),
            "🚂",
        )


class Conversations(unittest.TestCase):
    """💬 is the one modifier, and the token is never wider than two."""

    def blocked(self, **fields):
        pr = {
            "number": 1,
            "state": "OPEN",
            "mergeStateStatus": "BLOCKED",
            "conversation_block": True,
        }
        pr.update(fields)
        return pr

    def test_a_missing_review_and_an_open_thread_ask_for_both(self):
        # Two errands for two people: the reviewer who has not looked yet, and
        # whoever answers the threads an earlier reviewer or a bot left behind.
        self.assertEqual(
            emoji_for(self.blocked(reviewDecision="REVIEW_REQUIRED")), "👀💬"
        )

    def test_open_threads_alone_replace_the_unexplained_block(self):
        # 🛑 says "blocked, and this plugin cannot say why". The threads say why.
        self.assertEqual(emoji_for(self.blocked()), "💬")

    def test_the_modifier_rides_along_with_every_blocker(self):
        for fields, expected in (
            ({"mergeStateStatus": "DIRTY"}, "⚠️💬"),
            ({"required_failing": True}, "❌💬"),
            ({"required_failing": True, "required_running": True}, "🟠💬"),
            ({"required_running": True}, "🟡💬"),
            ({"ejected": True}, "🪃💬"),
        ):
            self.assertEqual(emoji_for(self.blocked(**fields)), expected, fields)

    def test_a_draft_swallows_it_like_every_other_blocker(self):
        self.assertEqual(emoji_for(self.blocked(isDraft=True)), "📝")

    def test_an_unknown_merge_state_is_still_empty(self):
        # An empty verdict keeps its emptiness: UNKNOWN has to go on falling
        # through to whatever the row already shows.
        self.assertEqual(emoji_for(self.blocked(mergeStateStatus="UNKNOWN")), "")

    def test_nothing_is_appended_without_open_conversations(self):
        self.assertEqual(emoji_for(self.blocked(conversation_block=False)), "🛑")


class MergeQueue(unittest.TestCase):
    """Which of four things happened to the pull request most recently."""

    def timeline(self, *items):
        return {"timelineItems": {"nodes": list(items)}}

    def removal(self, reason):
        return {"__typename": "RemovedFromMergeQueueEvent", "reason": reason}

    def test_a_failed_merge_group_ejects(self):
        self.assertTrue(
            daemon.queue_ejection(self.timeline(self.removal("failed_checks")))
        )

    def test_a_merge_group_conflict_ejects(self):
        self.assertTrue(
            daemon.queue_ejection(self.timeline(self.removal("merge_conflict")))
        )

    def test_the_queue_merging_it_is_not_an_ejection(self):
        # Every exit from the queue emits this event, the successful one too.
        self.assertFalse(daemon.queue_ejection(self.timeline(self.removal("merged"))))

    def test_a_person_taking_it_out_is_not_an_ejection(self):
        # They did it on purpose and already know.
        self.assertFalse(daemon.queue_ejection(self.timeline(self.removal("manual"))))

    def test_a_reason_github_has_yet_to_invent_still_ejects(self):
        # Falling through would read ✅ about a pull request nothing will merge.
        self.assertTrue(
            daemon.queue_ejection(self.timeline(self.removal("queue_cleared")))
        )

    def test_a_removal_with_no_reason_recorded_says_nothing(self):
        self.assertFalse(daemon.queue_ejection(self.timeline(self.removal(None))))

    def test_a_commit_after_the_removal_clears_it(self):
        self.assertFalse(
            daemon.queue_ejection(
                self.timeline(
                    self.removal("failed_checks"), {"__typename": "PullRequestCommit"}
                )
            )
        )

    def test_a_force_push_after_the_removal_clears_it(self):
        self.assertFalse(
            daemon.queue_ejection(
                self.timeline(
                    self.removal("failed_checks"),
                    {"__typename": "HeadRefForcePushedEvent"},
                )
            )
        )

    def test_being_queued_again_clears_it(self):
        self.assertFalse(
            daemon.queue_ejection(
                self.timeline(
                    self.removal("failed_checks"),
                    {"__typename": "AddedToMergeQueueEvent"},
                )
            )
        )

    def test_the_newest_item_is_the_last_one(self):
        # The timeline ascends, so the answer is at the end of it.
        self.assertTrue(
            daemon.queue_ejection(
                self.timeline(
                    {"__typename": "PullRequestCommit"},
                    self.removal("failed_checks"),
                )
            )
        )

    def test_a_pull_request_that_never_saw_the_queue(self):
        self.assertFalse(daemon.queue_ejection(self.timeline()))

    def test_a_timeline_the_answer_did_not_carry(self):
        # The shape of a repository with no merge queue, and of a field the
        # response left out.
        for node in ({}, {"timelineItems": None}, {"timelineItems": {"nodes": None}}):
            self.assertFalse(daemon.queue_ejection(node), node)


class RequiredChecks(unittest.TestCase):
    def contexts(self, alias):
        data = fixture("required_checks.json")["data"]
        rollup = data[alias]["pullRequest"]["commits"]["nodes"][0]["commit"][
            "statusCheckRollup"
        ]
        return rollup["contexts"]["nodes"]

    def expected(self, alias):
        rule = (self.pull(alias).get("baseRef") or {}).get("branchProtectionRule") or {}
        return rule.get("requiredStatusCheckContexts") or []

    def pull(self, alias):
        return fixture("required_checks.json")["data"][alias]["pullRequest"]

    def test_recorded_open_thread_blocks_when_the_branch_asks_for_resolution(self):
        self.assertIs(daemon.conversation_block(self.pull("p4")), True)

    def test_resolved_threads_do_not_block(self):
        pull = self.pull("p4")
        for thread in pull["reviewThreads"]["nodes"]:
            thread["isResolved"] = True
        self.assertIs(daemon.conversation_block(pull), False)

    def test_open_threads_do_not_block_a_branch_that_never_asks(self):
        # Unresolved threads are ordinary where nobody has to resolve them.
        pull = self.pull("p4")
        rule = pull["baseRef"]["branchProtectionRule"]
        rule["requiresConversationResolution"] = False
        self.assertIs(daemon.conversation_block(pull), False)

    def test_a_protection_rule_the_token_cannot_read_does_not_block(self):
        # The same null rule a repository governed by rulesets answers with.
        self.assertIs(daemon.conversation_block(self.pull("p0")), False)

    def test_recorded_pull_request_with_an_open_thread_has_no_check_to_blame(self):
        self.assertEqual(
            required_state(self.contexts("p4"), self.expected("p4")),
            (False, False),
        )

    def test_recorded_optional_failure_is_not_a_failure(self):
        # p0: three required checks passed, an optional one was CANCELLED.
        self.assertEqual(required_state(self.contexts("p0")), (False, False))

    def test_recorded_action_required_is_not_a_failure(self):
        # p1: the missing-review gate arrives as a required check whose
        # conclusion is ACTION_REQUIRED. mergeStateStatus reports it as BLOCKED.
        results = [
            c.get("conclusion") for c in self.contexts("p1") if c.get("isRequired")
        ]
        self.assertIn("ACTION_REQUIRED", results)
        self.assertEqual(required_state(self.contexts("p1")), (False, False))

    def test_recorded_rerun_is_judged_by_its_newest_attempt(self):
        # p2: four attempts of one required check; the newest passed, an earlier
        # one was CANCELLED.
        attempts = [
            c
            for c in self.contexts("p2")
            if c.get("isRequired") and c.get("name") == "build / build"
        ]
        self.assertEqual(len(attempts), 4)
        self.assertIn("CANCELLED", [c["conclusion"] for c in attempts])
        self.assertEqual(required_state(self.contexts("p2")), (False, False))

    def test_newest_attempt_failing_is_a_failure(self):
        contexts = [
            check(conclusion="SUCCESS", completedAt="2026-09-01T10:00:00Z"),
            check(conclusion="FAILURE", completedAt="2026-09-01T11:00:00Z"),
        ]
        self.assertEqual(required_state(contexts), (True, False))

    def test_attempt_in_flight_outranks_a_newer_completed_failure(self):
        # A queued run can report a startedAt days old, so time alone would let
        # the completed failure win and show ❌ in the middle of a CI run.
        contexts = [
            check(conclusion="FAILURE", completedAt="2026-09-08T11:00:00Z"),
            check(status="QUEUED", startedAt="2026-09-01T09:00:00Z"),
        ]
        self.assertEqual(required_state(contexts), (False, True))

    def test_pending_status_context_runs(self):
        contexts = [
            {
                "__typename": "StatusContext",
                "context": "ci/setup",
                "state": "PENDING",
                "createdAt": "2026-09-08T11:00:00Z",
                "isRequired": True,
            }
        ]
        self.assertEqual(required_state(contexts), (False, True))

    def test_recorded_expected_context_that_never_reported_runs(self):
        # p3: four required contexts, one of which ("ci/checkpoint") had posted
        # nothing, so it is absent from the rollup rather than passing. GitHub
        # calls it expected and blocks the merge on it; 🛑 would hide a CI run.
        contexts = self.contexts("p3")
        names = [c.get("name") or c.get("context") for c in contexts]
        self.assertNotIn("ci/checkpoint", names)
        self.assertEqual(
            required_state(contexts, self.expected("p3")), (False, True)
        )

    def test_recorded_pull_request_without_branch_protection_keeps_its_verdict(self):
        # With no expected contexts, the checks that did report decide alone.
        self.assertEqual(self.expected("p0"), [])
        self.assertEqual(required_state(self.contexts("p0"), []), (False, False))

    def test_expected_context_that_reported_does_not_run(self):
        contexts = [check(name="lint", conclusion="SUCCESS")]
        self.assertEqual(required_state(contexts, ["lint"]), (False, False))

    def test_expected_context_reported_as_optional_does_not_run(self):
        # Branch protection asks for the name, GitHub marks the run optional.
        # Counting it as unreported would pin the emoji to 🟡 for good.
        contexts = [check(name="lint", conclusion="SUCCESS", isRequired=False)]
        self.assertEqual(required_state(contexts, ["lint"]), (False, False))

    def test_expected_context_that_never_reported_beats_a_passing_sibling(self):
        contexts = [check(name="lint", conclusion="SUCCESS")]
        self.assertEqual(
            required_state(contexts, ["lint", "unit-tests"]), (False, True)
        )

    def test_optional_checks_are_ignored(self):
        contexts = [
            check(conclusion="FAILURE", completedAt="2026-09-08T11:00:00Z", isRequired=False),
            check(status="IN_PROGRESS", name="other", isRequired=False),
        ]
        self.assertEqual(required_state(contexts), (False, False))


class Lookup(unittest.TestCase):
    def test_recorded_response_maps_every_branch(self):
        prs, unanswered = daemon.parse_lookup(fixture("lookup.json")["data"], PAIRS)
        self.assertEqual(unanswered, [])
        targets = daemon.required_targets(prs)
        self.assertEqual(targets, [(APP, 103), (APP, 104), (SERVICE, 204)])
        marks = daemon.parse_required(fixture("required_checks.json")["data"], targets)
        verdicts = decide(prs, marks)
        self.assertEqual(
            verdicts,
            {
                (APP, "feature/a-clean"): "✅",
                (APP, "feature/b-clean"): "✅",
                (APP, "feature/c-blocked"): "🛑",
                (APP, "feature/d-unstable"): "🆗",
                (APP, "main"): "",
                (SERVICE, "feature/e-clean"): "✅",
                (SERVICE, "feature/f-clean"): "✅",
                (SERVICE, "feature/g-clean"): "✅",
                (SERVICE, "feature/h-blocked"): "🛑",
                (SERVICE, "main"): "",
                (SERVICE, "no-pr"): "❔",
            },
        )

    def test_the_queue_fixture_maps_every_branch(self):
        prs, unanswered = daemon.parse_lookup(
            fixture("lookup_queue.json")["data"], QUEUE_PAIRS
        )
        self.assertEqual(unanswered, [])
        verdicts = decide(prs, {})
        self.assertEqual(
            verdicts,
            {
                (APP, "feature/queued"): "🚂",
                (APP, "feature/ejected"): "🪃",
                (APP, "feature/ejected-conflict"): "⚠️",
                (APP, "feature/merged-by-the-queue"): "🟣",
                (APP, "feature/pushed-after"): "✅",
            },
        )

    def test_a_queued_pull_request_needs_no_second_request(self):
        # Its verdict is already settled, so the required-check query would buy
        # nothing — and that is also what keeps 💬 off it.
        prs, _ = daemon.parse_lookup(
            fixture("lookup_queue.json")["data"], QUEUE_PAIRS
        )
        self.assertEqual(daemon.required_targets(prs), [])

    def test_a_repository_with_no_merge_queue_reads_as_it_always_did(self):
        # lookup.json carries neither new field, so the fields it never
        # answered for cannot invent a verdict.
        prs, _ = daemon.parse_lookup(fixture("lookup.json")["data"], PAIRS)
        self.assertFalse(any(pr.get("in_merge_queue") for pr in prs))
        self.assertFalse(any(pr.get("ejected") for pr in prs))

    def test_partial_data_keeps_the_repository_that_answered(self):
        # Recorded from a response that carried `data` and `errors` together:
        # `gh api graphql` exits 1 for it, and the data is still good.
        payload = fixture("lookup_partial.json")
        prs, unanswered = daemon.parse_lookup(payload["data"], PAIRS)
        self.assertEqual([pr["branch"] for pr in prs], [pair[1] for pair in PAIRS[:5]])
        self.assertEqual(unanswered, PAIRS[5:])
        self.assertIn("Could not resolve", daemon.describe_errors(payload["errors"]))
        self.assertIn("[at r1]", daemon.describe_errors(payload["errors"]))

    def test_no_data_at_all_answers_for_nothing(self):
        prs, unanswered = daemon.parse_lookup(None, PAIRS)
        self.assertEqual(prs, [])
        self.assertEqual(unanswered, PAIRS)

    def test_required_targets_are_open_pull_requests_that_fail_or_are_blocked(self):
        prs = [
            {"slug": APP, "number": 1, "state": "OPEN", "rollup": "SUCCESS"},
            {"slug": APP, "number": 2, "state": "OPEN", "rollup": "FAILURE"},
            {"slug": APP, "number": 3, "state": "OPEN", "rollup": "ERROR"},
            {"slug": APP, "number": 4, "state": "MERGED", "rollup": "FAILURE"},
            {"slug": APP, "number": None},
            # Nothing failed and nothing is queued, and the merge is still
            # blocked: only the required checks can say whether one of them
            # has yet to report.
            {
                "slug": APP,
                "number": 5,
                "state": "OPEN",
                "rollup": "SUCCESS",
                "mergeStateStatus": "BLOCKED",
            },
        ]
        self.assertEqual(daemon.required_targets(prs), [(APP, 2), (APP, 3), (APP, 5)])

    def test_expected_required_check_reads_as_running_not_blocked(self):
        # The whole path for the recorded pull request of p3: blocked, rollup
        # FAILURE from one optional check, every reported required check green,
        # one required context still unreported.
        prs = [
            {
                "slug": APP,
                "branch": "feature/c-blocked",
                "number": 104,
                "state": "OPEN",
                "mergeStateStatus": "BLOCKED",
                "rollup": "FAILURE",
            }
        ]
        data = {"p0": fixture("required_checks.json")["data"]["p3"]}
        marks = daemon.parse_required(data, [(APP, 104)])
        self.assertEqual(marks, {(APP, 104): (False, True, [("ci/checkpoint", "EXPECTED")], False)})
        self.assertEqual(decide(prs, marks)[(APP, "feature/c-blocked")], "🟡")

    def test_recorded_missing_review_and_open_thread_read_together(self):
        # The whole path for the recorded pull request of p4, the shape GitHub
        # sums up as "All comments must be resolved" and "At least 1 approving
        # review is required": every required check reported and passed, so
        # neither errand hides the other.
        prs = [
            {
                "slug": APP,
                "branch": "feature/i-conversations",
                "number": 106,
                "state": "OPEN",
                "mergeStateStatus": "BLOCKED",
                "rollup": "FAILURE",
                "reviewDecision": "REVIEW_REQUIRED",
            }
        ]
        data = {"p0": fixture("required_checks.json")["data"]["p4"]}
        marks = daemon.parse_required(data, [(APP, 106)])
        self.assertEqual(marks, {(APP, 106): (False, False, [("required-review", "ACTION_REQUIRED")], True)})
        self.assertEqual(
            decide(prs, marks)[(APP, "feature/i-conversations")], "👀💬"
        )

    def test_an_unknown_merge_state_keeps_the_last_emoji(self):
        # GitHub invalidates mergeability whenever the base branch moves and
        # recomputes it only on request, so the query that reports UNKNOWN is
        # what makes the next one exact. Clearing the token blanks the row for
        # at least one interval, and for longer whenever the next cycle fails.
        prs = [
            {
                "slug": APP,
                "branch": "feature/a-clean",
                "number": 101,
                "state": "OPEN",
                "mergeStateStatus": "UNKNOWN",
            }
        ]
        self.assertEqual(decide(prs, {}), {})
        rows = [("w1", APP, "feature/a-clean")]
        self.assertEqual(daemon.plan_publications(rows, decide(prs, {})), [("w1", None)])

    def test_an_unrecognised_merge_state_keeps_the_last_emoji(self):
        # A status this plugin has never heard of is no better a reason to
        # erase a good emoji than UNKNOWN is.
        prs = [
            {
                "slug": APP,
                "branch": "feature/a-clean",
                "number": 101,
                "state": "OPEN",
                "mergeStateStatus": "SOMETHING_GITHUB_ADDED",
            }
        ]
        self.assertEqual(decide(prs, {}), {})

    def test_a_closed_pull_request_on_the_trunk_is_still_cleared(self):
        # Empty is the verdict there, not the absence of one.
        prs = [
            {
                "slug": APP,
                "branch": "main",
                "number": 105,
                "state": "CLOSED",
                "on_default_branch": True,
            }
        ]
        self.assertEqual(decide(prs, {}), {(APP, "main"): ""})

    def test_the_trunk_with_no_pull_request_is_still_cleared(self):
        # Empty replaces the ❔ it showed before, rather than leaving it.
        prs = [
            {"slug": APP, "branch": "main", "number": None, "on_default_branch": True}
        ]
        self.assertEqual(decide(prs, {}), {(APP, "main"): ""})

    def test_unanswered_pull_request_falls_back_to_blocked(self):
        # The recorded shape of a pull request GitHub reported an error for.
        data = {"p0": {"pullRequest": None}}
        targets = [(APP, 104)]
        marks = daemon.parse_required(data, targets)
        self.assertEqual(marks, {})
        prs = [
            {
                "slug": APP,
                "branch": "feature/c-blocked",
                "number": 104,
                "state": "OPEN",
                "mergeStateStatus": "BLOCKED",
                "rollup": "FAILURE",
            }
        ]
        self.assertEqual(decide(prs, marks)[(APP, "feature/c-blocked")], "🛑")


class Signoff(unittest.TestCase):
    """The third glyph: what the hook is asked, what it may answer, and what a
    hook that cannot answer costs."""

    def open_pr(self, branch, **fields):
        pr = {
            "slug": APP,
            "branch": branch,
            "number": 1,
            "state": "OPEN",
            "mergeStateStatus": "CLEAN",
            "reviewDecision": "APPROVED",
        }
        pr.update(fields)
        return pr

    def hook(self, body):
        """An executable stub on disk, the way herdr runs a configured one."""
        directory = tempfile.mkdtemp(prefix="pr-emoji-signoff-")
        self.addCleanup(lambda: __import__("shutil").rmtree(directory, True))
        path = os.path.join(directory, "hook")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(body)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        return path

    # ------------------------------------------------------------ what it is asked

    def test_only_an_open_undrafted_pull_request_is_asked_about(self):
        prs = [
            self.open_pr("feature/open"),
            self.open_pr("feature/draft", isDraft=True),
            self.open_pr("feature/merged", state="MERGED"),
            self.open_pr("feature/closed", state="CLOSED"),
            {"slug": APP, "branch": "main", "number": None},
        ]
        self.assertEqual(
            daemon.signoff_input(prs),
            "%s\tfeature/open\t1\tAPPROVED\tCLEAN\t\n" % APP,
        )

    def test_the_unsatisfied_required_checks_ride_along(self):
        # The shape the recorded p4 has, and the one PAIR leaves behind: GitHub
        # answers APPROVED while a required check still asks for a review.
        prs = [
            self.open_pr(
                "feature/x",
                mergeStateStatus="BLOCKED",
                required_unsatisfied=[
                    ("Required review", "ACTION_REQUIRED"),
                    ("Test Results", "EXPECTED"),
                ],
            )
        ]
        self.assertEqual(
            daemon.signoff_input(prs),
            "%s\tfeature/x\t1\tAPPROVED\tBLOCKED"
            "\tRequired review=ACTION_REQUIRED;Test Results=EXPECTED\n" % APP,
        )

    def test_a_check_name_cannot_shift_a_column(self):
        # A check name is free text. Nothing in it may be read as a separator.
        self.assertEqual(
            daemon.unsatisfied_column([("a;b=c\td", "FAILURE")]), "a b c d=FAILURE"
        )

    def test_a_satisfied_required_check_is_not_named(self):
        contexts = [
            check(name="lint", conclusion="SUCCESS"),
            check(name="flaky", conclusion="SKIPPED"),
            check(name="advisory", conclusion="NEUTRAL"),
            check(name="build", conclusion="FAILURE"),
            check(name="review", conclusion="ACTION_REQUIRED"),
        ]
        self.assertEqual(
            daemon.required_state(contexts)[2],
            [("build", "FAILURE"), ("review", "ACTION_REQUIRED")],
        )

    def test_an_optional_check_is_not_named_however_it_ended(self):
        contexts = [check(name="optional", conclusion="FAILURE", isRequired=False)]
        self.assertEqual(daemon.required_state(contexts)[2], [])

    def test_a_required_context_that_reported_nothing_is_expected(self):
        contexts = [check(name="lint", conclusion="SUCCESS")]
        self.assertEqual(
            daemon.required_state(contexts, ["lint", "review"])[2],
            [("review", "EXPECTED")],
        )

    def test_a_pull_request_the_plugin_did_not_ask_about_names_nothing(self):
        prs = [self.open_pr("feature/x", mergeStateStatus="CLEAN")]
        self.assertTrue(daemon.signoff_input(prs).endswith("\tCLEAN\t\n"))

    def test_resolve_asks_the_hook_with_the_checks_already_marked(self):
        """The whole path: the hook is asked before a verdict is decided, so
        the marks must reach the pull requests before it, not with `decide`."""
        lookup = {
            "r0": {
                "defaultBranchRef": {"name": "main"},
                "b0": {
                    "nodes": [
                        {
                            "number": 104,
                            "isDraft": False,
                            "state": "OPEN",
                            "mergeStateStatus": "BLOCKED",
                            "reviewDecision": "APPROVED",
                            "isInMergeQueue": False,
                            "commits": {
                                "nodes": [
                                    {"commit": {"statusCheckRollup": {"state": "SUCCESS"}}}
                                ]
                            },
                        }
                    ]
                },
            }
        }
        required = {"p0": fixture("required_checks.json")["data"]["p4"]}
        answers = iter([(lookup, []), (required, [])])
        asked = []

        def hook(command, timeout, text):
            asked.append(text)
            return {}

        with mock.patch.object(daemon, "gh_graphql", lambda query: next(answers)):
            with mock.patch.object(daemon, "run_signoff", hook):
                daemon.resolve([(APP, "feature/x")], EMOJI, ("/bin/true", 10))

        self.assertEqual(
            asked,
            [
                "%s\tfeature/x\t104\tAPPROVED\tBLOCKED"
                "\trequired-review=ACTION_REQUIRED\n" % APP
            ],
        )

    def test_nothing_to_ask_about_is_an_empty_input(self):
        self.assertEqual(daemon.signoff_input([{"number": None}]), "")

    def test_a_missing_field_is_an_empty_column(self):
        prs = [self.open_pr("feature/x", reviewDecision="", mergeStateStatus=None)]
        self.assertEqual(daemon.signoff_input(prs), "%s\tfeature/x\t1\t\t\t\n" % APP)

    # ------------------------------------------------------- what it may answer

    def test_every_answer_the_glyphs_draw(self):
        lines = "".join(
            "%s\tfeature/%s\t%s\n" % (APP, state, state) for state in daemon.SIGNOFF_STATES
        )
        states, unknown = daemon.parse_signoff(lines)
        self.assertEqual(unknown, [])
        self.assertEqual(len(states), len(daemon.SIGNOFF_STATES))
        for state in daemon.SIGNOFF_STATES:
            self.assertEqual(states[(APP, "feature/" + state)], state)

    def test_surrounding_space_is_not_part_of_an_answer(self):
        states, _ = daemon.parse_signoff(" %s \t feature/x \t done \n" % APP)
        self.assertEqual(states, {(APP, "feature/x"): "done"})

    def test_a_state_no_glyph_draws_is_reported_and_dropped(self):
        states, unknown = daemon.parse_signoff(
            "%s\tfeature/x\tapproved\n%s\tfeature/y\tdone\n" % (APP, APP)
        )
        self.assertEqual(states, {(APP, "feature/y"): "done"})
        self.assertEqual(unknown, ["approved"])

    def test_a_line_of_another_shape_is_dropped(self):
        states, unknown = daemon.parse_signoff(
            "\n%s\tfeature/x\n%s\tfeature/y\tdone\textra\n\tfeature/z\tdone\n"
            % (APP, APP)
        )
        self.assertEqual(states, {})
        self.assertEqual(unknown, [])

    # ------------------------------------------------------------- what it draws

    def test_the_glyph_rides_behind_the_blocker(self):
        pr = self.open_pr("feature/x", signoff="missing")
        self.assertEqual(
            emoji_for(pr), EMOJI["mergeable"] + EMOJI["signoff_missing"]
        )

    def test_the_glyph_rides_behind_a_conversation_too(self):
        pr = self.open_pr(
            "feature/x",
            mergeStateStatus="BLOCKED",
            reviewDecision="REVIEW_REQUIRED",
            conversation_block=True,
            signoff="open",
        )
        self.assertEqual(
            emoji_for(pr),
            EMOJI["review"] + EMOJI["conversation"] + EMOJI["signoff_open"],
        )

    def test_a_draft_swallows_the_glyph(self):
        pr = self.open_pr("feature/x", isDraft=True, signoff="missing")
        self.assertEqual(emoji_for(pr), EMOJI["draft"])

    def test_an_empty_verdict_keeps_its_emptiness(self):
        pr = self.open_pr("feature/x", mergeStateStatus="UNKNOWN", signoff="done")
        self.assertEqual(emoji_for(pr), "")

    def test_a_row_the_hook_left_out_grows_no_glyph(self):
        prs = [self.open_pr("feature/answered"), self.open_pr("feature/silent")]
        verdicts = decide(prs, {}, EMOJI, {(APP, "feature/answered"): "done"})
        self.assertEqual(
            verdicts[(APP, "feature/answered")],
            EMOJI["mergeable"] + EMOJI["signoff_done"],
        )
        self.assertEqual(verdicts[(APP, "feature/silent")], EMOJI["mergeable"])

    def test_no_hook_at_all_draws_what_it_always_drew(self):
        prs = [self.open_pr("feature/x")]
        self.assertEqual(decide(prs, {})[(APP, "feature/x")], EMOJI["mergeable"])

    # ----------------------------------------------------------- how it is read

    def test_no_command_configured(self):
        self.assertEqual(
            daemon.read_signoff({}), ("", daemon.DEFAULT_SIGNOFF_TIMEOUT)
        )

    def test_the_command_and_its_timeout(self):
        command, timeout = daemon.read_signoff(
            {"signoffCommand": "~/bin/pr-signoff", "signoffTimeoutSeconds": 5}
        )
        self.assertEqual(command, os.path.expanduser("~/bin/pr-signoff"))
        self.assertEqual(timeout, 5)

    def test_unreadable_values_keep_the_defaults(self):
        self.assertEqual(
            daemon.read_signoff({"signoffCommand": "  ", "signoffTimeoutSeconds": 0}),
            ("", daemon.DEFAULT_SIGNOFF_TIMEOUT),
        )

    # ---------------------------------------------------------- how it is run

    def test_the_rows_reach_the_command_on_its_stdin(self):
        hook = self.hook("#!/bin/sh\nsed 's/\t.*//;s|$|\tfeature/x\tdone|'\n")
        self.assertEqual(
            daemon.run_signoff(hook, 10, "%s\tfeature/x\t1\t\tCLEAN\n" % APP),
            {(APP, "feature/x"): "done"},
        )

    def test_a_command_that_answers_nothing_answers_nothing(self):
        self.assertEqual(
            daemon.run_signoff(self.hook("#!/bin/sh\nexit 0\n"), 10, "row\n"), {}
        )

    def test_a_command_that_fails_costs_its_own_glyph_and_no_more(self):
        self.assertEqual(
            daemon.run_signoff(self.hook("#!/bin/sh\nexit 3\n"), 10, "row\n"), {}
        )

    def test_a_command_nobody_can_run_answers_nothing(self):
        self.assertEqual(daemon.run_signoff("/no/such/hook", 10, "row\n"), {})

    def test_a_command_that_times_out_answers_nothing(self):
        with mock.patch.object(
            daemon, "run", return_value=(124, "", "timed out after 20s")
        ):
            self.assertEqual(daemon.run_signoff("/bin/cat", 20, "row\n"), {})



class Publishing(unittest.TestCase):
    def test_an_unanswered_branch_is_left_alone(self):
        rows = [
            ("s1", APP, "feature/a-clean"),
            ("s2", APP, "feature/unanswered"),
            ("s3", "", ""),
        ]
        plan = daemon.plan_publications(rows, {(APP, "feature/a-clean"): "✅"})
        self.assertEqual(plan, [("s1", "✅"), ("s2", None), ("s3", "")])

    def test_a_session_rex_could_not_report_is_left_alone(self):
        rows = [("s1", None, None)]
        self.assertEqual(daemon.plan_publications(rows, {}), [("s1", None)])

    def test_a_failed_cycle_leaves_every_glyph_in_place(self):
        rows = [("s1", APP, "feature/a-clean"), ("s2", SERVICE, "main")]
        self.assertEqual(
            daemon.plan_publications(rows, {}), [("s1", None), ("s2", None)]
        )

    def test_an_empty_verdict_clears_the_slot(self):
        rows = [("s1", SERVICE, "no-pr")]
        self.assertEqual(
            daemon.plan_publications(rows, {(SERVICE, "no-pr"): ""}), [("s1", "")]
        )


class GuardedCycle(unittest.TestCase):
    def test_an_unexpected_answer_costs_one_cycle_not_the_daemon(self):
        def raising(*_):
            raise AttributeError("'list' object has no attribute 'get'")

        with mock.patch.object(daemon, "cycle", raising):
            self.assertTrue(daemon.guarded_cycle(daemon.Settings()))


class Verdicts(unittest.TestCase):
    """The state by name, which the sort ranks by where the row shows a glyph."""

    def test_the_name_and_the_glyph_agree(self):
        for pr in (
            {"number": None},
            {"number": 1, "state": "MERGED"},
            {"number": 1, "state": "OPEN", "isDraft": True},
            {"number": 1, "state": "OPEN", "mergeStateStatus": "DIRTY"},
            {"number": 1, "state": "OPEN", "mergeStateStatus": "CLEAN"},
            {"number": 1, "state": "OPEN", "mergeStateStatus": "UNSTABLE"},
        ):
            state, conversation = daemon.verdict_for(pr)
            self.assertFalse(conversation)
            self.assertEqual(EMOJI[state], emoji_for(pr))

    def test_open_conversations_ride_along_by_name(self):
        pr = {
            "number": 1,
            "state": "OPEN",
            "mergeStateStatus": "BLOCKED",
            "reviewDecision": "REVIEW_REQUIRED",
            "conversation_block": True,
        }
        self.assertEqual(daemon.verdict_for(pr), ("review", True))

    def test_open_conversations_explain_a_block_by_name(self):
        pr = {
            "number": 1,
            "state": "OPEN",
            "mergeStateStatus": "BLOCKED",
            "conversation_block": True,
        }
        self.assertEqual(daemon.verdict_for(pr), ("conversation", False))

    def test_an_unknown_merge_state_has_no_name(self):
        pr = {"number": 1, "state": "OPEN", "mergeStateStatus": "UNKNOWN"}
        self.assertEqual(daemon.verdict_for(pr), ("", False))

    def test_every_named_state_has_a_rank_and_nothing_else_does(self):
        # STATE_NAMES is the glyph table without its sign-off states, which
        # name no blocker: a sort ranks what a pull request itself reports.
        self.assertEqual(sorted(daemon.SORT_ORDER), sorted(daemon.STATE_NAMES))
        signoffs = [daemon.SIGNOFF_PREFIX + name for name in daemon.SIGNOFF_STATES]
        self.assertEqual(sorted(EMOJI), sorted(list(daemon.STATE_NAMES) + signoffs))

    def test_states_follow_the_verdicts(self):
        prs, _ = daemon.parse_lookup(fixture("lookup.json")["data"], PAIRS)
        targets = daemon.required_targets(prs)
        marks = daemon.parse_required(fixture("required_checks.json")["data"], targets)
        verdicts = decide(prs, marks)
        states = daemon.states_of(prs, verdicts)
        self.assertEqual(sorted(states), sorted(verdicts))
        self.assertEqual(states[(APP, "feature/a-clean")], "mergeable")
        self.assertEqual(states[(APP, "feature/c-blocked")], "blocked")
        self.assertEqual(states[(APP, "feature/d-unstable")], "unstable")
        self.assertEqual(states[(APP, "main")], "")
        self.assertEqual(states[(SERVICE, "no-pr")], "no_pr")

    def test_a_pull_request_without_a_verdict_records_no_state(self):
        prs = [
            {
                "slug": APP,
                "branch": "feature/unknown",
                "number": 1,
                "state": "OPEN",
                "mergeStateStatus": "UNKNOWN",
            }
        ]
        verdicts = decide(prs, {})
        self.assertEqual(verdicts, {})
        self.assertEqual(daemon.states_of(prs, verdicts), {})

    def test_the_states_file_follows_the_publishing_plan(self):
        rows = [
            ("s1", APP, "feature/a-clean"),
            ("s2", APP, "feature/unanswered"),
            ("s3", APP, "feature/never-answered"),
            ("s4", "", ""),
            ("s5", None, None),
            ("s6", APP, "feature/b-clean"),
        ]
        states = {
            (APP, "feature/a-clean"): "mergeable",
            (APP, "feature/b-clean"): "mergeable",
        }
        previous = {"s2": "running", "s5": "review", "s6": "draft", "s9": "merged"}
        self.assertEqual(
            daemon.plan_states(rows, states, previous, unpublished={"s6"}),
            {"s1": "mergeable", "s2": "running", "s4": "", "s5": "review", "s6": "draft"},
        )


class StatesFile(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp(prefix="pr-emoji-states-")
        self.addCleanup(lambda: __import__("shutil").rmtree(self.directory, ignore_errors=True))
        self.path = os.path.join(self.directory, "states.json")
        patcher = mock.patch.object(daemon, "STATES", self.path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_what_is_saved_is_what_is_loaded(self):
        daemon.save_states({"w1": "mergeable", "w2": ""})
        self.assertEqual(daemon.load_states(), {"w1": "mergeable", "w2": ""})
        self.assertFalse(os.path.exists(self.path + ".tmp"))

    def test_no_file_is_no_states(self):
        self.assertEqual(daemon.load_states(), {})

    def test_a_file_that_is_not_ours_is_no_states(self):
        for text in ("", "not json", "[]", '{"states": []}', '{"states": {"w1": 3}}'):
            with open(self.path, "w", encoding="utf-8") as handle:
                handle.write(text)
            self.assertEqual(daemon.load_states(), {})


class Queries(unittest.TestCase):
    def test_lookup_query_asks_the_default_branch_once_per_repository(self):
        query = daemon.lookup_query(PAIRS)
        self.assertEqual(query.count("defaultBranchRef { name }"), 2)

    def test_lookup_query_asks_for_the_review_decision(self):
        # It rides along in the branch lookup, so 👀 costs no extra request.
        self.assertIn("reviewDecision", daemon.lookup_query(PAIRS))

    def test_lookup_query_asks_whether_the_pull_request_is_queued(self):
        self.assertIn("isInMergeQueue", daemon.lookup_query(PAIRS))

    def test_lookup_query_asks_the_timeline_for_the_last_queue_event(self):
        query = daemon.lookup_query(PAIRS)
        self.assertIn("REMOVED_FROM_MERGE_QUEUE_EVENT", query)
        self.assertIn("... on RemovedFromMergeQueueEvent { reason }", query)

    def test_the_timeline_costs_one_item_per_branch(self):
        # One node each, in the request the branch lookup already makes.
        query = daemon.lookup_query(PAIRS)
        self.assertEqual(query.count("timelineItems(last: 1,"), len(PAIRS))
        self.assertNotIn("mergeQueueEntry", query)

    def test_lookup_query_aliases_every_branch_of_every_repository(self):
        query = daemon.lookup_query(PAIRS)
        self.assertIn('r0: repository(owner: "octo-org", name: "app")', query)
        self.assertIn('r1: repository(owner: "octo-org", name: "service")', query)
        self.assertIn('b4: pullRequests(headRefName: "main"', query)
        self.assertIn('b5: pullRequests(headRefName: "no-pr"', query)

    def test_required_query_asks_is_required_per_pull_request(self):
        query = daemon.required_query([(APP, 104)])
        self.assertIn("p0: repository", query)
        self.assertIn("pullRequest(number: 104)", query)
        self.assertIn("isRequired(pullRequestNumber: 104)", query)

    def test_required_query_asks_what_the_base_branch_requires(self):
        query = daemon.required_query([(APP, 104)])
        self.assertIn(
            "baseRef { branchProtectionRule { requiredStatusCheckContexts "
            "requiresConversationResolution } }",
            query,
        )
        # One selection set on `pullRequest`, not two.
        self.assertEqual(query.count("pullRequest(number: 104)"), 1)

    def test_required_query_asks_for_the_review_threads(self):
        # Same request and the same selection set as the required checks, so
        # 💬 costs no round trip of its own.
        query = daemon.required_query([(APP, 104)])
        self.assertIn("reviewThreads(first: 100) { nodes { isResolved } }", query)
        self.assertEqual(query.count("pullRequest(number: 104)"), 1)

    def test_both_queries_are_balanced(self):
        # One brace short and GitHub rejects the whole request with
        # "Expected NAME, actual: (none)", which cost the required-check query
        # its ❌ and 🟡 verdicts once already.
        for query in (
            daemon.lookup_query(PAIRS),
            daemon.required_query([(APP, 104), (SERVICE, 204)]),
        ):
            self.assertEqual(query.count("{"), query.count("}"), query)


class Remotes(unittest.TestCase):
    def test_github_remotes(self):
        for url in (
            "git@github.com:octo-org/app.git",
            "ssh://git@github.com/octo-org/app",
            "https://github.com/octo-org/app.git",
            "https://github.com/octo-org/app/",
        ):
            self.assertEqual(daemon.slug_from_url(url), "octo-org/app", url)

    def test_other_remotes(self):
        for url in (
            "git@gitlab.com:octo-org/app.git",
            "https://github.com/octo-org/app/tree/main",
            "https://example.com/app.git",
            "",
        ):
            self.assertEqual(daemon.slug_from_url(url), "", url)




class Config(unittest.TestCase):
    """The settings table config.lua returns, as the daemon reads it."""

    def test_defaults_without_a_table(self):
        settings = daemon.Settings({})
        self.assertEqual(
            (settings.interval, settings.icons, settings.signoff),
            (120, daemon.DEFAULT_ICONS, ("", 20)),
        )

    def test_the_icon_set(self):
        cases = [
            ("emoji", daemon.EMOJI),
            ("nerd", daemon.NERD),
            # A name nobody defined keeps the default rather than blanking a label.
            ("wingdings", daemon.DEFAULT_ICONS),
        ]
        for name, expected in cases:
            with self.subTest(name):
                self.assertEqual(daemon.Settings({"icons": name}).icons, expected)

    def test_interval_and_unstable(self):
        settings = daemon.Settings({"refreshIntervalSeconds": 300, "unstable": "warn"})
        self.assertEqual(settings.interval, 300)
        self.assertEqual(settings.icons["unstable"], settings.icons["conflict"])

    def test_interval_floor(self):
        self.assertEqual(daemon.Settings({"refreshIntervalSeconds": 5}).interval, 60)

    def test_unreadable_values_keep_the_defaults(self):
        settings = daemon.Settings(
            {"refreshIntervalSeconds": "soon", "unstable": "maybe", "icons": 3}
        )
        self.assertEqual((settings.interval, settings.icons), (120, daemon.DEFAULT_ICONS))

    def test_an_icons_value_that_is_not_a_name_keeps_the_default_set(self):
        # A list or table cannot name an icon set, and must not stop the other
        # settings from applying.
        cases = [
            ("list", {"icons": [], "refreshIntervalSeconds": 90}),
            ("table", {"icons": {}, "refreshIntervalSeconds": 90}),
        ]
        for name, values in cases:
            with self.subTest(name):
                settings = daemon.Settings(values)
                self.assertEqual(
                    (settings.interval, settings.icons), (90, daemon.DEFAULT_ICONS)
                )

    def test_every_unstable_value(self):
        # The setting resolves into the table, so nothing downstream has to
        # know that UNSTABLE is configurable.
        cases = [
            ("ok", daemon.NERD["unstable"]),
            ("pass", daemon.NERD["mergeable"]),
            ("warn", daemon.NERD["conflict"]),
        ]
        for value, expected in cases:
            with self.subTest(value):
                icons = daemon.Settings({"unstable": value}).icons
                self.assertEqual(icons["unstable"], expected)

    def test_the_sign_off_command_and_timeout(self):
        settings = daemon.Settings(
            {"signoffCommand": "/opt/hooks/pr-signoff", "signoffTimeoutSeconds": 7}
        )
        self.assertEqual(settings.signoff, ("/opt/hooks/pr-signoff", 7))


class IconSets(unittest.TestCase):
    def test_both_sets_answer_for_every_state(self):
        self.assertEqual(set(daemon.NERD), set(daemon.EMOJI))

    def test_no_state_borrows_another_state_glyph(self):
        # 🆗 and ✅ may coincide once `unstable` has resolved, but the sets
        # themselves have to tell every state apart.
        for name, icons in daemon.ICON_SETS.items():
            self.assertEqual(len(set(icons.values())), len(icons), name)

    def test_the_nerd_font_set_is_the_default(self):
        self.assertEqual(daemon.DEFAULT_ICONS["queued"], daemon.NERD["queued"])

    def test_the_setting_chooses_the_set(self):
        self.assertEqual(
            daemon.icon_set("emoji", "ok")["mergeable"], daemon.EMOJI["mergeable"]
        )
        self.assertEqual(
            daemon.icon_set("nerd", "ok")["mergeable"], daemon.NERD["mergeable"]
        )

    def test_a_set_nobody_defined_falls_back_to_the_default(self):
        self.assertEqual(daemon.icon_set("wingdings", "ok"), daemon.DEFAULT_ICONS)

    def test_the_unstable_setting_resolves_inside_either_set(self):
        for name, table in daemon.ICON_SETS.items():
            self.assertEqual(
                daemon.icon_set(name, "warn")["unstable"], table["conflict"], name
            )
            self.assertEqual(
                daemon.icon_set(name, "pass")["unstable"], table["mergeable"], name
            )


class Errors(unittest.TestCase):
    def test_message_and_path(self):
        self.assertEqual(
            daemon.describe_errors(
                [
                    {"message": "Could not resolve to a Repository", "path": ["r1"]},
                    {"message": "timeout", "path": ["r0", "b2"]},
                ]
            ),
            "Could not resolve to a Repository [at r1]; timeout [at r0/b2]",
        )

    def test_error_without_a_message(self):
        self.assertIn("SERVER_ERROR", daemon.describe_errors([{"type": "SERVER_ERROR"}]))


HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "daemon.py")
LABEL_LUA = os.path.join(HERE, "label.lua")
LOAD_CONFIG_LUA = os.path.join(HERE, "load_config.lua")
REX_HOST = os.path.join(FIXTURES, "lua", "rex_host.lua")
STATIC_SIGNOFF = os.path.join(HERE, "examples", "pr-signoff-static")

# A stand-in for `rex`: logs every argv, then answers from the scenario file
# the test wrote — the session list, each session's view, each block's pwd,
# which label updates fail and what config.lua returns. `session move`
# reorders the session list in the scenario file, so the next `session ls`
# answers with the order the moves left; a session in "move_rejects" is
# refused. "down" makes every call fail, the way a CLI with no server to talk
# to does. It names this interpreter outright, so it runs whatever PATH a test
# sets.
REX_STUB = (
    "#!"
    + sys.executable
    + " -S\n"
    + r"""
import json, os, sys

argv = sys.argv[1:]
with open(os.environ["REX_CALLS"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps(argv, ensure_ascii=False) + "\n")
with open(os.environ["REX_SCENARIO"], encoding="utf-8") as handle:
    scenario = json.load(handle)


def answer(value):
    if value is None:
        sys.stderr.write("rex: not found\n")
        sys.exit(1)
    sys.stdout.write(json.dumps(value))
    sys.exit(0)


if scenario.get("down"):
    sys.stderr.write("rex: cannot connect to the Rex server\n")
    sys.exit(1)
if argv[:1] == ["--autostart=false"]:
    argv = argv[1:]
if argv[:3] == ["session", "ls", "--json"]:
    answer({"sessions": scenario.get("sessions", [])})
if argv[:2] == ["session", "inspect"]:
    answer(scenario.get("views", {}).get(argv[2]))
if argv[:2] == ["block", "call"] and argv[-1] == "pwd":
    answer(scenario.get("pwd", {}).get(argv[5]))
if argv[:1] == ["do"] and argv[1].endswith("/label.lua"):
    session = json.loads(argv[3])["session"]
    answer(None if session in scenario.get("label_fails", []) else {})
if argv[:1] == ["do"] and argv[1].endswith("/load_config.lua"):
    answer(scenario.get("config"))
if argv[:2] == ["session", "move"] and argv[3:4] == ["--index"]:
    sessions = scenario.get("sessions", [])
    moved = [row for row in sessions if row["session_id"] == argv[2]]
    index = int(argv[4])
    if not moved or argv[2] in scenario.get("move_rejects", []) or not 1 <= index <= len(sessions):
        answer(None)
    rest = [row for row in sessions if row["session_id"] != argv[2]]
    scenario["sessions"] = rest[: index - 1] + moved + rest[index - 1 :]
    with open(os.environ["REX_SCENARIO"], "w", encoding="utf-8") as handle:
        json.dump(scenario, handle)
    answer({})
sys.exit(2)
"""
)

# A stand-in for `gh api graphql`: answers the branch lookup and the
# required-check query with the recorded fixtures the scenario names, and
# fails the way an unreachable GitHub does when it names none.
GH_STUB = (
    "#!"
    + sys.executable
    + " -S\n"
    + r"""
import json, os, sys

with open(os.environ["GH_SCENARIO"], encoding="utf-8") as handle:
    scenario = json.load(handle)
name = scenario.get("required" if "isRequired(" in sys.argv[-1] else "lookup")
if not name:
    sys.stderr.write("HTTP 502: Bad Gateway\n")
    sys.exit(1)
with open(os.path.join(%r, name), encoding="utf-8") as handle:
    sys.stdout.write(handle.read())
"""
    % FIXTURES
)


def executable(path, body):
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(body)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)


def git(*args):
    subprocess.run(
        ["git"] + list(args),
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


class StopLoop(Exception):
    pass


class RexWorld(unittest.TestCase):
    """A stub Rex and a stub gh, real git checkouts, and the daemon's state
    files in a temporary directory."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="rex-pr-emoji-")
        self.addCleanup(shutil.rmtree, self.root, True)
        bin_dir = os.path.join(self.root, "bin")
        os.makedirs(bin_dir)
        executable(os.path.join(bin_dir, "rex"), REX_STUB)
        executable(os.path.join(bin_dir, "gh"), GH_STUB)
        self.scenario = {"sessions": [], "views": {}, "pwd": {}}
        self.gh = {}
        self.env = {
            "REX_BIN": os.path.join(bin_dir, "rex"),
            "REX_SCENARIO": os.path.join(self.root, "rex.json"),
            "REX_CALLS": os.path.join(self.root, "rex-calls"),
            "GH_SCENARIO": os.path.join(self.root, "gh.json"),
            "PATH": bin_dir + os.pathsep + os.environ.get("PATH", ""),
            # A temporary directory may sit inside a checkout of its own.
            "GIT_CEILING_DIRECTORIES": os.path.dirname(self.root),
        }
        self.write_scenario()
        patches = [
            mock.patch.dict(os.environ, self.env),
            mock.patch.object(daemon, "STATES", os.path.join(self.root, "states.json")),
            mock.patch.object(daemon, "CONFIG", os.path.join(self.root, "config.lua")),
            mock.patch.object(
                daemon, "SETUP_OPTIONS", os.path.join(self.root, "setup-options.json")
            ),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def write_scenario(self):
        with open(self.env["REX_SCENARIO"], "w", encoding="utf-8") as handle:
            json.dump(self.scenario, handle)
        with open(self.env["GH_SCENARIO"], "w", encoding="utf-8") as handle:
            json.dump(self.gh, handle)

    def given(self, **fields):
        self.scenario.update(fields)
        self.write_scenario()

    def given_github(self, lookup=None, required=None):
        self.gh = {"lookup": lookup, "required": required}
        self.write_scenario()

    def checkout(self, branch, remote="git@github.com:octo-org/app.git"):
        path = tempfile.mkdtemp(prefix="checkout-", dir=self.root)
        git("init", "-q", "-b", branch, path)
        git("-C", path, "remote", "add", "origin", remote)
        return path

    def session(self, session_id, path):
        """A session whose active window focuses one block working in `path`."""
        block = "block:" + session_id
        self.scenario["sessions"].append({"session_id": session_id, "label": session_id})
        self.scenario["views"][session_id] = {
            "session_id": session_id,
            "active_window_id": "window:" + session_id,
            "windows": [
                {"window_id": "window:" + session_id, "focused_block_id": block}
            ],
        }
        self.scenario["pwd"][block] = {"pwd": "file://studio.local" + path}
        self.write_scenario()

    def given_states(self, states):
        with open(daemon.STATES, "w", encoding="utf-8") as handle:
            json.dump({"version": 1, "states": states}, handle)

    def given_setup_options(self, options):
        with open(daemon.SETUP_OPTIONS, "w", encoding="utf-8") as handle:
            json.dump(options, handle)

    def calls(self):
        try:
            with open(self.env["REX_CALLS"], encoding="utf-8") as handle:
                return [json.loads(line) for line in handle]
        except OSError:
            return []

    def published(self):
        """(session, slot, value) for every label.lua update the daemon sent."""
        found = []
        for argv in self.calls():
            if "do" in argv and argv[argv.index("do") + 1] == LABEL_LUA:
                args = json.loads(argv[argv.index("--args") + 1])
                found.append((args["session"], args["slot"], args["value"]))
        return found

    def states(self):
        with open(daemon.STATES, encoding="utf-8") as handle:
            return json.load(handle)

    def emoji_settings(self, **values):
        values["icons"] = "emoji"
        return daemon.Settings(values)


class Poll(RexWorld):
    """Whole cycles against the stub Rex and the recorded GitHub answers."""

    def test_every_focused_checkout_publishes_its_glyph_and_modifiers(self):
        # The branches of the first recorded repository, one session each, so
        # the lookup aliases r0 b0 to b4 and the required-check aliases p0 and
        # p1 answer for them. The static sign-off hook answers "done", which
        # rides behind every open pull request.
        for number, (slug, branch) in enumerate(PAIRS[:5]):
            self.session("session:%d" % number, self.checkout(branch))
        self.given_github("lookup.json", "required_checks.json")
        settings = self.emoji_settings(signoffCommand=STATIC_SIGNOFF)

        with mock.patch.dict(os.environ, {"STATE": "done"}):
            daemon.cycle(settings)

        self.assertEqual(
            self.published(),
            [
                ("session:0", "pr", "✅🏁"),
                ("session:1", "pr", "✅🏁"),
                ("session:2", "pr", "🛑🏁"),
                ("session:3", "pr", "🆗🏁"),
                ("session:4", "pr", ""),
            ],
        )
        self.assertEqual(
            self.states(),
            {
                "version": 1,
                "states": {
                    "session:0": "mergeable",
                    "session:1": "mergeable",
                    "session:2": "blocked",
                    "session:3": "unstable",
                    "session:4": "",
                },
            },
        )

    def test_a_session_with_nothing_to_show_clears_only_its_pr_slot(self):
        self.session("session:gitlab", self.checkout("feature/x", "git@gitlab.com:o/r.git"))
        self.session("session:plain", tempfile.mkdtemp(dir=self.root))
        self.session("session:quiet-shell", self.checkout("feature/y"))
        self.scenario["pwd"]["block:session:quiet-shell"] = {}
        self.session("session:no-focus", self.checkout("feature/z"))
        del self.scenario["views"]["session:no-focus"]["windows"][0]["focused_block_id"]
        self.write_scenario()

        daemon.cycle(self.emoji_settings())

        self.assertEqual(
            self.published(),
            [
                ("session:gitlab", "pr", ""),
                ("session:plain", "pr", ""),
                ("session:quiet-shell", "pr", ""),
                ("session:no-focus", "pr", ""),
            ],
        )

    def test_a_detached_head_clears_the_pr_slot(self):
        path = self.checkout("feature/x")
        git("-C", path, "-c", "user.name=t", "-c", "user.email=t@t", "commit",
            "-q", "--allow-empty", "-m", "x")
        git("-C", path, "checkout", "-q", "--detach")
        self.session("session:detached", path)

        daemon.cycle(self.emoji_settings())

        self.assertEqual(self.published(), [("session:detached", "pr", "")])

    def test_a_session_rex_cannot_report_keeps_its_label_and_state(self):
        self.session("session:a", self.checkout("feature/a-clean"))
        self.session("session:b", self.checkout("feature/b-clean"))
        del self.scenario["views"]["session:a"]
        del self.scenario["pwd"]["block:session:b"]
        self.write_scenario()
        self.given_states({"session:a": "review", "session:b": "running"})
        self.given_github("lookup.json")

        daemon.cycle(self.emoji_settings())

        self.assertEqual(self.published(), [])
        self.assertEqual(
            self.states()["states"], {"session:a": "review", "session:b": "running"}
        )

    def test_github_failing_keeps_the_last_result_until_it_answers(self):
        self.session("session:a", self.checkout("feature/a-clean"))
        self.given_states({"session:a": "review"})
        self.given_github(lookup=None)

        daemon.cycle(self.emoji_settings())
        published_while_down = self.published()
        states_while_down = self.states()["states"]
        self.given_github("lookup.json")
        daemon.cycle(self.emoji_settings())

        self.assertEqual(published_while_down, [])
        self.assertEqual(states_while_down, {"session:a": "review"})
        self.assertEqual(self.published(), [("session:a", "pr", "✅")])
        self.assertEqual(self.states()["states"], {"session:a": "mergeable"})

    def test_a_label_rex_refused_keeps_the_last_published_state(self):
        self.session("session:a", self.checkout("feature/a-clean"))
        self.given(label_fails=["session:a"])
        self.given_states({"session:a": "review"})
        self.given_github("lookup.json")

        daemon.cycle(self.emoji_settings())

        self.assertEqual(self.published(), [("session:a", "pr", "✅")])
        self.assertEqual(self.states()["states"], {"session:a": "review"})

    def test_a_closed_session_leaves_the_states_file(self):
        self.session("session:a", self.checkout("feature/a-clean"))
        self.given_states({"session:a": "review", "session:closed": "merged"})
        self.given_github("lookup.json")

        daemon.cycle(self.emoji_settings())

        self.assertEqual(self.states()["states"], {"session:a": "mergeable"})

    def test_rex_down_changes_nothing(self):
        self.session("session:a", self.checkout("feature/a-clean"))
        self.given(down=True)
        self.given_states({"session:a": "review"})

        self.assertFalse(daemon.guarded_cycle(self.emoji_settings()))
        self.assertEqual(self.states()["states"], {"session:a": "review"})

    def test_an_outage_over_several_cycles_recovers_in_the_same_loop(self):
        self.session("session:a", self.checkout("feature/a-clean"))
        self.given(down=True)
        self.given_github("lookup.json")
        self.given_setup_options({"icons": "emoji"})
        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) == 3:
                self.given(down=False)
            if len(sleeps) == 4:
                raise StopLoop()

        with self.assertRaises(StopLoop):
            daemon.run_loop(sleep)

        self.assertEqual(sleeps, [120, 120, 120, 120])
        self.assertEqual(self.published(), [("session:a", "pr", "✅")])
        self.assertEqual(self.states()["states"], {"session:a": "mergeable"})


class SettingsLoading(RexWorld):
    """config.lua through Rex's Lua, and the setup overrides over it."""

    def test_no_config_file_runs_on_the_defaults_without_asking_rex(self):
        settings = daemon.load_settings(None)
        self.assertEqual(
            (settings.interval, settings.icons, settings.signoff),
            (120, daemon.DEFAULT_ICONS, ("", 20)),
        )
        self.assertEqual(self.calls(), [])

    def test_setup_options_override_the_config_file(self):
        with open(daemon.CONFIG, "w", encoding="utf-8") as handle:
            handle.write("return {}\n")
        self.given(config={"refreshIntervalSeconds": 300, "icons": "emoji", "unstable": "warn"})
        self.given_setup_options({"refreshIntervalSeconds": 90})

        settings = daemon.load_settings(None)

        self.assertEqual(settings.interval, 90)
        self.assertEqual(settings.icons["unstable"], "⚠️")
        self.assertEqual(
            self.calls(),
            [
                [
                    "--autostart=false",
                    "do",
                    LOAD_CONFIG_LUA,
                    "--args",
                    json.dumps({"path": daemon.CONFIG}),
                    "--json",
                ]
            ],
        )

    def test_setup_options_with_an_icons_list_still_apply_the_interval(self):
        self.given_setup_options({"icons": [], "refreshIntervalSeconds": 90})

        settings = daemon.load_settings(None)

        self.assertEqual((settings.interval, settings.icons), (90, daemon.DEFAULT_ICONS))

    def test_a_config_rex_cannot_load_keeps_the_current_settings(self):
        with open(daemon.CONFIG, "w", encoding="utf-8") as handle:
            handle.write("return {\n")
        self.given(config=None)
        current = daemon.Settings({"refreshIntervalSeconds": 600})

        self.assertIs(daemon.load_settings(current), current)


class RexAdapter(RexWorld):
    """What rex_session asks Rex and how it reads the answers."""

    def test_sessions_keep_the_order_rex_lists_them_in(self):
        self.given(
            sessions=[
                {"session_id": "session:b", "label": "beta", "windows": 2},
                {"session_id": "session:a", "label": "alpha"},
            ]
        )
        self.assertEqual(
            rex_session.list_sessions(),
            [{"id": "session:b", "label": "beta"}, {"id": "session:a", "label": "alpha"}],
        )

    def test_an_unreadable_session_list_is_unavailable(self):
        self.given(sessions=[{"session_id": "session:a"}])
        with self.assertRaises(rex_session.RexUnavailable):
            rex_session.list_sessions()

    def test_every_call_leaves_a_stopped_server_stopped(self):
        rex_session.list_sessions()
        self.assertEqual(self.calls(), [["--autostart=false", "session", "ls", "--json"]])

    def test_the_focused_block_is_the_active_window_s(self):
        self.given(
            views={
                "session:a": {
                    "session_id": "session:a",
                    "active_window_id": "window:2",
                    "windows": [
                        {"window_id": "window:1", "focused_block_id": "block:1"},
                        {"window_id": "window:2", "focused_block_id": "block:2"},
                    ],
                }
            }
        )
        self.assertEqual(rex_session.focused_block("session:a"), "block:2")

    def test_a_view_without_an_active_window_focuses_nothing(self):
        self.given(views={"session:a": {"session_id": "session:a", "windows": []}})
        self.assertEqual(rex_session.focused_block("session:a"), "")

    def test_a_view_of_another_session_is_unavailable(self):
        self.given(views={"session:a": {"session_id": "session:b", "windows": []}})
        with self.assertRaises(rex_session.RexUnavailable):
            rex_session.focused_block("session:a")

    def test_the_pwd_url_becomes_a_local_path(self):
        self.given(pwd={"block:1": {"pwd": "file://studio.local/Users/me/my%20repo"}})
        self.assertEqual(rex_session.block_pwd("session:a", "block:1"), "/Users/me/my repo")

    def test_the_pwd_call_names_the_session_and_block(self):
        self.given(pwd={"block:1": {}})
        rex_session.block_pwd("session:a", "block:1")
        self.assertEqual(
            self.calls(),
            [["--autostart=false", "block", "call", "-s", "session:a", "-b", "block:1", "pwd"]],
        )

    def test_a_shell_that_never_reported_a_directory_has_none(self):
        self.given(pwd={"block:1": {}})
        self.assertEqual(rex_session.block_pwd("session:a", "block:1"), "")

    def test_the_label_update_goes_as_one_json_object(self):
        rex_session.update_label("session:a", "pr", "")
        self.assertEqual(
            self.calls(),
            [
                [
                    "--autostart=false",
                    "do",
                    LABEL_LUA,
                    "--args",
                    '{"session": "session:a", "slot": "pr", "value": ""}',
                ]
            ],
        )

    def test_rex_bin_names_the_binary(self):
        self.assertEqual(rex_session.rex_binary(), self.env["REX_BIN"])


class CommandLine(RexWorld):
    """`--once`, `--query` and `--resolve`, run the way a person runs them."""

    def run_daemon(self, args, text=""):
        env = dict(os.environ)
        env["HOME"] = self.root
        for name in ("XDG_STATE_HOME", "XDG_CONFIG_HOME"):
            env.pop(name, None)
        state = os.path.join(self.root, ".local", "state", "rex", "rex-pr-emoji")
        os.makedirs(state, exist_ok=True)
        with open(os.path.join(state, "setup-options.json"), "w", encoding="utf-8") as handle:
            json.dump({"icons": "emoji"}, handle)
        done = subprocess.run(
            [sys.executable, SCRIPT] + args,
            input=text.encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            timeout=60,
        )
        return done.returncode, done.stdout.decode("utf-8")

    def test_query_answers_per_branch(self):
        self.given_github("lookup.json")
        self.assertEqual(
            self.run_daemon(["--query", APP], "feature/a-clean\n"),
            (0, "feature/a-clean\t✅\n"),
        )

    def test_resolve_answers_per_repository_and_branch(self):
        self.given_github("lookup.json")
        self.assertEqual(
            self.run_daemon(["--resolve"], "%s\tfeature/a-clean\n" % APP),
            (0, "%s\tfeature/a-clean\t✅\n" % APP),
        )

    def test_once_runs_one_cycle(self):
        self.session("session:a", self.checkout("feature/a-clean"))
        self.given_github("lookup.json")
        self.assertEqual(self.run_daemon(["--once"]), (0, ""))
        self.assertEqual(self.published(), [("session:a", "pr", "✅")])


PLIST = os.path.join(HERE, "launchd", "dev.bauke.rex-pr-emoji.plist")


class LaunchAgent(unittest.TestCase):
    def test_launchd_starts_the_loop_and_keeps_it_alive(self):
        with open(PLIST, "rb") as handle:
            job = plistlib.load(handle)
        self.assertEqual(
            (job["Label"], job["RunAtLoad"], job["KeepAlive"], job["ProgramArguments"]),
            ("dev.bauke.rex-pr-emoji", True, True, ["@PYTHON@", "@REPO@/daemon.py"]),
        )

    @unittest.skipUnless(shutil.which("plutil"), "plutil is macOS-only")
    def test_plutil_accepts_the_plist(self):
        done = subprocess.run(["plutil", "-lint", PLIST], stdout=subprocess.PIPE)
        self.assertEqual(done.returncode, 0, done.stdout)


def host_lua():
    """The host Lua interpreter the label contract runs under, if any."""
    named = os.environ.get("LUA")
    if named:
        return named
    for name in ("lua", "lua5.4", "lua5.3"):
        found = shutil.which(name)
        if found:
            return found
    return None


LUA = host_lua()


@unittest.skipUnless(LUA, "needs a host Lua 5.3+ interpreter: install lua, or set LUA")
class LuaFile(unittest.TestCase):
    """A Rex Lua file run under a host Lua with the Rex API mocked."""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="rex-label-")
        self.addCleanup(shutil.rmtree, self.home, True)
        self.labels = os.path.join(self.home, ".local", "state", "rex", "labels")

    def run_lua(self, mode, path, scenario):
        scenario_path = os.path.join(self.home, "scenario.json")
        with open(scenario_path, "w", encoding="utf-8") as handle:
            json.dump(scenario, handle, ensure_ascii=False)
        env = {"HOME": self.home, "PATH": os.environ.get("PATH", "")}
        done = subprocess.run(
            [LUA, REX_HOST, mode, path, scenario_path],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            timeout=30,
        )
        self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8"))
        return json.loads(done.stdout.decode("utf-8"))

    def given_record(self, session_id, record):
        os.makedirs(self.labels, exist_ok=True)
        with open(os.path.join(self.labels, session_id + ".json"), "w", encoding="utf-8") as handle:
            json.dump(record, handle, ensure_ascii=False)

    def record(self, session_id):
        with open(os.path.join(self.labels, session_id + ".json"), encoding="utf-8") as handle:
            return json.load(handle)


class SharedLabel(LuaFile):
    """label.lua: the slots, the composed label and a person's rename."""

    def update(self, shown, session_id, slot, value):
        return self.run_lua(
            "module",
            LABEL_LUA,
            {"labels": {session_id: shown}, "update": [session_id, slot, value]},
        )

    def test_a_new_file_takes_the_visible_label_as_its_base(self):
        outcome = self.update("app", "session:a", "pr", "✅")
        self.assertEqual(outcome["calls"], [{"session_id": "session:a", "label": "✅ app"}])
        self.assertEqual(
            self.record("session:a"), {"base": "app", "pr": "✅", "written": "✅ app"}
        )

    def test_stack_and_pr_glyphs_adjoin_in_front_of_one_space(self):
        self.given_record("session:a", {"base": "app", "stack": "🍎", "written": "🍎 app"})
        outcome = self.update("🍎 app", "session:a", "pr", "✅")
        self.assertEqual(outcome["labels"], {"session:a": "🍎✅ app"})

    def test_purpose_and_other_fields_survive_an_update(self):
        self.given_record(
            "session:a",
            {"base": "app", "written": "app", "purpose": "ship the login", "title": "x"},
        )
        self.update("app", "session:a", "pr", "✅")
        self.assertEqual(
            self.record("session:a"),
            {
                "base": "app",
                "pr": "✅",
                "written": "✅ app",
                "purpose": "ship the login",
                "title": "x",
            },
        )

    def test_clearing_the_pr_slot_leaves_the_stack_glyph(self):
        self.given_record(
            "session:a", {"base": "app", "stack": "🍎", "pr": "✅", "written": "🍎✅ app"}
        )
        outcome = self.update("🍎✅ app", "session:a", "pr", "")
        self.assertEqual(outcome["labels"], {"session:a": "🍎 app"})
        self.assertEqual(
            self.record("session:a"), {"base": "app", "stack": "🍎", "written": "🍎 app"}
        )

    def test_a_rename_that_keeps_the_glyphs_strips_them_from_the_base(self):
        self.given_record("session:a", {"base": "app", "pr": "✅", "written": "✅ app"})
        outcome = self.update("✅ login fix", "session:a", "pr", "❌")
        self.assertEqual(outcome["labels"], {"session:a": "❌ login fix"})
        self.assertEqual(
            self.record("session:a"),
            {"base": "login fix", "pr": "❌", "written": "❌ login fix", "renamed": True},
        )

    def test_a_rename_that_drops_the_glyphs_becomes_the_base(self):
        self.given_record("session:a", {"base": "app", "pr": "✅", "written": "✅ app"})
        outcome = self.update("login fix", "session:a", "pr", "✅")
        self.assertEqual(outcome["labels"], {"session:a": "✅ login fix"})
        self.assertEqual(self.record("session:a")["renamed"], True)

    def test_glyphs_that_do_not_lead_stay_in_the_base(self):
        self.given_record("session:a", {"base": "app", "pr": "✅", "written": "✅ app"})
        outcome = self.update("notes ✅ app", "session:a", "pr", "✅")
        self.assertEqual(outcome["labels"], {"session:a": "✅ notes ✅ app"})

    def test_a_renamed_base_is_protected_from_base_writers(self):
        self.given_record(
            "session:a", {"base": "mine", "renamed": True, "written": "mine"}
        )
        outcome = self.update("mine", "session:a", "base", "Generated title")
        self.assertEqual(outcome["calls"], [])
        self.assertEqual(self.record("session:a")["base"], "mine")

    def test_a_base_writer_sets_the_base_until_a_rename(self):
        self.given_record("session:a", {"base": "app", "pr": "✅", "written": "✅ app"})
        outcome = self.update("✅ app", "session:a", "base", "Generated title")
        self.assertEqual(outcome["labels"], {"session:a": "✅ Generated title"})

    def test_rex_is_asked_only_when_the_label_changes(self):
        self.given_record("session:a", {"base": "app", "pr": "✅", "written": "✅ app"})
        outcome = self.update("✅ app", "session:a", "pr", "✅")
        self.assertEqual(outcome["calls"], [])
        self.assertEqual(outcome["result"], {"label": "✅ app", "changed": False})

    def test_a_label_rex_refuses_is_not_recorded_as_written(self):
        self.given_record("session:a", {"base": "app", "written": "app"})
        outcome = self.run_lua(
            "module",
            LABEL_LUA,
            {
                "labels": {"session:a": "app"},
                "update": ["session:a", "pr", "✅"],
                "set_label_error": "session busy",
            },
        )
        self.assertEqual(outcome["error"], "label: set_label session:a: session busy")
        self.assertEqual(self.record("session:a")["written"], "app")

    def test_a_label_rex_refuses_leaves_the_record_as_it_was(self):
        self.given_record("session:a", {"base": "app", "pr": "❌", "written": "❌ app"})
        self.run_lua(
            "module",
            LABEL_LUA,
            {
                "labels": {"session:a": "❌ app"},
                "update": ["session:a", "pr", "✅"],
                "set_label_error": "session busy",
            },
        )
        self.assertEqual(
            self.record("session:a"), {"base": "app", "pr": "❌", "written": "❌ app"}
        )

    def test_a_rename_after_a_refused_label_strips_the_committed_glyph(self):
        self.given_record("session:a", {"base": "app", "pr": "❌", "written": "❌ app"})
        self.run_lua(
            "module",
            LABEL_LUA,
            {
                "labels": {"session:a": "❌ app"},
                "update": ["session:a", "pr", "✅"],
                "set_label_error": "session busy",
            },
        )
        retried = self.update("❌ new", "session:a", "pr", "✅")
        cleared = self.update("✅ new", "session:a", "pr", "")
        self.assertEqual(
            (retried["labels"], cleared["labels"]),
            ({"session:a": "✅ new"}, {"session:a": "new"}),
        )

    def test_interleaved_stack_and_pr_updates_keep_both_slots(self):
        self.given_record("session:a", {"base": "app", "written": "app"})
        outcome = self.run_lua(
            "module",
            LABEL_LUA,
            {
                "labels": {"session:a": "app"},
                "updates": [["session:a", "pr", "✅"], ["session:a", "stack", "🍎"]],
            },
        )
        self.assertEqual(outcome["labels"], {"session:a": "🍎✅ app"})
        self.assertEqual(
            self.record("session:a"),
            {"base": "app", "stack": "🍎", "pr": "✅", "written": "🍎✅ app"},
        )

    def test_interleaved_updates_leave_no_staging_file_or_lock_behind(self):
        self.given_record("session:a", {"base": "app", "written": "app"})
        self.run_lua(
            "module",
            LABEL_LUA,
            {
                "labels": {"session:a": "app"},
                "updates": [["session:a", "pr", "✅"], ["session:a", "stack", "🍎"]],
            },
        )
        self.assertEqual(os.listdir(self.labels), ["session:a.json"])

    def test_the_lock_is_released_on_every_way_out(self):
        cases = [
            ("updated", {"labels": {"session:a": "app"}, "update": ["session:a", "pr", "✅"]}),
            (
                "refused",
                {
                    "labels": {"session:a": "app"},
                    "update": ["session:a", "pr", "✅"],
                    "set_label_error": "session busy",
                },
            ),
            ("no session", {"labels": {}, "update": ["session:a", "pr", "✅"]}),
        ]
        for name, scenario in cases:
            with self.subTest(name):
                self.run_lua("module", LABEL_LUA, scenario)
                self.assertFalse(os.path.exists(os.path.join(self.labels, "session:a.json.lock")))

    def test_the_lock_is_released_when_the_record_is_unreadable(self):
        os.makedirs(self.labels)
        with open(os.path.join(self.labels, "session:a.json"), "w", encoding="utf-8") as handle:
            handle.write("not json")
        outcome = self.update("app", "session:a", "pr", "✅")
        self.assertTrue(outcome["error"].startswith("label: unreadable "))
        self.assertFalse(os.path.exists(os.path.join(self.labels, "session:a.json.lock")))

    def given_lock(self, session_id, owner):
        lock = os.path.join(self.labels, session_id + ".json.lock")
        os.makedirs(lock)
        if owner is not None:
            with open(os.path.join(lock, "owner"), "w", encoding="utf-8") as handle:
                handle.write(owner)

    def test_a_lock_a_dead_writer_left_is_broken(self):
        cases = [
            ("owner older than the stale age", "1000 dead-writer"),
            ("no owner after the wait", None),
        ]
        for name, owner in cases:
            with self.subTest(name):
                self.given_record("session:a", {"base": "app", "written": "app"})
                self.given_lock("session:a", owner)
                outcome = self.run_lua(
                    "module",
                    LABEL_LUA,
                    {
                        "now": 2000,
                        "labels": {"session:a": "app"},
                        "update": ["session:a", "pr", "✅"],
                    },
                )
                self.assertEqual(outcome["result"], {"label": "✅ app", "changed": True})
                self.assertFalse(os.path.exists(os.path.join(self.labels, "session:a.json.lock")))

    def test_a_lock_a_live_writer_holds_is_an_error_after_a_bounded_wait(self):
        self.given_record("session:a", {"base": "app", "written": "app"})
        self.given_lock("session:a", "1990 live-writer")
        outcome = self.run_lua(
            "module",
            LABEL_LUA,
            {"now": 2000, "labels": {"session:a": "app"}, "update": ["session:a", "pr", "✅"]},
        )
        self.assertEqual(
            (outcome["error"], outcome["calls"], self.record("session:a")),
            ("label: session:a is locked by another writer", [], {"base": "app", "written": "app"}),
        )

    def test_rex_do_hands_the_update_over_in_rex_args(self):
        outcome = self.run_lua(
            "script",
            LABEL_LUA,
            {
                "labels": {"session:a": "app"},
                "args": {"session": "session:a", "slot": "pr", "value": "❔"},
            },
        )
        self.assertEqual(outcome["result"], {"label": "❔ app", "changed": True})

    def test_a_session_rex_does_not_know_is_an_error(self):
        outcome = self.run_lua(
            "module", LABEL_LUA, {"labels": {}, "update": ["session:gone", "pr", "✅"]}
        )
        self.assertEqual(outcome["error"], "label: no session session:gone")


class ConfigLoader(LuaFile):
    """load_config.lua: config.lua as a host Lua 5.2+ reads it."""

    lua51 = False

    def load_path(self, path):
        return self.run_lua(
            "script", LOAD_CONFIG_LUA, {"args": {"path": path}, "lua51": self.lua51}
        )

    def load(self, text):
        path = os.path.join(self.home, "config.lua")
        if text is not None:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)
        return self.load_path(path)

    def test_the_table_reaches_the_daemon(self):
        outcome = self.load(
            'return { refreshIntervalSeconds = 300, icons = "emoji",\n'
            '  signoffCommand = "~/bin/pr-signoff", signoffTimeoutSeconds = 5 }\n'
        )
        self.assertEqual(
            outcome["result"],
            {
                "refreshIntervalSeconds": 300,
                "icons": "emoji",
                "signoffCommand": "~/bin/pr-signoff",
                "signoffTimeoutSeconds": 5,
            },
        )

    def test_a_missing_file_is_an_empty_table(self):
        self.assertEqual(self.load(None)["result"], [])

    def test_a_config_has_nothing_to_call(self):
        cases = [
            ("os", 'return { icons = os.getenv("HOME") }\n'),
            ("os", "os.exit(3)\nreturn {}\n"),
            ("print", 'print("hello")\nreturn {}\n'),
        ]
        for name, text in cases:
            with self.subTest(text):
                self.assertIn(name, self.load(text)["error"])

    def test_a_binary_chunk_is_refused(self):
        outcome = self.load("\x1bLua return {}\n")
        self.assertIn("is a binary chunk, not a settings table", outcome["error"])

    def test_the_sample_config_loads_to_the_defaults(self):
        outcome = self.load_path(os.path.join(HERE, "config.example.lua"))
        settings = daemon.Settings(outcome["result"])
        self.assertEqual(
            (settings.interval, settings.icons, settings.signoff),
            (120, daemon.DEFAULT_ICONS, ("", 20)),
        )


class ConfigLoaderOnLua51(ConfigLoader):
    """load_config.lua: config.lua as Rex's Lua 5.1 reads it, where load takes
    only a reader function."""

    lua51 = True

    def test_icons_and_interval_reach_the_daemon(self):
        outcome = self.load('return { icons = "emoji", refreshIntervalSeconds = 90 }\n')
        self.assertEqual(outcome["result"], {"icons": "emoji", "refreshIntervalSeconds": 90})


if __name__ == "__main__":
    unittest.main()
