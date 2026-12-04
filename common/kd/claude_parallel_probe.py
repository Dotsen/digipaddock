"""Parallel sessions of one agent on the installed Claude Code (KD-9581): the check of docs/install.md, Claude Code
update step 2, as the factory's component step ``claude parallel-probe`` (root, under the owner's signed plan).

``python3 -I claude_parallel_probe.py <agent>`` (``claude_setup.sh parallel-probe <agent>``) starts SESSIONS sessions
of the agent at once the way the session host does — ``agent-launch <agent> --session`` under the agent's user in
its own transient unit of the sessions' slice, with no card or chat context — each told to run the Bash command
``sleep PAUSE_S && echo <tag>-<i>-<k>`` COMMANDS times, one call at a time, and nothing else. The first session runs
one command; once it has answered its stdin is closed and the session ends (its temp folder goes with it). The
other sessions go on. The probe passes when each of them ended its turn well, ran at least one command after the
first one ended and had no command refused by the sandbox (``bwrap: …``) or failing on Claude Code's settings
file. The sessions run on a cheap model when the agent's plan names none (``ANTHROPIC_MODEL``); their tool calls
and results stay in this run: nothing reaches the cabinet. What it prints — a line per session and the verdict —
is the operation's journal; exit 0 passed, 1 failed, 2 usage.
"""

import os
import re
import secrets
import subprocess
import sys
import threading
import time

if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))

from kd import agents  # noqa: E402
from kd.session_host import claude  # noqa: E402

SESSIONS = 8
COMMANDS = 6
PAUSE_S = 5
TIMEOUT_S = 600
MODEL = "haiku"  # Claude Code's alias; agent-launch's --model of a plan that names one beats it
EXCERPT = 200
REFUSED = re.compile(r"bwrap: |claude-settings-[0-9a-f]+\.json")
PROMPT = (
    "This is a platform probe of parallel sessions, not a task: run the Bash command `sleep {pause} && echo "
    "{tag}-{index}-<k>` for k = 1..{count}, one call at a time, each after the previous one answered. Use no other "
    "tool and no other command, change nothing, call no board or cabinet command. Then reply with one word: DONE."
)


def unit(tag: str, index: int) -> str:
    return f"digipaddock-session-probe-{tag}-{index}"


def argv(agent: str, user: str, tag: str, index: int) -> list:
    """The session host's launch (``kd.session_host.claude.argv``) with no context and a runtime limit."""
    line = claude.argv(
        agent, user, unit(tag, index), "", [], setenv={"ANTHROPIC_MODEL": MODEL}
    )
    return [line[0], "-p", f"RuntimeMaxSec={TIMEOUT_S}", *line[1:]]


def prompt(tag: str, index: int, count: int) -> str:
    return PROMPT.format(pause=PAUSE_S, tag=tag, index=index, count=count)


class Session:
    """One running session: its stdout read as it comes, each event with the moment it came."""

    def __init__(self, index, process, clock):
        self.index, self.process, self.clock = index, process, clock
        self.events, self.done = [], threading.Event()
        self.ended_at = None
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        for raw in self.process.stdout:
            event = claude.parse_line(raw)
            if event is not None:
                self.events.append((self.clock(), event))
                if event.get("type") == "result":
                    self.done.set()
        self.done.set()

    def send(self, text: str):
        self.process.stdin.write(claude.input_line(text))
        self.process.stdin.flush()

    def end(self, timeout: float):
        """Close stdin (the session ends after its turn) and wait for the process; the moment it ended."""
        try:
            self.process.stdin.close()
        except OSError:
            pass
        try:
            self.process.wait(timeout=max(timeout, 1))
        except subprocess.TimeoutExpired:
            return None
        self.reader.join(timeout=5)
        self.ended_at = self.clock()
        return self.ended_at


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            part.get("text", "") for part in content if isinstance(part, dict)
        )
    return ""


def commands(events) -> list:
    """[(moment, ok, output)] of the session's Bash results, in order."""
    bash, found = set(), []
    for at, event in events:
        content = (event.get("message") or {}).get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and block.get("name") == "Bash":
                bash.add(block.get("id"))
            elif (
                block.get("type") == "tool_result" and block.get("tool_use_id") in bash
            ):
                found.append(
                    (at, not block.get("is_error"), _text(block.get("content")))
                )
    return found


def outcome(events) -> str:
    """``success`` or what the session's last result says (``error_…``, ``no result``)."""
    results = [event for _, event in events if event.get("type") == "result"]
    if not results:
        return "no result"
    last = results[-1]
    return (
        "success"
        if not last.get("is_error") and last.get("subtype") == "success"
        else str(last.get("subtype"))
    )


def judge(index, events, first_ended) -> tuple:
    """(passed, line) of one of the sessions that go on after the first one ended."""
    ran = commands(events)
    refused = [output for _, ok, output in ran if not ok and REFUSED.search(output)]
    after = sum(
        1 for at, ok, _ in ran if ok and first_ended is not None and at > first_ended
    )
    result = outcome(events)
    passed = result == "success" and not refused and after >= 1
    line = f"session {index}: {result}, {len(ran)} commands, {after} after session 0 ended, {len(refused)} refused"
    if refused:
        line += " — " + claude.mask(claude._clean(refused[0]))[:EXCERPT]
    return passed, line


def run(
    agent,
    *,
    start,
    clock=time.monotonic,
    out=sys.stdout,
    stop=None,
    user=None,
    tag=None,
) -> int:
    """The probe; ``start(argv)`` → a process with binary stdin/stdout pipes (``subprocess.Popen``)."""
    user = user or agents.user_of(agent)
    tag = tag or secrets.token_hex(4)
    deadline = clock() + TIMEOUT_S
    sessions, verdicts, first_ended = [], [], None
    try:
        for index in range(SESSIONS):
            session = Session(index, start(argv(agent, user, tag, index)), clock)
            session.send(prompt(tag, index, 1 if index == 0 else COMMANDS))
            sessions.append(session)
        first, rest = sessions[0], sessions[1:]
        first.done.wait(timeout=max(deadline - clock(), 0))
        first_ended = first.end(deadline - clock())
        ran = commands(first.events)
        print(
            f"session 0: {outcome(first.events)}, {len(ran)} commands, "
            + ("ended" if first_ended is not None else "did not end in time"),
            file=out,
        )
        for session in rest:
            session.done.wait(timeout=max(deadline - clock(), 0))
            session.end(deadline - clock())
            verdicts.append(judge(session.index, session.events, first_ended))
            print(verdicts[-1][1], file=out)
    finally:
        for session in sessions:
            if session.ended_at is None and stop is not None:
                stop(unit(tag, session.index))
    passed = (
        first_ended is not None
        and len(verdicts) == SESSIONS - 1
        and all(ok for ok, _ in verdicts)
    )
    print(
        f"parallel-probe {agent}: {'ok' if passed else 'FAILED'} — {SESSIONS} sessions, session 0 "
        f"{'ended' if first_ended is not None else 'did not end'}, {sum(ok for ok, _ in verdicts)} of "
        f"{SESSIONS - 1} went on clean",
        file=out,
    )
    return 0 if passed else 1


def _start(line):
    return subprocess.Popen(
        line, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    )


def _stop(name):
    subprocess.run(["systemctl", "stop", f"{name}.service"], check=False, timeout=60)


def main(args) -> int:
    if len(args) != 1 or not claude.AGENT.fullmatch(args[0]):
        print("usage: claude_parallel_probe.py <agent>", file=sys.stderr)
        return 2
    if os.geteuid() != 0:
        print("claude_parallel_probe: root only", file=sys.stderr)
        return 1
    if args[0] not in agents.names():
        print(
            f"claude_parallel_probe: {args[0]} is not a registered agent",
            file=sys.stderr,
        )
        return 2
    return run(args[0], start=_start, stop=_stop)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
