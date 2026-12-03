#!/usr/bin/env python3
# The Rex side of the daemon: the one place that knows how to launch the Rex
# CLI and what its JSON looks like. Shapes as Rex 0.1.0-preview.21 answers:
#
#   rex session ls --json                    {"sessions": [{"session_id", "label", ...}]}
#   rex session inspect <id> --json          {"session_id", "active_window_id",
#                                             "windows": [{"window_id", "focused_block_id", ...}]}
#   rex block call -s <id> -b <block> pwd    {"pwd": "file://host/path"}, or {} when the
#                                            shell has never reported a directory
#   rex session move <id> --index <n>        moves the session to one-based position n
#
# Every call is bounded by a timeout and never starts a Rex server of its own
# (`--autostart=false`): while Rex is down every call fails, and the daemon
# retries on its next cycle rather than launching a server nobody asked for.

import json
import os
import shutil
import subprocess
import sys
from urllib.parse import unquote, urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
LABEL_SCRIPT = os.path.join(HERE, "label.lua")
CONFIG_SCRIPT = os.path.join(HERE, "load_config.lua")
REX_TIMEOUT = 10
# Where the macOS app keeps its CLI. The Versions/Current link is kept
# unresolved, so an app update does not strand the path.
BUNDLED_REX = os.path.join(
    "~/Library/Application Support/com.superlogical.rex/RexServer/Versions/Current",
    "Rex Server.app/Contents/MacOS/rex",
)


class RexUnavailable(Exception):
    """Rex did not answer, or answered with something that cannot be read.

    Nothing is known about the sessions it was asked about, which is not the
    same as knowing they have nothing to show.
    """


def run(argv, timeout, text=None):
    """(returncode, stdout, stderr). A timed-out command returns 124, like coreutils.

    `text` is written to the command's stdin, which otherwise reads nothing.
    `subprocess.run` refuses `stdin` and `input` together, so only one of them
    is ever passed.
    """
    feed = (
        {"input": text.encode("utf-8")}
        if text is not None
        else {"stdin": subprocess.DEVNULL}
    )
    try:
        done = subprocess.run(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            **feed
        )
    except subprocess.TimeoutExpired:
        return 124, "", "timed out after %ss" % timeout
    except OSError as exc:
        return 127, "", str(exc)
    return (
        done.returncode,
        done.stdout.decode("utf-8", "replace"),
        done.stderr.decode("utf-8", "replace"),
    )


def rex_binary():
    """The absolute Rex CLI: REX_BIN, then PATH, then the one the app bundles.

    launchd starts the daemon with a bare PATH, so the bundled location is what
    finds Rex there when nothing else names it.
    """
    named = os.environ.get("REX_BIN")
    if named:
        return os.path.abspath(os.path.expanduser(named))
    found = shutil.which("rex")
    if found:
        return os.path.abspath(found)
    bundled = os.path.expanduser(BUNDLED_REX)
    if sys.platform == "darwin" and os.path.isfile(bundled):
        return bundled
    return "rex"


def rex(*args, timeout=REX_TIMEOUT):
    """stdout of one Rex CLI call; RexUnavailable when it fails.

    The shared launcher: every call to Rex goes through here, so every one is
    bounded and none of them starts a server.
    """
    rc, out, err = run([rex_binary(), "--autostart=false"] + list(args), timeout)
    if rc != 0:
        detail = (err or out).strip().splitlines()
        raise RexUnavailable(
            "rex %s: %s" % (args[0], detail[-1] if detail else "exited %d" % rc)
        )
    return out


def rex_json(*args, timeout=REX_TIMEOUT):
    """One Rex CLI call whose answer is a JSON object."""
    out = rex(*args, timeout=timeout)
    try:
        answer = json.loads(out)
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        raise RexUnavailable("rex %s: unreadable answer" % args[0])
    return answer


def list_sessions():
    """[{"id", "label"}] for every session, in the order Rex lists them.

    A list Rex cannot give, or one with a record that is not a session, raises:
    a partial list would read as the other sessions having closed.
    """
    rows = rex_json("session", "ls", "--json").get("sessions")
    if not isinstance(rows, list):
        raise RexUnavailable("rex session ls: no session list")
    sessions = []
    for row in rows:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("session_id"), str)
            or not row["session_id"]
            or not isinstance(row.get("label"), str)
        ):
            raise RexUnavailable("rex session ls: unreadable session record")
        sessions.append({"id": row["session_id"], "label": row["label"]})
    return sessions


def move_session(session_id, index):
    """Move the session to the one-based `index` of Rex's session list."""
    rex("session", "move", session_id, "--index", str(index))


def focused_block(session_id):
    """The focused block of the session's active window; "" when it has none.

    A view that names no active window, or an active window that focuses no
    block, is an answer: there is no checkout to show. A view that cannot be
    read, or that describes another session, is not.
    """
    view = rex_json("session", "inspect", session_id, "--json")
    if view.get("session_id") != session_id or not isinstance(
        view.get("windows"), list
    ):
        raise RexUnavailable("rex session inspect: unexpected view of %s" % session_id)
    active = view.get("active_window_id")
    for window in view["windows"]:
        if isinstance(window, dict) and active and window.get("window_id") == active:
            block = window.get("focused_block_id")
            return block if isinstance(block, str) else ""
    return ""


def block_pwd(session_id, block_id):
    """The block's working directory as a local path; "" when it reports none.

    The terminal reports it as a file:// URL, the way the shell's OSC 7 sends
    it. A shell without that hook answers {} — a terminal that has never said
    where it is, which no later cycle is going to learn either.
    """
    answer = rex_json("block", "call", "-s", session_id, "-b", block_id, "pwd")
    reported = answer.get("pwd")
    return path_from_pwd(reported) if isinstance(reported, str) else ""


def path_from_pwd(reported):
    """A local path from what `pwd` reports: a file:// URL or a bare path."""
    if reported.startswith("file://"):
        return unquote(urlsplit(reported).path)
    return reported if reported.startswith("/") else ""


def update_label(session_id, slot, value):
    """Set one slot of the session's shared label through label.lua.

    The arguments go as one JSON object rather than KEY=VALUE pairs: an empty
    value, or one that reads as a number, keeps its type that way.
    """
    args = json.dumps(
        {"session": session_id, "slot": slot, "value": value}, ensure_ascii=False
    )
    rex("do", LABEL_SCRIPT, "--args", args)


def load_lua_table(path):
    """The table a Lua file returns, loaded by Rex's own Lua, as a dict."""
    answer = rex(
        "do", CONFIG_SCRIPT, "--args", json.dumps({"path": path}), "--json"
    )
    try:
        table = json.loads(answer)
    except ValueError:
        raise RexUnavailable("rex do %s: unreadable answer" % CONFIG_SCRIPT)
    if table == []:
        # An empty Lua table has no way to say it is not a list.
        return {}
    if not isinstance(table, dict):
        raise ValueError("%s does not return a table" % path)
    return table
