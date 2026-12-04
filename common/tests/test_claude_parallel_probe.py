"""claude parallel-probe (KD-9581): eight sessions of one agent at once, one ends, the other seven go on running
sandboxed commands with no settings-file refusal — the factory's component step for docs/install.md step 2."""

import io
import json
import re
import subprocess
import threading
import time
from pathlib import Path

import pytest

from kd import claude_parallel_probe as probe

REPO = Path(__file__).resolve().parents[2]
SETTINGS = "bwrap: Can't find source path /tmp/claude-1005/claude-settings-0a1b2c.json: No such file or directory"


def _line(event) -> bytes:
    return json.dumps(event).encode() + b"\n"


def _command(n, output="ok", error=False):
    use = {
        "type": "assistant",
        "message": {
            "content": [
                {
                    "type": "tool_use",
                    "id": f"t{n}",
                    "name": "Bash",
                    "input": {"command": "sleep 5 && echo x"},
                }
            ]
        },
    }
    result = {
        "type": "user",
        "message": {
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": f"t{n}",
                    "is_error": error,
                    "content": output,
                }
            ]
        },
    }
    return [_line(use), _line(result)]


RESULT = _line(
    {"type": "result", "subtype": "success", "is_error": False, "result": "DONE"}
)


class Stdin:
    def __init__(self):
        self.lines, self.closed, self.sent = [], threading.Event(), threading.Event()

    def write(self, data):
        self.lines.append(json.loads(data))
        self.sent.set()

    def flush(self):
        pass

    def close(self):
        self.closed.set()


class Process:
    """A session: ``script(process)`` yields its stdout lines; it exits once the script is done and stdin closed."""

    def __init__(self, line, script, hang=False):
        self.argv, self.stdin, self.exited, self.hang = (
            line,
            Stdin(),
            threading.Event(),
            hang,
        )
        self.stdout = self._out(script)

    def _out(self, script):
        self.stdin.sent.wait(5)
        yield from script(self)
        if not self.hang:
            self.stdin.closed.wait(5)
            self.exited.set()

    def wait(self, timeout=None):
        if not self.exited.wait(timeout):
            raise subprocess.TimeoutExpired("session", timeout)
        return 0


class Host:
    """Starts the fake sessions: session 0 runs one command; the others one before session 0 ended and the rest
    after (``after`` overrides the commands of a session after it). Session 0 ends its turn only once the probe
    has read the first command of every other session, so that command is never taken in after session 0 ended."""

    def __init__(self, after=None, hang=()):
        self.processes, self.after, self.hang, self.stopped = [], after or {}, hang, []
        self.before = {
            index: threading.Event()
            for index in range(1, probe.SESSIONS)
            if index not in hang
        }

    def start(self, line):
        index = len(self.processes)
        process = Process(
            line,
            self._first if index == 0 else lambda p: self._rest(index, p),
            index in self.hang,
        )
        self.processes.append(process)
        return process

    def _first(self, process):
        yield from _command(1)
        for read in self.before.values():
            read.wait(5)
        yield RESULT

    def _rest(self, index, process):
        if index in self.hang:
            return
        yield from _command(1)
        self.before[index].set()  # resumed: the probe has taken in the first command
        self.processes[0].exited.wait(5)
        time.sleep(0.2)  # session 0's end is taken in before the next result comes
        for n, (output, error) in enumerate(
            self.after.get(index, [("ok", False)] * 5), start=2
        ):
            yield from _command(n, output, error)
        yield RESULT


def _run(host, monkeypatch, timeout=30):
    monkeypatch.setattr(probe, "TIMEOUT_S", timeout)
    out = io.StringIO()
    code = probe.run(
        "dev",
        start=host.start,
        out=out,
        stop=host.stopped.append,
        user="digi-dev",
        tag="abcd1234",
    )
    return code, out.getvalue().splitlines()


def test_seven_sessions_going_on_after_the_first_one_ended_pass(monkeypatch):
    host = Host()
    code, lines = _run(host, monkeypatch)
    assert code == 0, lines
    assert lines[0] == "session 0: success, 1 commands, ended"
    assert lines[1:8] == [
        f"session {i}: success, 6 commands, 5 after session 0 ended, 0 refused"
        for i in range(1, 8)
    ]
    assert (
        lines[8]
        == "parallel-probe dev: ok — 8 sessions, session 0 ended, 7 of 7 went on clean"
    )
    assert host.stopped == []
    prompts = [p.stdin.lines[0]["message"]["content"] for p in host.processes]
    assert "for k = 1..1," in prompts[0] and all(
        "for k = 1..6," in text for text in prompts[1:]
    )
    assert "abcd1234-3-<k>" in prompts[3] and "change nothing" in prompts[3]


def test_a_settings_file_refusal_after_the_first_session_ended_fails(monkeypatch):
    host = Host(after={4: [("ok", False), (SETTINGS, True), ("ok", False)]})
    code, lines = _run(host, monkeypatch)
    assert code == 1
    assert lines[4].startswith(
        "session 4: success, 4 commands, 2 after session 0 ended, 1 refused — bwrap: "
    )
    assert (
        lines[-1]
        == "parallel-probe dev: FAILED — 8 sessions, session 0 ended, 6 of 7 went on clean"
    )


def test_an_ordinary_failed_command_is_no_refusal(monkeypatch):
    code, lines = _run(
        Host(after={2: [("exit code 1", True), ("ok", False)]}), monkeypatch
    )
    assert (
        code == 0
        and lines[2]
        == "session 2: success, 3 commands, 1 after session 0 ended, 0 refused"
    )


def test_a_session_that_never_answers_fails_and_its_unit_is_stopped(monkeypatch):
    host = Host(hang={5})
    code, lines = _run(host, monkeypatch, timeout=3)
    assert code == 1
    assert (
        lines[5]
        == "session 5: no result, 0 commands, 0 after session 0 ended, 0 refused"
    )
    assert host.stopped == ["digipaddock-session-probe-abcd1234-5"]


def test_each_session_starts_as_the_host_starts_one_with_no_context(monkeypatch):
    line = probe.argv("dev", "digi-dev", "abcd1234", 3)
    assert line[:3] == ["systemd-run", "-p", f"RuntimeMaxSec={probe.TIMEOUT_S}"]
    assert (
        "--unit=digipaddock-session-probe-abcd1234-3" in line
        and "--uid=digi-dev" in line
    )
    assert (
        "--slice=digipaddock-sessions.slice" in line
        and "--setenv=ANTHROPIC_MODEL=haiku" in line
    )
    assert (
        line[-3:] == ["/usr/local/bin/agent-launch", "dev", "--session"]
        and "--context" not in line
    )


@pytest.mark.parametrize("args", [[], ["Dev"], ["dev", "x"]])
def test_usage(args):
    assert probe.main(args) == 2


def test_the_factory_runs_it_through_claude_setup_for_dev():
    from kd import factory_ops

    catalog = factory_ops.load_catalog(
        str(REPO / "common" / "coordination" / "factory.json")
    )
    mode = catalog.mode("claude", "parallel-probe")
    assert (
        mode.run == ("common/install/claude_setup.sh", "parallel-probe", "dev")
        and mode.drain == ""
    )
    setup = (REPO / "common" / "install" / "claude_setup.sh").read_text(
        encoding="utf-8"
    )
    assert re.search(
        r'exec /usr/bin/python3 -I "\$REPO/common/kd/claude_parallel_probe.py" "\$2"',
        setup,
    )
