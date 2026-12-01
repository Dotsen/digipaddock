"""kd-server-read: one read-only command on connected servers, by the read profile of their gate.

    kd-server-read <server> '<command>'
    kd-server-read <server>,<server> '<command>'
    kd-server-read all '<command>'

The executor runs as the data user (``naming.service_user("data")``), which holds the read key next to kd-data's,
behind the agent's ``data`` capability channel; the channel names the agent (``KD_AGENT``). A server is an alias of
the inventory that is connected (its gate installed, ``servers.enabled``). On the server the key's
``authorized_keys`` line forces ``agent-ro-gate --read``: the allowlisted read commands without the login history
and the server's protection scheme, 60 s, 1 MB of masked output. The command is not judged here — the gate's rules
read the server's own files (symlinks, its list of secret paths), so the server's gate is the one that refuses, and
its refusal comes back as the answer. Every call — refused here or sent — is a line in the journal first (agent,
time, servers, command), then one line per server (exit code, bytes); no journal, no call. An agent makes at most
RATE calls a minute.
"""

from __future__ import annotations

import json
import os
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, List

from kd import data_read
from kd.data_read import ALIAS_RE, HOST_RE, Refused, gate

EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_DENIED = (
    data_read.EXIT_OK,
    data_read.EXIT_ERROR,
    data_read.EXIT_USAGE,
    data_read.EXIT_DENIED,
)
EXIT_BUSY = 75  # EX_TEMPFAIL: the minute's calls are spent, the same call passes later
INVENTORY = data_read.INVENTORY
ENABLED = data_read.ENABLED
JOURNAL = "/var/log/digipaddock-data/read.jsonl"
KEY_FILE = ".ssh/agent_read_ed25519"
# The gate stops the command first; this only bounds a hung connection. Twice the gate's own limit: grep and tail
# outside /var/log look through the file for a private key before they run.
TIMEOUT = 2 * gate.TIMEOUT + 25
LIMIT = gate.LIMIT + 4096  # the gate's 1 MB and its own marks
COMMAND_MAX = 4096  # the gate's own limit of a command line
WORKERS = 6
RATE = 60  # calls of one agent
RATE_WINDOW = 60  # seconds
JOURNAL_TAIL = 1024 * 1024  # the block the journal is read back by
ALL = "all"
USAGE = (
    "usage: kd-server-read <server>|<server>,<server>|all '<command>' — one read-only command, "
    "e.g. kd-server-read all uptime; kd-server-read <server> 'tail -n 100 /var/log/nginx/error.log'\n"
)


def servers(inventory_path: str = INVENTORY) -> Dict[str, str]:
    """{alias: host} of the inventory, in its order; a broken entry is an error, never a guess."""
    try:
        entries = json.loads(Path(inventory_path).read_text(encoding="utf-8"))[
            "servers"
        ]
        if not isinstance(entries, dict):
            raise ValueError("servers is not an object")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise Refused(
            EXIT_ERROR,
            f"kd-server-read: the inventory is unreadable ({exc.__class__.__name__})\n",
        ) from None
    found: Dict[str, str] = {}
    for alias, entry in entries.items():
        host = entry.get("host") if isinstance(entry, dict) else None
        if (
            not ALIAS_RE.fullmatch(str(alias))
            or not isinstance(host, str)
            or not HOST_RE.fullmatch(host)
        ):
            raise Refused(
                EXIT_ERROR,
                f"kd-server-read: the inventory entry of {alias} is broken\n",
            )
        found[alias] = host
    return found


def connected(inventory_path: str, enabled_path: str) -> Dict[str, str]:
    """The servers a call may name: of the inventory and connected, in the inventory's order."""
    try:
        enabled = data_read.enabled(enabled_path)
    except Refused as exc:
        raise Refused(
            exc.code, str(exc).replace("kd-data:", "kd-server-read:", 1)
        ) from None
    return {
        alias: host
        for alias, host in servers(inventory_path).items()
        if alias in enabled
    }


def chosen(asked: str, known: Dict[str, str]) -> List[str]:
    """The aliases of a call, each once, in the order asked; ``all`` — every connected one."""
    if asked == ALL:
        names = list(known)
    else:
        names = list(dict.fromkeys(asked.split(",")))
    if not names or any(name not in known for name in names):
        raise Refused(
            EXIT_DENIED,
            f"kd-server-read: unknown or unconnected server in {asked[:200]!r}; "
            f"connected: {', '.join(sorted(known)) or 'none'}\n",
        )
    return names


def recent_calls(path: str, agent: str, since: datetime) -> int:
    """How many calls the agent made since that moment: started, or refused before any server (a refusal for the
    spent minute itself is not one — the minute must pass). The journal is read back from its end as far as that
    moment, so no number of long lines pushes a call out of the count."""
    count = 0
    try:
        with open(path, "rb") as handle:
            end = handle.seek(0, os.SEEK_END)
            cut = (
                b""  # the head of the block read before: a line that began in this one
            )
            while end > 0:
                start = max(0, end - JOURNAL_TAIL)
                handle.seek(start)
                lines = (handle.read(end - start) + cut).split(b"\n")
                cut = lines.pop(0) if start else b""
                reached = False
                for line in lines:
                    try:
                        record = json.loads(line)
                        if datetime.fromisoformat(record["ts"]) < since:
                            reached = True
                        elif record["agent"] == agent and (
                            record["event"] == "start"
                            or (
                                record["event"] == "refused"
                                and record.get("rc") != EXIT_BUSY
                            )
                        ):
                            count += 1
                    except (
                        ValueError,
                        KeyError,
                        TypeError,
                    ):  # an empty or a foreign line
                        continue
                if reached:
                    break
                end = start
    except FileNotFoundError:
        return 0
    return count


def main(
    argv: list,
    *,
    agent: str,
    home: str,
    inventory_path: str = INVENTORY,
    enabled_path: str = ENABLED,
    journal_path: str = JOURNAL,
    runner: Callable = gate.run_limited,
    out=None,
    err=None,
    clock: Callable = time.monotonic,
    now: Callable = lambda: datetime.now(timezone.utc),
) -> int:
    out = out if out is not None else sys.stdout.buffer
    err = err if err is not None else sys.stderr
    if not data_read.AGENT_RE.fullmatch(agent or ""):
        err.write(
            "kd-server-read: no calling agent (run it as yourself, not through another channel)\n"
        )
        return EXIT_DENIED
    asked, command = (argv + ["", ""])[0], (argv + ["", ""])[1]

    def journal(**record) -> None:
        data_read.journal(
            journal_path, ts=now().isoformat(timespec="seconds"), agent=agent, **record
        )

    try:
        if len(argv) != 2 or not command.strip() or "\n" in command or "\r" in command:
            raise Refused(EXIT_USAGE, USAGE)
        if len(command) > COMMAND_MAX:
            raise Refused(
                EXIT_DENIED,
                f"kd-server-read: the command is longer than {COMMAND_MAX} characters\n",
            )
        known = connected(inventory_path, enabled_path)
        names = chosen(asked, known)
        if (
            recent_calls(journal_path, agent, now() - timedelta(seconds=RATE_WINDOW))
            >= RATE
        ):
            raise Refused(
                EXIT_BUSY,
                f"kd-server-read: {RATE} calls in the last {RATE_WINDOW} s — wait a minute; "
                "one call reads several servers (a,b or all)\n",
            )
    except Refused as exc:
        try:  # a refused call is a call: it is journaled too
            journal(
                event="refused",
                servers=asked[:200],
                command=command[:COMMAND_MAX],
                rc=exc.code,
                reason=str(exc).strip()[:500],
            )
        except OSError as journal_exc:
            err.write(
                f"kd-server-read: the journal is not writable ({journal_exc.__class__.__name__}); nothing ran\n"
            )
            return EXIT_ERROR
        err.write(str(exc))
        return exc.code

    run_id = uuid.uuid4().hex[:8]
    try:
        journal(event="start", id=run_id, servers=names, command=command)
    except OSError as exc:
        err.write(
            f"kd-server-read: the journal is not writable ({exc.__class__.__name__}); nothing ran\n"
        )
        return EXIT_ERROR

    def one(alias: str):
        started = clock()
        result = runner(
            data_read.ssh_argv(home, known[alias], command, key=KEY_FILE),
            timeout=TIMEOUT,
            limit=LIMIT,
        )
        return result, round(clock() - started, 1)

    with ThreadPoolExecutor(max_workers=min(WORKERS, len(names))) as pool:
        answers = list(pool.map(one, names))

    codes = []
    for alias, (result, seconds) in zip(names, answers):
        rc = 124 if result.timed_out else result.returncode
        try:
            journal(
                event="result",
                id=run_id,
                server=alias,
                rc=rc,
                bytes=len(result.output),
                duration_s=seconds,
                truncated=result.truncated,
                timed_out=result.timed_out,
            )
        except OSError as exc:
            err.write(
                f"kd-server-read: the result is not journaled ({exc.__class__.__name__})\n"
            )
            rc = rc or EXIT_ERROR
        codes.append(rc)
        if len(names) > 1:
            out.write(f"=== {alias}\n".encode("utf-8"))
        out.write(result.output)
        if result.truncated:
            out.write(
                f"\n[kd-server-read: output cut at {LIMIT // 1024} KB]\n".encode(
                    "utf-8"
                )
            )
        if result.timed_out:
            out.write(
                f"\n[kd-server-read: stopped after {TIMEOUT} s]\n".encode("utf-8")
            )
        if len(names) > 1:
            if result.output and not result.output.endswith(b"\n"):
                out.write(b"\n")
            if rc != 0:
                out.write(f"(exit {rc})\n".encode("utf-8"))
    out.flush()
    if len(names) == 1:
        return codes[0]
    return EXIT_OK if not any(codes) else EXIT_ERROR
