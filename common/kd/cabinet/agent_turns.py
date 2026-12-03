"""The agents' turns over a span of time, for root's ``kd-alert`` (KD-9578): which ended in an error, which clean.

``agents.turns {since, until?}`` (root only) reads the journal between two moments (``YYYY-MM-DDTHH:MM:SSZ``,
``until`` — now by default, at most ``SPAN_MAX_H`` hours apart) and answers ``turns``: ``{agent, at, error}`` in
the journal's order, ``error`` empty for a clean turn. An error is

- a session that failed (``session.changed`` to ``failed``): ``spawn_failed``, ``exit N``, ``no_key: <kind>``,
  ``auth_failed`` — never ``host_restart``, the host's own stop;
- a command the cabinet failed for a missing key before the host (``command.failed``, reason ``no_key``);
- a turn that finished while a ``Bash`` call of it was refused by the sandbox (a failed result whose output has a
  line ``bwrap: …``): Claude Code goes on and the turn ends ``ok``, so only the call's output says it — ``bwrap``.

A clean turn is any other finished one (``run.finished``). A turn that failed without its session (``run.failed``:
a model's error, a stop) is neither: the session's own failure, when there is one, is the error.
"""

import json
import re
from datetime import datetime, timedelta

from kd.cabinet import api

SPAN_MAX_H = 24
STAMP = "%Y-%m-%dT%H:%M:%SZ"
STAMP_RE = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
KINDS = ("run.finished", "session.changed", "command.failed")
SKIPPED = "host_restart"
NO_KEY = "no_key"
SANDBOX = "bwrap"
SANDBOX_LINE = re.compile(r"^\s*bwrap: ", re.M)
SHELL = "Bash"
# a turn's failed results with their output (the index messages_command serves the first three columns)
REFUSED = (
    "SELECT json_extract(m.payload, '$.id'), o.text FROM messages m"
    " JOIN tool_outputs o ON o.thread = m.thread AND o.seq = m.seq"
    " WHERE m.thread=? AND m.session=? AND json_extract(m.payload, '$.command')=?"
    " AND m.kind='tool_result' AND json_extract(m.payload, '$.ok')=0"
)
CALLED = (
    "SELECT 1 FROM messages WHERE thread=? AND session=? AND json_extract(payload, '$.command')=?"
    " AND kind='tool_call' AND json_extract(payload, '$.id')=? AND json_extract(payload, '$.tool')=?"
)


def _moment(request, name, default=None) -> str:
    value = request.get(name, default)
    if not isinstance(value, str) or not STAMP_RE.fullmatch(value):
        raise api.ApiError("invalid", f"{name} is YYYY-MM-DDTHH:MM:SSZ")
    return value


def _first(conn, moment: str) -> int:
    """The first seq of the journal at or after ``moment`` (one past its end when there is none): the journal's
    moments follow its seq, and it has no index of moments."""
    low, high = conn.execute(
        "SELECT COALESCE(MIN(seq), 1), COALESCE(MAX(seq), 0) FROM events"
    ).fetchone()
    high += 1
    while low < high:
        middle = (low + high) // 2
        row = conn.execute(
            "SELECT seq, ts FROM events WHERE seq>=? ORDER BY seq LIMIT 1", (middle,)
        ).fetchone()
        if row is None or row[1] >= moment:
            high = middle
        else:
            low = row[0] + 1
    return low


def sandbox_refused(conn, thread, session: str, command: str) -> bool:
    """Whether a ``Bash`` call of the turn was refused by the sandbox."""
    for call, text in conn.execute(REFUSED, (thread, session, command)).fetchall():
        if (
            SANDBOX_LINE.search(text or "")
            and conn.execute(CALLED, (thread, session, command, call, SHELL)).fetchone()
        ):
            return True
    return False


def _turn(conn, event) -> dict:
    """``{agent, at, error}`` of one journal event, None when it is no turn's end the rule counts."""
    payload, kind = event["payload"], event["kind"]
    agent = payload.get("agent") or ""
    if not agent:
        return None
    if kind == "session.changed":
        if (
            payload.get("state") != "failed"
            or payload.get("was") == "failed"
            or payload.get("error") == SKIPPED
        ):
            return None
        error = payload.get("error") or "failed"
    elif kind == "command.failed":
        if payload.get("reason") != NO_KEY:
            return None
        error = NO_KEY
    else:  # run.finished
        session, command = payload.get("session") or "", payload.get("command") or ""
        refused = bool(
            session
            and command
            and sandbox_refused(conn, event["thread"], session, command)
        )
        error = SANDBOX if refused else ""
    return {"agent": agent, "at": event["ts"], "error": error}


def turns(store, since: str, until: str) -> list:
    conn = store._conn
    start, end = _first(conn, since), _first(conn, until)
    rows = conn.execute(
        f"SELECT seq, ts, kind, thread, payload FROM events WHERE seq>=? AND seq<?"
        f" AND kind IN ({','.join('?' * len(KINDS))}) ORDER BY seq",
        (start, end, *KINDS),
    ).fetchall()
    found = []
    for seq, ts, kind, thread, payload in rows:
        turn = _turn(
            conn,
            {
                "seq": seq,
                "ts": ts,
                "kind": kind,
                "thread": thread,
                "payload": json.loads(payload),
            },
        )
        if turn is not None:
            found.append(turn)
    return found


def _agents_turns(ctx, principal, request):
    since = _moment(request, "since")
    until = _moment(request, "until", ctx.now())
    span = datetime.strptime(until, STAMP) - datetime.strptime(since, STAMP)
    if span < timedelta(0) or span > timedelta(hours=SPAN_MAX_H):
        raise api.ApiError("invalid", f"until is after since, at most {SPAN_MAX_H} h")
    return {"turns": turns(ctx.store, since, until)}


OPS = {"agents.turns": (frozenset({"root"}), _agents_turns)}
api.OPS.update(OPS)  # the board API serves them (api imports this module at its end)
