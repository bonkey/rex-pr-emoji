#!/usr/bin/env python3
# Offline tests for `--sort` and `--sort-name` and the palette actions that
# start them:
#
#   python3 -m unittest discover
#
# The pure ordering runs in process. The end-to-end cases run the daemon as the
# action does, as a fresh process against the stateful stub Rex from
# test_daemon.py, whose `session move` reorders the list the next `session ls`
# answers with. The action cases load init.lua under a host Lua with the Rex
# API mocked by fixtures/lua/rex_host.lua, whose rex.exec.start runs the sort
# to the end, so a palette action is followed all the way to the moves.

import fcntl
import json
import os
import subprocess
import sys
import time
import unittest

import daemon
from test_daemon import HERE, LUA, REX_HOST, SCRIPT, RexWorld, executable

RECORD = {"base": "checkout", "stack": "🍎", "pr": "✅", "written": "🍎✅ checkout"}


class SessionNames(unittest.TestCase):
    """The base name a session sorts by, read the way label.lua reads it."""

    CASES = [
        ("a label label.lua never wrote", "Fix Login", None, "Fix Login"),
        ("the label label.lua last wrote", "🍎✅ checkout", RECORD, "checkout"),
        ("a rename behind the old glyphs", "🍎✅ my name", RECORD, "my name"),
        ("a rename that dropped the glyphs", "my name", RECORD, "my name"),
        ("glyphs not followed by a space", "🍎✅name", RECORD, "🍎✅name"),
        ("glyphs that are the whole label", "🍎✅", RECORD, ""),
        ("other glyphs in front", "✅ checkout", RECORD, "✅ checkout"),
        ("a record with no written label", "shown", {"base": "kept"}, "kept"),
        ("a record with no base", "shown", {"written": "other"}, "shown"),
        ("a glyphless rename", "new", {"base": "old", "written": "old"}, "new"),
    ]

    def test_base_name(self):
        for case, label, record, expected in self.CASES:
            with self.subTest(case):
                self.assertEqual(daemon.base_name(label, record), expected)


class SortPlan(unittest.TestCase):
    """The order a sort wants and the moves that get there, without Rex."""

    def test_sessions_sort_by_state_in_the_documented_order(self):
        names = {"a": "a", "b": "b", "c": "c", "d": "d", "e": "e"}
        states = {"a": "running", "b": "merged", "c": "mergeable", "d": "failing", "e": "draft"}
        self.assertEqual(
            sorted(["a", "b", "c", "d", "e"], key=daemon.by_state(states, names)),
            ["c", "d", "a", "e", "b"],
        )

    def test_the_whole_order_is_what_the_readme_says(self):
        names = {name: name for name in daemon.SORT_ORDER}
        states = {name: name for name in daemon.SORT_ORDER}
        self.assertEqual(
            sorted(reversed(daemon.SORT_ORDER), key=daemon.by_state(states, names)),
            [
                "mergeable",
                "unstable",
                "conflict",
                "failing",
                "failing_growing",
                "ejected",
                "conversation",
                "blocked",
                "review",
                "running",
                "queued",
                "draft",
                "no_pr",
                "merged",
                "closed",
            ],
        )

    def test_an_unknown_or_absent_state_sorts_last_by_name(self):
        names = {"a": "a", "b": "b", "c": "c", "d": "d"}
        states = {"a": "", "c": "closed", "d": "invented"}
        self.assertEqual(
            sorted(["d", "c", "b", "a"], key=daemon.by_state(states, names)),
            ["c", "a", "b", "d"],
        )

    def test_the_name_decides_inside_a_state(self):
        names = {"a": "task-153", "b": "task-132", "c": "task-143"}
        states = {"a": "mergeable", "b": "mergeable", "c": "mergeable"}
        self.assertEqual(
            sorted(["a", "b", "c"], key=daemon.by_state(states, names)), ["b", "c", "a"]
        )

    def test_the_name_sort_ignores_the_state(self):
        names = {"a": "zeta", "b": "alpha", "c": "mid"}
        self.assertEqual(sorted(["a", "b", "c"], key=daemon.by_name(names)), ["b", "c", "a"])

    MOVES = [
        ("an ordered list moves nothing", ["a", "b", "c"], ["a", "b", "c"], []),
        ("one late session moves forward", ["b", "c", "d", "a"], ["a", "b", "c", "d"], [("a", 1)]),
        ("one early session moves back", ["d", "a", "b", "c"], ["a", "b", "c", "d"], [("d", 4)]),
        ("a reversed list", ["c", "b", "a"], ["a", "b", "c"], [("a", 1), ("b", 2)]),
        ("a swapped pair", ["a", "b"], ["b", "a"], [("b", 1)]),
        ("an empty list", [], [], []),
    ]

    def test_move_plan(self):
        for case, order, wanted, expected in self.MOVES:
            with self.subTest(case):
                self.assertEqual(daemon.move_plan(order, wanted), expected)


class SortWorld(RexWorld):
    """Four sessions in Rex, the label files label.lua left for two of them and
    the states file the last cycle wrote, all under a temporary HOME."""

    def setUp(self):
        super().setUp()
        self.state = os.path.join(self.root, ".local", "state", "rex")
        os.makedirs(os.path.join(self.state, "labels"))
        os.makedirs(os.path.join(self.state, "rex-pr-emoji"))
        self.given_sessions(
            [
                ("session:a", "🟡 TASK-153"),
                ("session:b", "task-101"),
                ("session:c", "✅ TASK-143"),
                ("session:d", "notes"),
            ]
        )
        self.given_label("session:a", {"base": "TASK-153", "pr": "🟡", "written": "🟡 TASK-153"})
        self.given_label("session:c", {"base": "TASK-143", "pr": "✅", "written": "✅ TASK-143"})
        # By state: c a b d. By name: d b c a.
        self.given_sort_states(
            {"session:a": "running", "session:b": "merged", "session:c": "mergeable"}
        )

    def given_sessions(self, sessions):
        self.given(
            sessions=[{"session_id": found, "label": label} for found, label in sessions]
        )

    def given_label(self, session_id, record):
        path = os.path.join(self.state, "labels", session_id + ".json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(record, handle, ensure_ascii=False)

    def given_sort_states(self, states):
        path = os.path.join(self.state, "rex-pr-emoji", "states.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"version": 1, "states": states}, handle)

    def environment(self):
        env = dict(os.environ)
        env["HOME"] = self.root
        for name in ("XDG_STATE_HOME", "XDG_CONFIG_HOME"):
            env.pop(name, None)
        return env

    def order(self):
        with open(self.env["REX_SCENARIO"], encoding="utf-8") as handle:
            return [row["session_id"] for row in json.load(handle)["sessions"]]

    def commands(self):
        """The Rex subcommand of every call, as `session ls` or `session move`."""
        return [" ".join(argv[1:3]) for argv in self.calls()]

    def run_daemon(self, args, env=None):
        done = subprocess.run(
            [sys.executable, SCRIPT] + args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env or self.environment(),
            timeout=60,
        )
        return done.returncode, done.stderr.decode("utf-8", "replace")

    def daemon_log(self):
        try:
            with open(self.path("daemon.log"), encoding="utf-8") as handle:
                return handle.read()
        except OSError:
            return ""

    def path(self, name):
        return os.path.join(self.state, "rex-pr-emoji", name)


class SortEndToEnd(SortWorld):
    """`--sort` and `--sort-name` run the way the action starts them."""

    def test_a_sort_puts_the_mergeable_session_first_and_the_unknown_one_last(self):
        code, _ = self.run_daemon(["--sort"])
        self.assertEqual(code, 0)
        self.assertEqual(self.order(), ["session:c", "session:a", "session:b", "session:d"])

    def test_a_sort_by_name_ignores_the_states_and_the_glyphs(self):
        code, _ = self.run_daemon(["--sort-name"])
        self.assertEqual(code, 0)
        self.assertEqual(self.order(), ["session:d", "session:b", "session:c", "session:a"])

    def test_a_sort_only_lists_and_moves_and_needs_no_gh(self):
        env = self.environment()
        env["PATH"] = ""
        code, _ = self.run_daemon(["--sort"], env)
        self.assertEqual(code, 0)
        self.assertEqual(
            set(self.commands()), {"session ls", "session move"}
        )

    def test_an_ordered_list_moves_nothing(self):
        self.given_sort_states(
            {"session:a": "mergeable", "session:b": "review", "session:c": "running"}
        )
        code, _ = self.run_daemon(["--sort"])
        self.assertEqual(code, 0)
        self.assertEqual(self.commands(), ["session ls"])

    def test_equal_names_keep_their_order(self):
        self.given_sessions([("session:x", "Same"), ("session:y", "same"), ("session:z", "a")])
        code, _ = self.run_daemon(["--sort-name"])
        self.assertEqual(code, 0)
        self.assertEqual(self.order(), ["session:z", "session:x", "session:y"])

    def test_a_renamed_session_sorts_by_its_new_name(self):
        # By its base, TASK-153, or by the label it shows, it would come last.
        self.given_sessions([("session:b", "mm"), ("session:a", "🟡 aa")])
        code, _ = self.run_daemon(["--sort-name"])
        self.assertEqual(code, 0)
        self.assertEqual(self.order(), ["session:a", "session:b"])

    def test_a_sort_without_states_orders_by_name(self):
        os.remove(os.path.join(self.state, "rex-pr-emoji", "states.json"))
        code, _ = self.run_daemon(["--sort"])
        self.assertEqual(code, 0)
        self.assertEqual(self.order(), ["session:d", "session:b", "session:c", "session:a"])

    def test_a_rejected_move_fails_the_sort(self):
        self.given(move_rejects=["session:c"])
        code, _ = self.run_daemon(["--sort"])
        self.assertEqual(code, 1)
        self.assertIn("stopped after 0 of 1 moves", self.daemon_log())
        self.assertEqual(self.order(), ["session:a", "session:b", "session:c", "session:d"])

    def test_a_sort_while_rex_is_down_fails(self):
        self.given(down=True)
        code, _ = self.run_daemon(["--sort"])
        self.assertEqual(code, 1)

    def test_a_sort_that_fails_says_why_in_the_daemon_log(self):
        self.given(down=True)
        for command, line in [
            ("--sort", "pr-emoji: sort by state: "),
            ("--sort-name", "pr-emoji: sort by name: "),
        ]:
            with self.subTest(command):
                self.run_daemon([command])
                self.assertIn(line, self.daemon_log())

    def test_a_sort_appends_to_the_daemon_log(self):
        with open(self.path("daemon.log"), "w", encoding="utf-8") as handle:
            handle.write("2026-12-01 10:00:00 pr-emoji: an earlier cycle\n")
        self.run_daemon(["--sort"])
        self.assertEqual(
            self.daemon_log().splitlines()[0],
            "2026-12-01 10:00:00 pr-emoji: an earlier cycle",
        )
        self.assertIn("pr-emoji: sort by state: 1 moves", self.daemon_log())


class SortLock(SortWorld):
    """One sort at a time: a sort waits for the one before it to finish, then
    lists the sessions afresh."""

    def hold_the_sort_lock(self):
        handle = open(self.path("sort.lock"), "a")
        self.addCleanup(handle.close)
        fcntl.flock(handle, fcntl.LOCK_EX)
        return handle

    def start_daemon(self, args):
        started = subprocess.Popen(
            [sys.executable, SCRIPT] + args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=self.environment(),
        )
        self.addCleanup(started.wait, 60)
        self.addCleanup(started.kill)
        return started

    def wait_for_log(self, text, times=1):
        deadline = time.monotonic() + 30
        while self.daemon_log().count(text) < times and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.daemon_log().count(text), times)

    def test_a_sort_waits_for_the_lock_before_it_asks_rex(self):
        held = self.hold_the_sort_lock()
        started = self.start_daemon(["--sort"])
        self.wait_for_log("sort by state: waiting for another sort")
        self.assertEqual(self.calls(), [])
        held.close()
        self.assertEqual(started.wait(60), 0)
        self.assertEqual(self.order(), ["session:c", "session:a", "session:b", "session:d"])

    def test_two_overlapping_sorts_end_in_the_right_order(self):
        held = self.hold_the_sort_lock()
        first = self.start_daemon(["--sort"])
        second = self.start_daemon(["--sort"])
        self.wait_for_log("sort by state: waiting for another sort", times=2)
        held.close()
        self.assertEqual([first.wait(60), second.wait(60)], [0, 0])
        self.assertEqual(self.order(), ["session:c", "session:a", "session:b", "session:d"])
        self.assertEqual(self.commands(), ["session ls", "session move", "session ls"])

    def test_a_sort_after_a_sort_starts_from_the_order_it_left(self):
        self.run_daemon(["--sort"])
        code, _ = self.run_daemon(["--sort-name"])
        self.assertEqual(code, 0)
        self.assertEqual(self.order(), ["session:d", "session:b", "session:c", "session:a"])


@unittest.skipUnless(LUA, "needs a host Lua 5.3+ interpreter: install lua, or set LUA")
class SortActions(SortWorld):
    """init.lua under a host Lua: setup, the two actions and what they start."""

    def setUp(self):
        super().setUp()
        self.plugins = os.path.join(self.root, "plugins")
        os.makedirs(self.plugins)
        # The installed name package.path finds, whatever this checkout is called.
        os.symlink(HERE, os.path.join(self.plugins, "rex-pr-emoji"))
        # The action starts `python3` from PATH; make that this interpreter,
        # whatever version manager the PATH would find under another HOME.
        executable(
            os.path.join(self.root, "bin", "python3"),
            '#!/bin/sh\nexec "%s" "$@"\n' % sys.executable,
        )
        self.options = os.path.join(self.state, "rex-pr-emoji", "setup-options.json")

    def run_plugin(self, setup, run=(), **scenario):
        scenario.update({"module": "rex-pr-emoji", "setup": setup, "run": list(run)})
        path = os.path.join(self.root, "lua-scenario.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(scenario, handle)
        done = subprocess.run(
            [LUA, REX_HOST, "plugin", self.plugins, path],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=self.environment(),
            timeout=60,
        )
        self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8"))
        return json.loads(done.stdout.decode("utf-8"))

    def saved_options(self):
        with open(self.options, encoding="utf-8") as handle:
            return json.load(handle)

    def test_setup_registers_both_actions(self):
        found = self.run_plugin({})
        self.assertEqual(
            found["actions"],
            [
                {"name": "rex-pr-emoji.sort", "title": "Sort sessions by pull request state"},
                {"name": "rex-pr-emoji.sort-name", "title": "Sort sessions by name"},
            ],
        )

    def test_the_state_action_starts_a_detached_sort(self):
        found = self.run_plugin({}, ["rex-pr-emoji.sort"])
        self.assertEqual(
            found["starts"],
            [
                {
                    "argv": [
                        "python3",
                        os.path.join(self.plugins, "rex-pr-emoji", "daemon.py"),
                        "--sort",
                    ],
                    "options": {"detach": True, "stdout": False, "stderr": False},
                }
            ],
        )
        self.assertEqual(self.order(), ["session:c", "session:a", "session:b", "session:d"])

    def test_the_name_action_sorts_by_name(self):
        found = self.run_plugin({}, ["rex-pr-emoji.sort-name"])
        self.assertEqual(found["runs"], [""])
        self.assertEqual(self.order(), ["session:d", "session:b", "session:c", "session:a"])

    def test_an_action_that_cannot_start_the_sort_fails(self):
        found = self.run_plugin({}, ["rex-pr-emoji.sort"], start_error="spawn refused")
        self.assertEqual(
            found["runs"], ["rex-pr-emoji: could not start the sort: spawn refused"]
        )

    def test_setup_options_reach_the_daemon(self):
        self.run_plugin({"icons": "emoji", "refreshIntervalSeconds": 90})
        self.assertEqual(
            daemon.read_setup_options(self.options),
            {"icons": "emoji", "refreshIntervalSeconds": 90},
        )
        self.assertFalse(os.path.exists(self.options + ".tmp"))

    def test_an_empty_setup_clears_earlier_options(self):
        self.run_plugin({"icons": "emoji"})
        self.run_plugin({})
        self.assertEqual(self.saved_options(), {})

    def test_an_unknown_option_is_refused(self):
        found = self.run_plugin({"interval": 90})
        self.assertIn("unknown setup option interval", found["error"])
        self.assertEqual(found["actions"], [])


if __name__ == "__main__":
    unittest.main()
